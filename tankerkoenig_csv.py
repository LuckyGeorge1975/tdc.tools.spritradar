"""Read Tankerkönig price changes from a local copy of the historical CSV archive."""

import csv
import math
from datetime import datetime, time, timedelta
from itertools import groupby

from server import BERLIN, FUELS


def price_changes(path, station_ids):
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source, strict=True)
        if not {"date", "station_uuid", *FUELS}.issubset(rows.fieldnames or []):
            raise ValueError(f"Tankerkönig-Spalten fehlen in {path.name}.")
        for row in rows:
            ident = row["station_uuid"]
            if ident not in station_ids:
                continue
            changed = datetime.fromisoformat(row["date"])
            if changed.utcoffset() is None:
                raise ValueError(f"Zeitstempel ohne Zeitzone in {path.name}, Zeile {rows.line_num}.")
            prices = {}
            for fuel in FUELS:
                value = float(row[fuel]) if row[fuel] else 0
                prices[fuel] = value if math.isfinite(value) and value > 0 else None
            yield changed.timestamp(), ident, prices


def historical_samples(root, station_ids, first_day, today):
    if not station_ids or first_day >= today:
        return []
    seed_day = first_day - timedelta(days=2)
    files = []
    for offset in range((today - seed_day).days):
        day = seed_day + timedelta(days=offset)
        path = root / "prices" / f"{day:%Y}" / f"{day:%m}" / f"{day:%Y-%m-%d}-prices.csv"
        files.append((day, path if path.is_file() else None))

    samples = []
    # A missing file may contain changes or removals. Each consecutive block starts without carried prices.
    for available, group in groupby(files, key=lambda entry: entry[1] is not None):
        if not available:
            continue
        block = list(group)
        changes = iter(sorted((change for _, path in block for change in price_changes(path, station_ids)),
                              key=lambda change: change[0]))
        pending = next(changes, None)
        prices = {}
        for day, _ in block:
            if day < first_day:
                continue
            for hour in (8, 18):
                observed = int(datetime.combine(day, time(hour), BERLIN).timestamp())
                while pending is not None and pending[0] <= observed:
                    changed, ident, values = pending
                    prices[ident] = (changed, values)
                    pending = next(changes, None)
                rows = [dict(id=ident, **values) for ident, (changed, values) in prices.items()
                        if observed - changed <= 48 * 3600]
                if rows:
                    samples.append(dict(observed=observed, rows=rows))
    return samples
