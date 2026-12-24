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
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from server import (BERLIN, FUELS, REGION_INTERVAL, REQUEST_SPACING, ROOT, STATIC,
                    TankerkoenigPaused, area, postcodes, tank_stations)
from tankerkoenig_csv import historical_samples

RADII = (2, 5, 10, 15, 25)
REGISTER = "https://www.bundesnetzagentur.de/DE/Fachthemen/ElektrizitaetundGas/E-Mobilitaet/Ladesaeulenkarte/start.html"
REGISTER_HOST = "data.bundesnetzagentur.de"
REGISTER_VERSION = 3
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


def requested_region(postal, regions):
    if not re.fullmatch(r"[0-9]{5}", postal) or postal not in postcodes():
        raise ValueError("Für den Preisabruf ist eine gültige deutsche PLZ erforderlich.")
    existing = next((region for region in regions if region["postal"] == postal), None)
    if existing:
        return existing
    return dict(postcodes()[postal][0], id=f"plz-{postal}", maxRadius=10)


def publish_regions(root, configured):
    extra = [load(path) for path in sorted((root / "fuel-regions").glob("plz-*.json"))]
    postal_codes = {region["postal"] for region in configured}
    return configured + [region for region in extra if region["postal"] not in postal_codes]


def search_key(name):
    plain = unicodedata.normalize("NFD", name.casefold())
    return re.sub(r"[^a-z0-9]", "", plain)


def publish_places(destination):
    by_prefix = defaultdict(list)
    published = set()
    for matches in postcodes().values():
        center = matches[0]
        tile = f'geo-{math.floor(center["lat"] * 2)}-{math.floor(center["lon"] * 2)}'
        by_prefix[tile].append([center[key] for key in ("postal", "name", "region", "lat", "lon")])
        for place in matches:
            row = [place[key] for key in ("postal", "name", "region", "lat", "lon")]
            by_prefix["plz-" + place["postal"][:2]].append(row)
            key = search_key(place["name"])
            town = (key, place["region"])
            if len(key) >= 2 and town not in published:
                published.add(town)
                by_prefix["ort-" + key[:2]].append(row)
    for key, rows in by_prefix.items():
        dump(destination / "data" / "orte" / f"{key}.json", rows)
    return sorted(by_prefix)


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


def collect_register():
    with urlopen(REGISTER, timeout=30) as page:
        html = page.read().decode("utf-8")
    match = re.search(r'href="(https://data\.bundesnetzagentur\.de/[^"]+/Ladesaeulenregister_BNetzA_[\d-]+\.csv)"', html)
    if not match or urlsplit(match[1]).hostname != REGISTER_HOST:
        raise ValueError("CSV-Link der Bundesnetzagentur fehlt.")
    with urlopen(match[1], timeout=120) as response:
        return list(register_rows(io.TextIOWrapper(response, encoding="utf-8-sig", newline="")))


def register_rows(stream):
    for line in stream:
        if line.startswith("Ladeeinrichtungs-ID;"):
            fields = next(csv.reader([line], delimiter=";"))
            break
    else:
        raise ValueError("Kopfzeile im Ladesäulenregister fehlt.")
    power_fields = [field for field in fields if re.fullmatch(r"Nennleistung Stecker\s*\d+", field)]
    for row in csv.DictReader(stream, fieldnames=fields, delimiter=";", strict=True):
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
        yield dict(
            id=f"bnetza-{row['Ladeeinrichtungs-ID']}",
            name=row.get("Anzeigename (Karte)") or row.get("Betreiber") or "Ladeeinrichtung",
            provider=row.get("Betreiber") or "",
            address=" ".join(filter(None, (row.get("Straße"), row.get("Hausnummer")))),
            total=count, lat=lat, lon=lon, powersKw=powers,
            evseIds=[row[key] for key in fields if key.startswith("EVSE-ID") and row.get(key)],
        )


def stations_near(stations, region):
    span = region["maxRadius"] / 60
    result = []
    for row in stations:
        if abs(row["lat"] - region["lat"]) > span or abs(row["lon"] - region["lon"]) > span:
            continue
        km = distance(region, row["lat"], row["lon"])
        if km <= region["maxRadius"]:
            result.append(dict(row, distance=round(km, 3)))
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


def collect_ocpi(url, token):
    origin = urlsplit(url)
    if origin.scheme != "https" or not origin.hostname or origin.username:
        raise ValueError("EV_OCPI_URL benötigt einen HTTPS-Feed.")
    headers = {"Accept":"application/json", "User-Agent":"SpritRadar"}
    if token:
        headers["Authorization"] = f"Token {token}"
    opener = build_opener(NoRedirect())
    result = {}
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
            result[parsed["id"]] = parsed
        url = urljoin(url, next_page[1]) if next_page else None
    return list(result.values())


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


