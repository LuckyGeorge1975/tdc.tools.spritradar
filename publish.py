"""Collect configured regions and build the static GitHub Pages site."""
import argparse
import csv
import gzip
import io
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from server import (BERLIN, FUELS, REGION_INTERVAL, REQUEST_SPACING, ROOT, STATIC,
                    TankerkoenigPaused, area, tank_stations)

RADII = (2, 5, 10, 15, 25)
REGISTER = "https://www.bundesnetzagentur.de/DE/Fachthemen/ElektrizitaetundGas/E-Mobilitaet/Ladesaeulenkarte/start.html"
REGISTER_HOST = "data.bundesnetzagentur.de"
REGISTER_VERSION = 2
RULE_DATE = datetime(2026, 4, 1, tzinfo=BERLIN).date()
DAY = 86400


def load_regions():
    regions = json.loads((ROOT / "regions.json").read_text())
    ids = set()
    for region in regions:
        ident = region["id"]
        if (not re.fullmatch(r"[a-z0-9-]+", ident) or ident in ids or region["maxRadius"] not in RADII
            or not 47 <= region["lat"] <= 56 or not 5 <= region["lon"] <= 16):
            raise ValueError(f"Ungültiges Gebiet: {ident}")
        ids.add(ident)
    if not regions:
        raise ValueError("regions.json benötigt mindestens ein Gebiet.")
    return regions


def json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json_text(value).encode()
    if path.suffix == ".gz":
        data = gzip.compress(data, mtime=0)
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def load(path):
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as file:
            return json.load(file)
    return json.loads(path.read_text(encoding="utf-8"))


