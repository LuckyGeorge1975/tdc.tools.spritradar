"""Import authorised EnBW DATEX II files and join them to register EVSE IDs."""
import argparse
import re
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from publish import load, positive_power, store

REGION = "bad-homburg"
TABLE = "aegiEnergyInfrastructureTablePublication"
STATUS = "aegiEnergyInfrastructureStatusPublication"
KNOWN = {"available", "occupied", "charging", "reserved", "faulted", "inoperative", "outOfOrder", "unavailable", "blocked"}
MAX_STATUS_LAG = 9 * 3600


def publications(payload, name):
    """The AFIR profile wraps a table directly and can bundle status publications."""
    container = payload.get("messageContainer", payload)
    entries = container.get("payload")
    if isinstance(entries, dict):
        entries = [entries]
    for entry in entries or []:
        if name in entry:
            yield entry[name]


def validate_publication(publication):
    header = publication.get("headerInformation") or {}
    if (header.get("informationStatus", {}).get("value", "real") != "real" or
        header.get("confidentiality", {}).get("value", "noRestriction") != "noRestriction"):
        raise ValueError("Testdaten oder nicht frei weitergebbare Daten werden nicht importiert.")


def canonical_evse(value):
    return re.sub(r"[\s*-]", "", value).upper()


def registered_points(register):
    points = defaultdict(list)
    for station in register:
        if len(station["evseIds"]) > station["total"]:
            continue
        for evse in station["evseIds"]:
            points[canonical_evse(evse)].append(station)
    return {evse: stations[0] for evse, stations in points.items()
            if evse and len(stations) == 1 and "enbw" in (stations[0].get("provider") or stations[0]["name"]).casefold()}


def static_matches(payload, register):
    registry = registered_points(register)
    candidates = []
    for publication in publications(payload, TABLE):
        validate_publication(publication)
        for table in publication["energyInfrastructureTable"]:
            table_key = table["idG"], table["versionG"]
            for site in table["energyInfrastructureSite"]:
                for station in site.get("energyInfrastructureStation", []):
                    for entry in station.get("refillPoint", []):
                        point = entry.get("aegiElectricChargingPoint")
                        if point is None:
                            continue
                        identifiers = {canonical_evse(item["identifier"]) for item in point.get("externalIdentifier", [])
                                       if item.get("typeOfIdentifier", {}).get("extendedValueG") == "evseId"}
                        if len(identifiers) != 1:
                            continue
                        evse = identifiers.pop()
                        if evse not in registry:
                            continue
                        reference = (site["idG"], station["idG"], point["idG"])
                        connector_powers = [connector.get("maxPowerAtSocket") for connector in point.get("connector", [])]
                        powers = [positive_power(watts) for watts in point.get("availableChargingPower", []) + connector_powers]
                        maximum = max((value for value in powers if value is not None), default=0) / 1000
                        candidates.append((reference, evse, maximum, table_key))
    evse_counts = Counter(evse for _, evse, _, _ in candidates)
    reference_counts = Counter(reference for reference, _, _, _ in candidates)
    return {reference: (evse, registry[evse], power, table_key)
            for reference, evse, power, table_key in candidates
            if evse_counts[evse] == 1 and reference_counts[reference] == 1}


def timestamp(value):
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError("DATEX-II-Zeitpunkt ohne Zeitzone.")
    return int(moment.timestamp())


def status_samples(payloads, matches, now):
    # A delta only describes the points in that publication. Missing records
    # are unknown and never carried over from an older package.
    updates = defaultdict(dict)
    for payload in payloads:
        for publication in publications(payload, STATUS):
            validate_publication(publication)
            observed = timestamp(publication["publicationTime"])
            if observed > now:
                raise ValueError("Statuspublikation liegt in der Zukunft.")
            records = updates[observed]
            tables = {(table["idG"], table["versionG"]) for table in publication.get("tableReference", [])}
            for site in publication["energyInfrastructureSiteStatus"]:
                for station in site.get("energyInfrastructureStationStatus", []):
                    for entry in station.get("refillPointStatus", []):
                        point = entry.get("aegiElectricChargingPointStatus") or entry.get("aegiRefillPointStatus")
                        if not point:
                            continue
                        key = (site["reference"]["idG"], station["reference"]["idG"], point["reference"]["idG"])
                        match = matches.get(key)
                        if not match or (tables and match[3] not in tables):
                            continue
                        value = point.get("status", {}).get("value")
                        if not value:
                            continue
                        changed = timestamp(point["lastUpdated"])
                        if observed - changed > MAX_STATUS_LAG or changed > observed:
                            continue
                        existing = records.get(key)
                        if existing is None or changed > existing[0]:
                            records[key] = (changed, value)
                        elif changed == existing[0] and value != existing[1]:
                            records[key] = (changed, "unknown")

    for observed, points in sorted(updates.items()):
        stations = {}
        for key, (changed, value) in points.items():
            if value not in KNOWN:
                continue
            evse, register, power, _ = matches[key]
            row = stations.setdefault(register["id"], dict(register, occupied=0, free=0, reserved=0,
                                      unavailable=0, sampled=observed, powersKw=list(register.get("powersKw", [])),
                                      freePowersKw=[], observedEvseIds=[]))
            row["observedEvseIds"].append(evse)
            row["sampled"] = min(row["sampled"], changed)
            if power > 0 and power not in row["powersKw"]:
                row["powersKw"].append(power)
            if value == "available":
                row["free"] += 1
                if power > 0:
                    row["freePowersKw"].append(power)
            elif value in {"occupied", "charging"}:
                row["occupied"] += 1
            elif value == "reserved":
                row["reserved"] += 1
            else:
                row["unavailable"] += 1
        yield observed, list(stations.values())


def import_files(archive, static_file, status_files):
    directory = load(archive / "ev-register.json.gz")
    scope = "de" if "stations" in directory else REGION
    register = directory["stations"] if scope == "de" else directory["regions"][REGION]
    matches = static_matches(load(static_file), register)
    if not matches:
        raise ValueError("Keine eindeutige EVSE-Zuordnung zum Ladesäulenregister.")
    samples = list(status_samples((load(path) for path in status_files), matches, int(time.time())))
    if not any(rows for _, rows in samples):
        raise ValueError("Die gelieferten Dateien enthalten keine zugeordneten Belegungsdaten.")
    # Validate all deliveries before persisting any of them.
    for observed, rows in samples:
        store(archive, "ev-enbw", scope, rows, observed)
    print(f"{len(matches)} eindeutige EVSE-IDs, {len(samples)} Statuspublikation(en) importiert.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--static", required=True, type=Path)
    parser.add_argument("--status", required=True, nargs="+", type=Path)
    args = parser.parse_args()
    try:
        import_files(args.archive, args.static, args.status)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Import fehlgeschlagen: {error}\n")