def collect_ev(root):
    errors = 0
    ev_url = os.getenv("EV_OCPI_URL", "").strip()
    if ev_url:
        try:
            rows = collect_ocpi(ev_url, os.getenv("EV_OCPI_TOKEN", "").strip())
            store(root, "ev", "de", rows)
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"OCPI-Abruf fehlgeschlagen ({type(error).__name__}).")
            errors += 1
    register = root / "ev-register.json.gz"
    registered = load(register) if register.exists() else {}
    if time.time() - registered.get("observed", 0) >= 7 * DAY or registered.get("version") != REGISTER_VERSION:
        try:
            stations = collect_register()
            if not stations:
                raise ValueError("Das Register enthält keine Ladeeinrichtungen.")
            dump(register, dict(observed=int(time.time()), version=REGISTER_VERSION, stations=stations))
        except (OSError, ValueError, csv.Error) as error:
            print(f"Ladesäulenregister konnte nicht aktualisiert werden ({type(error).__name__}).")
            errors += 1
    return errors


def reconcile_prices(entries):
    snapshots = defaultdict(dict)
    for entry in entries:
        rows = snapshots[entry["observed"]]
        for row in entry["rows"]:
            rows[row["id"]] = dict(row, **{fuel: price(row, fuel) for fuel in FUELS})
    return [dict(observed=observed, rows=list(rows.values()))
            for observed, rows in sorted(snapshots.items())]


def daily_prices(history, station_ids, fuel, today):
    samples = defaultdict(lambda: defaultdict(dict))
    earliest = max(RULE_DATE, today - timedelta(days=42))
    for snapshot in history:
        day = datetime.fromtimestamp(snapshot["observed"], BERLIN).date()
        if not earliest <= day < today:
            continue
        for station in snapshot["rows"]:
            ident = station["id"]
            amount = station.get(fuel)
            if ident in station_ids:
                samples[day][ident][snapshot["observed"] // 3600] = amount
    qualified = {}
    for day, by_station in samples.items():
        available = [[value for value in hours.values() if value is not None] for hours in by_station.values()]
        observations = [statistics.median(values) for values in available if len(values) >= 2]
        if len(observations) >= max(1, math.ceil(len(station_ids) / 2)):
            qualified[day] = statistics.median(observations)
    return qualified


def weekday_offsets(levels):
    weekday_levels = defaultdict(list)
    for day, value in levels:
        weekday_levels[day.weekday()].append(value)
    if len(weekday_levels) < 7 or any(len(values) < 2 for values in weekday_levels.values()):
        return {}
    reference = statistics.median(value for _, value in levels)
    return {day: (statistics.median(values) - reference) * .65 for day, values in weekday_levels.items()}


def forecast_validation(levels):
    errors = defaultdict(list)
    baseline_errors = defaultdict(list)
    for i, (origin, median) in enumerate(levels):
        offsets = weekday_offsets(levels[:i + 1])
        if not offsets:
            continue
        for day, observed in levels[i + 1:]:
            if (day - origin).days > 7:
                break
            estimate = median + offsets[day.weekday()] - offsets[origin.weekday()]
            errors[day].append(abs(observed - estimate))
            baseline_errors[day].append(abs(observed - median))
    if len(errors) < 7:
        return None
    return dict(days=len(errors), mae=statistics.mean(map(statistics.mean, errors.values())),
                baselineMae=statistics.mean(map(statistics.mean, baseline_errors.values())))


def region_forecast(history, stations, fuel, now, csv_history=()):
    today = datetime.fromtimestamp(now, BERLIN).date()
    current = {row["id"]: row["price"] for row in stations if row["price"] is not None}
    baseline = statistics.median(current.values()) if current else None
    imported = daily_prices(csv_history, current, fuel, today)
    live = daily_prices(history, current, fuel, today)
    levels = sorted((imported | live).items())
    validation = forecast_validation(levels)
    offsets = weekday_offsets(levels) if validation and validation["mae"] < validation["baselineMae"] else {}
    last_measurement = datetime.fromtimestamp(history[-1]["observed"], BERLIN).date() if history else today
    result = []
    for index in range(7):
        day = today + timedelta(days=index + 1)
        estimate, margin = baseline, None
        if offsets:
            estimate += offsets[day.weekday()] - offsets[last_measurement.weekday()]
            margin = max(.012, validation["mae"]) + index * .003
        result.append(dict(date=day.isoformat(), price=round(estimate, 3) if estimate is not None else None,
                           low=round(estimate-margin, 3) if margin is not None else None,
                           high=round(estimate+margin, 3) if margin is not None else None))
    imported_days = len(imported.keys() - live.keys())
    return dict(mode="history" if offsets else "baseline", historyDays=len(levels), importedDays=imported_days,
                validation=validation, generatedAt=now, points=result)


def fuel_site(region, entries, now, csv_history=()):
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
                               forecast=region_forecast(entries, visible, fuel, now, csv_history))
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
            for station in sorted(stations, key=lambda row: (row["source"] == "register", row.get("distance", 0)))]