def store(root, kind, ident, rows, timestamp=None):
    observed = int(time.time()) if timestamp is None else timestamp
    stamp = datetime.fromtimestamp(observed, timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
    dump(root / kind / ident / f"{stamp}.json.gz", dict(observed=observed, rows=rows))


def readings(root, kind, ident, now, days=42):
    folder = root / kind / ident
    oldest = datetime.fromtimestamp(now - days * DAY, timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
    newest = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
    paths = sorted(folder.glob("*.json.gz"))
    selected = [path for path in paths if oldest <= path.name.removesuffix(".json.gz") <= newest]
    # Keep one older reading if a feed is stopped so visitors can see its age.
    if not selected and paths:
        selected = paths[-1:]
    return [load(path) for path in selected]


def distance(region, lat, lon):
    phi, lam = math.radians(lat), math.radians(lon)
    center = math.radians(region["lat"])
    delta_lon = lam - math.radians(region["lon"])
    part = math.sin((phi - center) / 2) ** 2 + math.cos(phi) * math.cos(center) * math.sin(delta_lon / 2) ** 2
    return 12742 * math.asin(math.sqrt(part))


def collect_fuel(region, key):
    stations = tank_stations(region["lat"], region["lon"], region["maxRadius"], key)
    return [dict(
        id=station["id"], name=station.get("name") or "Tankstelle",
        brand=station.get("brand") or station.get("name") or "Tankstelle",
        address=" ".join(str(station.get(field) or "") for field in ("street", "houseNumber")).strip(),
        lat=station["lat"], lon=station["lng"], distance=station["dist"],
        isOpen=bool(station.get("isOpen")), **{fuel: price(station, fuel) for fuel in FUELS},
    ) for station in stations]


def price(station, fuel):
    value = station.get(fuel)
    if station.get("isOpen") and type(value) in (float, int) and math.isfinite(value) and value > 0:
        return value
    return None


def collect_register(regions):
    with urlopen(REGISTER, timeout=30) as page:
        html = page.read().decode("utf-8")
    match = re.search(r'href="(https://data\.bundesnetzagentur\.de/[^"]+/Ladesaeulenregister_BNetzA_[\d-]+\.csv)"', html)
    if not match or urlsplit(match[1]).hostname != REGISTER_HOST:
        raise ValueError("CSV-Link der Bundesnetzagentur fehlt.")
    with urlopen(match[1], timeout=120) as response:
        return parse_register(io.TextIOWrapper(response, encoding="utf-8-sig", newline=""), regions)


def parse_register(stream, regions):
    result = {region["id"]: [] for region in regions}
    for line in stream:
        if line.startswith("Ladeeinrichtungs-ID;"):
            fields = next(csv.reader([line], delimiter=";"))
            break
    else:
        raise ValueError("Kopfzeile im Ladesäulenregister fehlt.")
    power_fields = [field for field in fields if re.fullmatch(r"Nennleistung Stecker\s*\d+", field)]
    for row in csv.DictReader(stream, fieldnames=fields, delimiter=";"):
        try:
            lat = float(row["Breitengrad"].replace(",", "."))
            lon = float(row["Längengrad"].replace(",", "."))
            count = int(row["Anzahl Ladepunkte"])
        except (ValueError, KeyError, AttributeError):
            continue
        if not (47 <= lat <= 56 and 5 <= lon <= 16 and count > 0) or row.get("Status") != "In Betrieb":
            continue
        powers = [positive_power(value) for field in power_fields for value in (row.get(field) or "").split(";")]
        powers = sorted({power for power in powers if power is not None})
        if not powers and count == 1:
            unit_power = positive_power(row.get("Nennleistung Ladeeinrichtung [kW]"))
            powers = [unit_power] if unit_power is not None else []
        for region in regions:
            # Skip distant rows before applying the spherical distance.
            span = region["maxRadius"] / 68
            if abs(lat - region["lat"]) > span or abs(lon - region["lon"]) > span:
                continue
            km = distance(region, lat, lon)
            if km > region["maxRadius"]:
                continue
            result[region["id"]].append(dict(
                id=f"bnetza-{row['Ladeeinrichtungs-ID']}",
                name=row.get("Anzeigename (Karte)") or row.get("Betreiber") or "Ladeeinrichtung",
                provider=row.get("Betreiber") or "",
                address=" ".join(filter(None, (row.get("Straße"), row.get("Hausnummer")))),
                total=count, lat=lat, lon=lon, distance=round(km, 3),
                powersKw=powers,
                evseIds=[row[key] for key in fields if key.startswith("EVSE-ID") and row.get(key)],
            ))
    return result


def positive_power(value):
    try:
        power = float(str(value).strip().replace(",", "."))
    except ValueError:
        return None
    return power if math.isfinite(power) and power > 0 else None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def collect_ocpi(url, token, regions):
    origin = urlsplit(url)
    if origin.scheme != "https" or not origin.hostname or origin.username:
        raise ValueError("EV_OCPI_URL benötigt einen HTTPS-Feed.")
    headers = {"Accept":"application/json", "User-Agent":"SpritRadar"}
    if token:
        headers["Authorization"] = f"Token {token}"
    opener = build_opener(NoRedirect())
    result = {region["id"]: {} for region in regions}
    visited = set()
    while url:
        target = urlsplit(url)
        if (target.scheme, target.netloc) != (origin.scheme, origin.netloc) or url in visited or len(visited) >= 500:
            raise ValueError("Ungültige OCPI-Paginierung.")
        visited.add(url)
        with opener.open(Request(url, headers=headers), timeout=40) as response:
            payload = json.load(response)
            next_page = re.search(r'<([^>]+)>\s*;\s*rel="?next"?', response.headers.get("Link", ""))
        if payload.get("status_code") != 1000 or not isinstance(payload.get("data"), list):
            raise ValueError("Ungültige OCPI-Locations-Antwort.")
        for location in payload["data"]:
            parsed = ocpi_location(location)
            if parsed is None:
                continue
            for region in regions:
                km = distance(region, parsed["lat"], parsed["lon"])
                if km <= region["maxRadius"]:
                    result[region["id"]][parsed["id"]] = dict(parsed, distance=round(km, 3))
        url = urljoin(url, next_page[1]) if next_page else None
    return {ident: list(locations.values()) for ident, locations in result.items()}


def ocpi_location(location):
    if location.get("publish") is not True:
        return None
    try:
        lat = float(location["coordinates"]["latitude"])
        lon = float(location["coordinates"]["longitude"])
        ident = ":".join(location[field] for field in ("country_code", "party_id", "id"))
    except (ValueError, TypeError, KeyError):
        return None
    if not (47 <= lat <= 56 and 5 <= lon <= 16):
        return None
    evses = {}
    for evse in location.get("evses", []):
        status = evse.get("status")
        if evse.get("uid") and status != "REMOVED":
            powers = [positive_power(connector.get("max_electric_power")) for connector in evse.get("connectors") or []]
            maximum = max((value for value in powers if value is not None), default=0) / 1000
            evses[evse["uid"]] = (status, evse.get("evse_id"), maximum)
    if not evses:
        return None
    statuses = [status for status, _, _ in evses.values()]
    provider = (location.get("operator") or {}).get("name") or ""
    return dict(id=ident, name=location.get("name") or provider or "Ladestation", provider=provider,
                address=location.get("address") or "", lat=lat, lon=lon, total=len(statuses),
                occupied=sum(status == "CHARGING" for status in statuses),
                free=statuses.count("AVAILABLE"),
                powersKw=sorted({power for _, _, power in evses.values() if power}),
                freePowersKw=[power for status, _, power in evses.values() if status == "AVAILABLE" and power],
                evseIds=[code for _, code, _ in evses.values() if code])


def collect_fuel_due(root, regions, checkpoint=None):
    key = os.getenv("TANKERKOENIG_API_KEY", "").strip()
    if not key:
        print("TANKERKOENIG_API_KEY fehlt; keine neuen Kraftstoffmessungen.")
        return 0
    tracker = root / "last-fuel-request.json"
    state = load(tracker) if tracker.exists() else {}
    attempts = state.setdefault("regions", {})
    if time.time() < state.get("pausedUntil", 0):
        print("Tankerkönig-Abrufe sind nach einer API-Ablehnung vorübergehend pausiert.")
        return 0
    errors = 0
    for region in regions:
        ident = region["id"]
        newest = max((root / "fuel" / ident).glob("*.json.gz"), default=None)
        last_sample = load(newest)["observed"] if newest else 0
        if time.time() - max(attempts.get(ident, 0), last_sample) < REGION_INTERVAL:
            print(f"Tankerkönig {ident}: innerhalb von 12 Stunden bereits abgefragt.")
            continue
        delay = state.get("started", 0) + REQUEST_SPACING - time.time()
        if delay > 0:
            time.sleep(delay)
        # Reserve a latest start before sending the request. After a cancelled
        # workflow, the next run sees the conservative reservation in Git.
        start_by = time.time() + 60
        state["started"] = attempts[ident] = start_by
        dump(tracker, state)
        if checkpoint:
            subprocess.run([checkpoint], check=True)
        started = time.time()
        if started >= start_by:
            print(f"Tankerkönig {ident}: Zeitfenster zur sicheren Abfrage abgelaufen.")
            errors += 1
            continue
        state["started"] = attempts[ident] = started
        try:
            store(root, "fuel", ident, collect_fuel(region, key))
        except TankerkoenigPaused as error:
            state["pausedUntil"] = time.time() + error.retry_after
            print("Tankerkönig hat den Zugang oder die Abruffrequenz abgelehnt. Weitere Abrufe werden pausiert.")
            errors += 1
            break
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"Tankerkönig {ident}: Abruf fehlgeschlagen ({type(error).__name__}).")
            errors += 1
        finally:
            dump(tracker, state)
    return errors


def collect_ev(root, regions):
    errors = 0
    ev_url = os.getenv("EV_OCPI_URL", "").strip()
    if ev_url:
        try:
            rows = collect_ocpi(ev_url, os.getenv("EV_OCPI_TOKEN", "").strip(), regions)
            for ident, stations in rows.items():
                store(root, "ev", ident, stations)
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"OCPI-Abruf fehlgeschlagen ({type(error).__name__}).")
            errors += 1
    register = root / "ev-register.json.gz"
    registered = load(register) if register.exists() else {}
    ids = {region["id"] for region in regions}
    signature = {region["id"]: [region["lat"], region["lon"], region["maxRadius"]] for region in regions}
    if (time.time() - registered.get("observed", 0) >= 7 * DAY or
        set(registered.get("regions", {})) != ids or registered.get("signature") != signature or
        registered.get("version") != REGISTER_VERSION):
        try:
            dump(register, dict(observed=int(time.time()), signature=signature, version=REGISTER_VERSION,
                                regions=collect_register(regions)))
        except (OSError, ValueError, csv.Error) as error:
            print(f"Ladesäulenregister konnte nicht aktualisiert werden ({type(error).__name__}).")
            errors += 1
    return errors


def region_forecast(history, stations, fuel, now):
    today = datetime.fromtimestamp(now, BERLIN).date()
    current = {row["id"]: row["price"] for row in stations if row["price"] is not None}
    baseline = statistics.median(current.values()) if current else None
    samples = {}
    for snapshot in history:
        when = datetime.fromtimestamp(snapshot["observed"], BERLIN)
        day = when.date()
        if day >= today or day < max(RULE_DATE, today - timedelta(days=42)):
            continue
        for station in snapshot["rows"]:
            ident = station["id"]
            amount = station.get(fuel)
            if ident in current and amount is not None:
                samples.setdefault(day, {}).setdefault(ident, {})[snapshot["observed"]//3600] = amount-current[ident]
    qualified = {}
    for day, by_station in samples.items():
        observations = [statistics.median(v.values()) for v in by_station.values() if len(v) >= 2]
        if len(observations) >= max(1, math.ceil(len(current) / 2)):
            qualified[day] = statistics.median(observations)
    history_ready = len(qualified) >= 7 and baseline is not None
    reference = statistics.median(qualified.values()) if history_ready else 0
    spread = statistics.median(abs(value - reference) for value in qualified.values()) if history_ready else 0
    result = []
    for index in range(7):
        day = today + timedelta(days=index + 1)
        estimate, margin = baseline, None
        if history_ready:
            weekday = [value for date, value in qualified.items() if date.weekday() == day.weekday()]
            if weekday:
                estimate += (statistics.median(weekday) - reference) * .65
            margin = max(.012, spread) + index * .003
        result.append(dict(date=day.isoformat(), price=round(estimate, 3) if estimate is not None else None,
                           low=round(estimate-margin, 3) if margin is not None else None,
                           high=round(estimate+margin, 3) if margin is not None else None))
    return dict(mode="history" if history_ready else "baseline", historyDays=len(qualified), points=result)


def fuel_site(region, entries, now):
    if not entries:
        return {radius: {fuel: area({
            "lat":[region["lat"]], "lon":[region["lon"]], "radius":[radius], "fuel":[fuel]
        }, demo=True) for fuel in FUELS} for radius in RADII if radius <= region["maxRadius"]}
    snapshot = entries[-1]
    result = {radius: {} for radius in RADII if radius <= region["maxRadius"]}
    for fuel in FUELS:
        history = {}
        for entry in entries:
            for station in entry["rows"]:
                value = station.get(fuel)
                if value is not None:
                    history.setdefault(station["id"], []).append(dict(at=entry["observed"], price=value))
        rows = []
        for station in snapshot["rows"]:
            ident = station["id"]
            samples = history.get(ident, [])
            current = station.get(fuel)
            changed, delta = None, None
            if current is not None:
                for previous, following in zip(reversed(samples[:-1]), reversed(samples[1:])):
                    if previous["price"] != following["price"]:
                        if snapshot["observed"] - following["at"] <= DAY:
                            changed, delta = following["at"], round(following["price"]-previous["price"], 3)
                        break
            cleaned = {key: value for key, value in station.items() if key not in FUELS}
            rows.append(dict(cleaned, price=current, changedAt=changed, change=delta, history=samples[-12:]))
        for radius, fuels in result.items():
            visible = [row for row in rows if row["distance"] <= radius]
            fuels[fuel] = dict(mode="snapshot", stations=visible, updated=snapshot["observed"],
                               forecast=region_forecast(entries, visible, fuel, now))
    return result


def measured_ev(entries, now, source, minimum_days):
    newest = entries[-1] if entries else {"observed": None, "rows":[]}
    histories = {}
    for snapshot in entries:
        if snapshot["observed"] < now - 42 * DAY:
            continue
        when = datetime.fromtimestamp(snapshot["observed"], BERLIN)
        for row in snapshot["rows"]:
            known = row["occupied"] + row["free"]
            if known and known / row["total"] >= .75:
                slot = when.hour // 3 * 3
                days = histories.setdefault(row["id"], {}).setdefault(slot, {})
                days.setdefault(when.date(), []).append(row["occupied"] / known)
    stations = []
    for row in newest["rows"]:
        options = [dict(hour=slot, days=len(days),
                        utilization=round(statistics.mean(statistics.mean(x) for x in days.values()), 3))
                   for slot, days in histories.get(row["id"], {}).items() if len(days) >= minimum_days]
        options.sort(key=lambda slot: (slot["utilization"], -slot["days"], slot["hour"]))
        stations.append(dict(row, source=source, sampled=row.get("sampled", newest["observed"]),
                             best=options[0] if len(options) >= 2 else None,
                             slots=sorted(options, key=lambda slot: slot["hour"])))
    return stations


def ev_site(entries, register, now, enbw_entries=()):
    stations = measured_ev(entries, now, "ocpi", 3)
    covered = {ident for station in stations for ident in station["evseIds"]}
    pilot = [row for row in measured_ev(enbw_entries, now, "enbw", 7)
             if not covered.intersection(row["evseIds"])]
    stations.extend(pilot)
    pilot_ids = {row["id"] for row in pilot}
    for row in register:
        if row["id"] in pilot_ids or (len(row["evseIds"]) == row["total"] and set(row["evseIds"]).issubset(covered)):
            continue
        stations.append(dict(row, source="register"))
    return [dict((key, value) for key, value in station.items() if key not in {"evseIds", "observedEvseIds"})
            for station in sorted(stations, key=lambda row: (row["source"] == "register", row["distance"]))]


def build(root, destination, regions):
    shutil.copytree(STATIC, destination, dirs_exist_ok=True)
    page = destination / "index.html"
    page.write_text(page.read_text().replace('name="spritradar-mode" content="server"',
                                             'name="spritradar-mode" content="pages"'))
    (destination / ".nojekyll").touch()
    for name in ("manrope-license.txt", "material-symbols-license.txt"):
        shutil.copyfile(ROOT / name, destination / name)
    dump(destination / "data" / "config.json", dict(mode="pages", places=regions))
    register_path = root / "ev-register.json.gz"
    register = load(register_path) if register_path.exists() else {"regions":{}}
    now = int(time.time())
    for region in regions:
        ident = region["id"]
        archive = readings(root, "fuel", ident, now)
        samples = readings(root, "ev", ident, now)
        sites = register["regions"].get(ident, [])
        enbw = readings(root, "ev-enbw", ident, now) if ident == "bad-homburg" else []
        charging = ev_site(samples, sites, now, enbw)
        dump(destination / "data" / "ev" / f"{ident}.json", dict(stations=charging,
             hasFeed=any(row["source"] != "register" for row in charging), registerUpdated=register.get("observed")))
        for radius, fuels in fuel_site(region, archive, now).items():
            dump(destination / "data" / ident / f"{radius}.json", fuels)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--site", type=Path)
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--collect-fuel", action="store_true")
    parser.add_argument("--collect-ev", action="store_true")
    parser.add_argument("--checkpoint", type=Path)
    args = parser.parse_args()
    if not (args.site or args.collect or args.collect_fuel or args.collect_ev):
        parser.error("--site oder eine Abrufoption ist erforderlich")
    args.archive.mkdir(parents=True, exist_ok=True)
    regions = load_regions()
    errors = 0
    if args.collect or args.collect_fuel:
        errors += collect_fuel_due(args.archive, regions, args.checkpoint.resolve() if args.checkpoint else None)
    if args.collect or args.collect_ev:
        errors += collect_ev(args.archive, regions)
    if args.site:
        build(args.archive, args.site, regions)
    if errors:
        print(f"::warning::{errors} Datenabruf(e) fehlgeschlagen. Vorhandene Messwerte wurden beibehalten.")