def publish_charging_tiles(destination, stations):
    tiles = defaultdict(list)
    for station in stations:
        tile = f'{math.floor(station["lat"] * 2)}-{math.floor(station["lon"] * 2)}'
        tiles[tile].append(station)
    for tile, rows in tiles.items():
        dump(destination / "data" / "laden-de" / f"{tile}.json", rows)
    return sorted(tiles)


def build(root, destination, regions, csv_directory=None):
    shutil.copytree(STATIC, destination, dirs_exist_ok=True)
    page = destination / "index.html"
    page.write_text(page.read_text().replace('name="spritradar-mode" content="server"',
                                             'name="spritradar-mode" content="pages"'))
    (destination / ".nojekyll").touch()
    for name in ("manrope-license.txt", "material-symbols-license.txt"):
        shutil.copyfile(ROOT / name, destination / name)
    register_path = root / "ev-register.json.gz"
    register = load(register_path) if register_path.exists() else {"regions":{}}
    now = int(time.time())
    archives = {region["id"]: reconcile_prices(readings(root, "fuel", region["id"], now)) for region in regions}
    csv_history = []
    if csv_directory is not None:
        station_ids = {row["id"] for entries in archives.values() if entries for row in entries[-1]["rows"]}
        today = datetime.fromtimestamp(now, BERLIN).date()
        start = max(RULE_DATE, today - timedelta(days=42))
        csv_history = historical_samples(csv_directory, station_ids, start, today)
    print(f"Preisabgleich: {sum(map(len, archives.values()))} archivierte Messungen in "
          f"{sum(bool(entries) for entries in archives.values())} Gebieten. Berechne Sieben-Tage-Ausblicke.")
    nationwide = None
    if "stations" in register:
        enbw = readings(root, "ev-enbw", "de", now) or readings(root, "ev-enbw", "bad-homburg", now)
        nationwide = ev_site(readings(root, "ev", "de", now), register["stations"], now, enbw)
    fuel_api = os.getenv("SPRITRADAR_FUEL_API_URL", "").strip()
    endpoint = urlsplit(fuel_api)
    if fuel_api and (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None
                     or endpoint.query or endpoint.fragment):
        raise ValueError("SPRITRADAR_FUEL_API_URL benötigt eine HTTPS-URL ohne Zugangsdaten oder Parameter.")
    dump(destination / "data" / "config.json", dict(
        mode="pages", publishedAt=now, places=regions, placeIndex=publish_places(destination),
        chargingTiles=publish_charging_tiles(destination, nationwide) if nationwide is not None else None,
        registerUpdated=register.get("observed"), fuelApiUrl=fuel_api or None,
    ))
    for region in regions:
        ident = region["id"]
        archive = archives[ident]
        if nationwide is not None:
            charging = stations_near(nationwide, region)
        else:
            samples = readings(root, "ev", ident, now)
            sites = register.get("regions", {}).get(ident, [])
            enbw = readings(root, "ev-enbw", ident, now) if ident == "bad-homburg" else []
            charging = ev_site(samples, sites, now, enbw)
        dump(destination / "data" / "ev" / f"{ident}.json", dict(stations=charging,
             hasFeed=any(row["source"] != "register" for row in charging), registerUpdated=register.get("observed")))
        for radius, fuels in fuel_site(region, archive, now, csv_history).items():
            dump(destination / "data" / ident / f"{radius}.json", fuels)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--site", type=Path)
    parser.add_argument("--csv-history", type=Path, help="Lokales Tankerkönig-Historienarchiv zur Prognose verwenden")
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--collect-fuel", action="store_true")
    parser.add_argument("--collect-ev", action="store_true")
    parser.add_argument("--postcode", help="Preisabruf auf diese deutsche PLZ begrenzen")
    parser.add_argument("--checkpoint", type=Path)
    args = parser.parse_args()
    if not (args.site or args.collect or args.collect_fuel or args.collect_ev):
        parser.error("--site oder eine Abrufoption ist erforderlich")
    if args.csv_history and not (args.site and (args.csv_history / "prices").is_dir()):
        parser.error("--csv-history benötigt --site und ein Archivverzeichnis mit dem Unterordner prices.")
    args.archive.mkdir(parents=True, exist_ok=True)
    regions = load_regions()
    errors = 0
    if args.collect or args.collect_fuel:
        target = requested_region(args.postcode, regions) if args.postcode else None
        errors += collect_fuel_due(args.archive, [target] if target else regions,
                                   args.checkpoint.resolve() if args.checkpoint else None)
        if target and target not in regions and any((args.archive / "fuel" / target["id"]).glob("*.json.gz")):
            dump(args.archive / "fuel-regions" / f'{target["id"]}.json', target)
    if args.collect or args.collect_ev:
        errors += collect_ev(args.archive)
    if args.site:
        build(args.archive, args.site, publish_regions(args.archive, regions), args.csv_history)
    if errors:
        print(f"::warning::{errors} Datenabruf(e) fehlgeschlagen. Vorhandene Messwerte wurden beibehalten.")
