"""SpritRadar HTTP server. Run with Python 3.10 or later."""
import json
import math
import mimetypes
import os
import re
import sqlite3
import time
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import median
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
BERLIN = ZoneInfo("Europe/Berlin")
FUELS = ("e10", "e5", "diesel")
# Tankerkönig limits the API to one request per minute. The project reuses each
# region's last measurement for at least 12 hours.
REQUEST_SPACING = 61
REGION_INTERVAL = 12 * 3600
API_KEY = os.getenv("TANKERKOENIG_API_KEY", "").strip()
WEB_ORIGIN = os.getenv("SPRITRADAR_WEB_ORIGIN", "").strip()
DATABASE = os.getenv("SPRITRADAR_DB", str(ROOT / "data" / "prices.sqlite3"))
class PriceRequestThrottled(Exception):
    def __init__(self, retry_after):
        self.retry_after = retry_after


class NoCachedPrices(Exception):
    pass


class TankerkoenigPaused(Exception):
    """The provider rejected the key or is restricting request frequency."""

    def __init__(self, retry_after=REGION_INTERVAL):
        self.retry_after = retry_after

PLACES = [
    dict(name="München", region="Bayern", lat=48.1374, lon=11.5755, postal="80331"),
    dict(name="Berlin", region="Berlin", lat=52.5200, lon=13.4050, postal="10115"),
    dict(name="Hamburg", region="Hamburg", lat=53.5500, lon=9.9937, postal="20095"),
    dict(name="Köln", region="Nordrhein-Westfalen", lat=50.9375, lon=6.9603, postal="50667"),
    dict(name="Frankfurt am Main", region="Hessen", lat=50.1109, lon=8.6821, postal="60311"),
    dict(name="Stuttgart", region="Baden-Württemberg", lat=48.7758, lon=9.1829, postal="70173"),
    dict(name="Leipzig", region="Sachsen", lat=51.3397, lon=12.3731, postal="04109"),
]
REGIONS = dict(BB="Brandenburg", BE="Berlin", BW="Baden-Württemberg", BY="Bayern",
               HB="Bremen", HE="Hessen", HH="Hamburg", MV="Mecklenburg-Vorpommern",
               NI="Niedersachsen", NW="Nordrhein-Westfalen", RP="Rheinland-Pfalz",
               SH="Schleswig-Holstein", SL="Saarland", SN="Sachsen",
               ST="Sachsen-Anhalt", TH="Thüringen")
DEMO = [
    ("JET", "Lindwurmstraße 119", -1.32, -1.26, 1699, -20),
    ("Aral", "Rosenheimer Straße 121", 2.43, -1.24, 1719, 0),
    ("Shell", "Schleißheimer Straße 110", -0.96, 2.29, 1729, 10),
    ("Esso", "Tegernseer Landstraße 89", 0.79, -2.72, 1739, -10),
    ("TotalEnergies", "Einsteinstraße 168", 3.26, 0.56, 1759, 20),
    ("OMV", "Nymphenburger Straße 140", -2.84, 0.73, 1769, 0),
    ("AGIP", "Chiemgaustraße 43", 2.10, -3.64, 1779, 30),
    ("AVIA", "Plinganserstraße 132", -2.43, -3.90, 1799, 0),
    ("HEM", "Frankfurter Ring 35", -1.05, 5.12, 1689, -30),
    ("Allguth", "Von-Kahr-Straße 1", -6.50, 3.19, 1709, 0),
    ("SB", "Wasserburger Landstraße 42", 6.18, -0.29, 1719, 0),
    ("Aral", "Forstenrieder Allee 99", -6.32, -6.01, 1749, 0),
]


def read_json(host, query):
    url = f"{host}?{urlencode(query)}"
    request = Request(url, headers={"User-Agent": "SpritRadar/1.0", "Accept": "application/json"})
    with urlopen(request, timeout=9) as response:
        return json.load(response)


def tank_stations(lat, lon, radius, key):
    try:
        result = read_json("https://creativecommons.tankerkoenig.de/json/list.php", {
            "lat": lat, "lng": lon, "rad": radius, "sort": "dist", "type": "all", "apikey": key,
        })
    except HTTPError as error:
        if error.code not in (401, 403, 429):
            raise
        retry = error.headers.get("Retry-After", "")
        raise TankerkoenigPaused(max(REGION_INTERVAL, int(retry)) if retry.isdecimal() else REGION_INTERVAL) from None
    if not result.get("ok"):
        message = str(result.get("message", "")).casefold()
        if any(word in message for word in ("apikey", "api-key", "api key", "gesperrt", "rate limit", "zu viele")):
            raise TankerkoenigPaused()
        raise ValueError("Tankerkönig meldet einen Fehler")
    if not isinstance(result.get("stations"), list):
        raise ValueError("Tankerkönig liefert keine Stationsliste")
    return result["stations"]


@lru_cache(maxsize=1)
def postcodes():
    places = {}
    with zipfile.ZipFile(ROOT / "postal-de.zip") as archive:
        for line in archive.read("DE.txt").decode("utf-8").splitlines():
            fields = line.split("\t")
            _, code, name, region, region_code = fields[:5]
            lat, lon = map(float, fields[9:11])
            if 47 <= lat <= 56 and 5 <= lon <= 16:
                places.setdefault(code, []).append(dict(
                    name=name, region=REGIONS.get(region_code, region), postal=code, lat=lat, lon=lon,
                ))
    for matches in places.values():
        matches.sort(key=lambda place: (len(place["name"]), place["name"]))
    return places


@lru_cache(maxsize=192)
def map_tile(path):
    request = Request(f"https://tile.openstreetmap.org/{path}",
                      headers={"User-Agent": "SpritRadar/1.0", "Accept": "image/png"})
    with urlopen(request, timeout=9) as response:
        tile = response.read(400_000)
    if not tile.startswith(b"\x89PNG\r\n\x1a\n") or len(tile) >= 400_000:
        raise ValueError("Invalid map image")
    return tile


def find_places(query):
    if not query:
        return PLACES
    term = query.casefold()
    local = [place for place in PLACES if term in place["name"].casefold() or place["postal"].startswith(term)]
    # Keep known city centres stable. Other names and postcodes go through geocoding.
    if any(term in (p["name"].casefold(), p["postal"]) for p in local):
        return local
    if query.isdecimal():
        return postcodes().get(query, [])[:8]
    try:
        results = read_json("https://geocoding-api.open-meteo.com/v1/search", {
            "name": query, "count": 10, "language": "de", "countryCode": "DE",
        }).get("results", [])
    except (OSError, ValueError):
        if local:
            return local
        raise
    places = list(local)
    for result in results:
        if result.get("country_code") != "DE":
            continue
        name, lat, lon = result["name"], result["latitude"], result["longitude"]
        if any(p["name"] == name and abs(p["lat"] - lat) + abs(p["lon"] - lon) < .04 for p in places):
            continue
        places.append(dict(name=name, region=result.get("admin1", ""), lat=lat, lon=lon,
                           postal=query if query.isdecimal() else ""))
    return places[:8]


def demo_stations(lat, lon, radius, fuel, now):
    offset = {"e10": 0, "e5": 60, "diesel": -90}[fuel]
    minute = int(now // 120)
    stations = []
    for index, (brand, address, east, north, base, change) in enumerate(DEMO):
        distance = math.hypot(east, north)
        if distance > radius:
            continue
        drift = (0, 0, -10, -10, 0, 10)[(minute + index) % 6]
        stations.append(dict(
            id=f"demo-{index}", brand=brand, name=brand, address=address if abs(lat - 48.1374) < .03
            and abs(lon - 11.5755) < .03 else f"Beispielstandort {index + 1}",
            lat=lat + north / 111, lon=lon + east / (111 * math.cos(math.radians(lat))),
            distance=round(distance, 1), isOpen=True, price=(base + offset + drift) / 1000,
            change=change / 1000 if change else None, changedAt=now - (index + 1) * 437 if change else None,
        ))
    return stations


@contextmanager
def connect():
    Path(DATABASE).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE, timeout=15)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS latest (
            id TEXT, fuel TEXT, price REAL, seen INTEGER, delta REAL, changed INTEGER,
            PRIMARY KEY (id, fuel)
        );
        CREATE TABLE IF NOT EXISTS hourly (
            id TEXT, fuel TEXT, hour INTEGER, price REAL,
            PRIMARY KEY (id, fuel, hour)
        );
        CREATE INDEX IF NOT EXISTS hourly_retention ON hourly (hour);
        CREATE TABLE IF NOT EXISTS fuel_areas (
            lat REAL, lon REAL, attempted REAL NOT NULL, observed INTEGER, stations TEXT,
            PRIMARY KEY (lat, lon)
        );
        CREATE TABLE IF NOT EXISTS fuel_request_limit (
            id INTEGER PRIMARY KEY CHECK (id = 1), next_allowed REAL NOT NULL
        );
    """)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def current_stations(lat, lon, radius, *, allow_fetch=True):
    observed, stations = fetch_area_stations(lat, lon, allow_fetch=allow_fetch)
    return observed, [station for station in stations if station["dist"] <= radius]


def fetch_area_stations(lat, lon, *, allow_fetch=True):
    with connect() as db:
        if allow_fetch:
            db.execute("BEGIN IMMEDIATE")
        started = time.time()
        cached = db.execute("SELECT attempted, observed, stations FROM fuel_areas WHERE lat=? AND lon=?",
                            (lat, lon)).fetchone()
        if not allow_fetch:
            if cached and cached[1] is not None:
                return cached[1], json.loads(cached[2])
            raise NoCachedPrices
        limit = db.execute("SELECT next_allowed FROM fuel_request_limit WHERE id=1").fetchone()
        next_allowed = max(cached[0] + REGION_INTERVAL if cached else 0, limit[0] if limit else 0)
        if started < next_allowed:
            if cached and cached[1] is not None:
                return cached[1], json.loads(cached[2])
            raise PriceRequestThrottled(math.ceil(next_allowed - started))
        db.execute("""INSERT INTO fuel_areas (lat, lon, attempted) VALUES (?, ?, ?)
                      ON CONFLICT(lat, lon) DO UPDATE SET attempted=excluded.attempted""", (lat, lon, started))
        db.execute("INSERT OR REPLACE INTO fuel_request_limit VALUES (1, ?)", (started + REQUEST_SPACING,))
    try:
        # A single query covers every radius offered for this search centre.
        stations = tank_stations(lat, lon, 25, API_KEY)
    except TankerkoenigPaused as error:
        with connect() as db:
            db.execute("UPDATE fuel_request_limit SET next_allowed=MAX(next_allowed, ?) WHERE id=1",
                       (time.time() + error.retry_after,))
        if cached and cached[1] is not None:
            return cached[1], json.loads(cached[2])
        raise PriceRequestThrottled(error.retry_after) from None
    except (OSError, ValueError):
        if cached and cached[1] is not None:
            return cached[1], json.loads(cached[2])
        raise
    now = int(time.time())
    with connect() as db:
        db.execute("UPDATE fuel_areas SET observed=?, stations=? WHERE lat=? AND lon=?",
                   (now, json.dumps(stations), lat, lon))
        db.execute("DELETE FROM hourly WHERE hour < ?", (now - 29 * 86400,))
        for station in stations:
            if not station.get("isOpen"):
                continue
            for fuel in FUELS:
                price = station.get(fuel)
                if type(price) not in (int, float) or price <= 0:
                    continue
                ident = station["id"]
                last = db.execute("SELECT price, delta, changed FROM latest WHERE id=? AND fuel=?",
                                  (ident, fuel)).fetchone()
                delta, changed = (last[1], last[2]) if last else (None, None)
                if last and price != last[0]:
                    delta, changed = round(price - last[0], 3), now
                db.execute("INSERT OR REPLACE INTO latest VALUES (?, ?, ?, ?, ?, ?)",
                           (ident, fuel, price, now, delta, changed))
                db.execute("INSERT OR REPLACE INTO hourly VALUES (?, ?, ?, ?)",
                           (ident, fuel, now - now % 3600, price))
    return now, stations


def live_stations(rows, fuel, now):
    result = []
    with connect() as db:
        for row in rows:
            value = row.get(fuel)
            price = value if row.get("isOpen") and type(value) in (float, int) and value > 0 else None
            delta, changed = None, None
            if price is not None:
                last = db.execute("SELECT delta, changed FROM latest WHERE id=? AND fuel=? AND price=? AND changed<=?",
                                  (row["id"], fuel, price, now)).fetchone()
                if last and last[1] and last[1] > now - 86400:
                    delta, changed = last
            street = " ".join(str(row.get(field) or "") for field in ("street", "houseNumber")).strip()
            result.append(dict(
                id=row["id"], name=row.get("name") or "Tankstelle", brand=row.get("brand") or "Tankstelle",
                address=street, lat=row["lat"], lon=row["lng"], distance=row["dist"],
                isOpen=bool(row.get("isOpen")), price=price, change=delta, changedAt=changed,
            ))
    return result


def forecast(stations, fuel, now, demo):
    today = datetime.fromtimestamp(now, BERLIN).date()
    baseline = [s["price"] for s in stations if s["price"] is not None]
    daily = {}
    if not demo and baseline:
        with connect() as db:
            for station in stations:
                if station["price"] is None:
                    continue
                rows = db.execute("SELECT hour, price FROM hourly WHERE id=? AND fuel=? AND hour>=?",
                                  (station["id"], fuel, now - 28 * 86400))
                by_day = {}
                for hour, price in rows:
                    day = datetime.fromtimestamp(hour, BERLIN).date()
                    if day < today:
                        by_day.setdefault(day, []).append(price)
                for day, samples in by_day.items():
                    if len(samples) >= 2:
                        daily.setdefault(day, []).append(median(samples) - station["price"])
    variations = []
    for day, samples in sorted(daily.items()):
        if len(samples) >= max(2, math.ceil(len(baseline) / 2)):
            variations.append((day, median(samples)))
    mode = "demo" if demo else "history" if len(variations) >= 7 else "baseline"
    points = []
    for index in range(7):
        day = today + timedelta(days=index + 1)
        estimate, spread = None, None
        if baseline:
            estimate = median(baseline)
            if demo:
                estimate += (0, -.024, -.044, -.032, -.016, .007, .019)[index]
                spread = .017 + index * .003
            elif mode == "history":
                weekday = [value for date, value in variations if date.weekday() == day.weekday()]
                reference = median(value for _, value in variations)
                estimate += (median(weekday) - reference) * .65 if weekday else 0
                spread = max(.012, median(abs(value - reference) for _, value in variations))
                spread += index * .003
        points.append(dict(date=day.isoformat(), price=round(estimate, 3) if estimate is not None else None,
                           low=round(estimate - spread, 3) if spread else None,
                           high=round(estimate + spread, 3) if spread else None))
    return dict(mode=mode, historyDays=len(variations), points=points)


def area(params, demo, *, allow_fetch=True):
    lat, lon, radius = (float(params[key][0]) for key in ("lat", "lon", "radius"))
    fuel = params["fuel"][0]
    if not (47 <= lat <= 56 and 5 <= lon <= 16 and 1 <= radius <= 25 and fuel in FUELS):
        raise ValueError("Ungültiges Gebiet oder ungültiger Kraftstoff.")
    lat, lon = round(lat, 5), round(lon, 5)
    now = int(time.time())
    if demo:
        updated = now
        stations = demo_stations(lat, lon, radius, fuel, now)
    else:
        updated, rows = current_stations(lat, lon, radius, allow_fetch=allow_fetch)
        stations = live_stations(rows, fuel, updated)
    return dict(mode="demo" if demo else "live", stations=stations, updated=updated,
                forecast=forecast(stations, fuel, now, demo))


class Handler(BaseHTTPRequestHandler):
    def send_json(self, payload, status=200):
        self.respond(json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

    def respond(self, content, mime, status=200, cache=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if WEB_ORIGIN and urlsplit(self.path).path == "/api/postcode-fuel" and self.headers.get("Origin") == WEB_ORIGIN:
            self.send_header("Access-Control-Allow-Origin", WEB_ORIGIN)
            self.send_header("Vary", "Origin")
        self.send_header("Cache-Control", cache or ("no-store" if "json" in mime else "no-cache"))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        request = urlsplit(self.path)
        params = parse_qs(request.query)
        if request.path == "/api/config":
            self.send_json(dict(mode="live" if API_KEY else "demo", places=PLACES))
        elif request.path == "/api/places":
            try:
                self.send_json(dict(places=find_places(params.get("q", [""])[0].strip()[:100])))
            except (OSError, ValueError, KeyError):
                self.send_json(dict(error="Ortssuche ist gerade nicht erreichbar."), 502)
        elif request.path in {"/api/area", "/api/postcode-fuel"}:
            if request.path == "/api/postcode-fuel":
                if not WEB_ORIGIN or self.headers.get("Origin") != WEB_ORIGIN:
                    self.send_json(dict(error="Diese Webseite darf keine Preise über diesen Server abfragen."), 403)
                    return
                if not API_KEY:
                    self.send_json(dict(error="Auf dem Preisserver ist kein Tankerkönig-Schlüssel eingerichtet."), 503)
                    return
                places = postcodes().get(params.get("postal", [""])[0])
                if not places:
                    self.send_json(dict(error="Keine gültige deutsche PLZ gefunden."), 400)
                    return
                params.update(lat=[places[0]["lat"]], lon=[places[0]["lon"]])
            try:
                allow_fetch = request.path == "/api/area" or params.get("collect") == ["1"]
                self.send_json(area(params, not API_KEY, allow_fetch=allow_fetch and self.command == "GET"))
            except NoCachedPrices:
                self.send_json(dict(error="Für diese PLZ liegt noch keine Preismessung vor."), 404)
            except PriceRequestThrottled as error:
                self.send_json(dict(error="Ein neuer Preisabruf ist aufgrund des Abruflimits noch nicht möglich.",
                                    retryAfter=error.retry_after), 429)
            except (OSError, ValueError, KeyError, sqlite3.Error):
                self.send_json(dict(error="Die Preise konnten nicht geladen werden. Bitte erneut versuchen."), 502)
        elif match := re.fullmatch(r"/tiles/(\d{1,2})/(\d{1,6})/(\d{1,6})\.png", request.path):
            zoom, x, y = map(int, match.groups())
            if not (7 <= zoom <= 17 and x < 2 ** zoom and y < 2 ** zoom):
                self.send_error(404)
                return
            try:
                self.respond(map_tile(f"{zoom}/{x}/{y}.png"), "image/png", cache="public, max-age=604800")
            except (OSError, ValueError):
                self.send_error(502)
        else:
            filename = "index.html" if request.path == "/" else request.path.lstrip("/")
            target = (STATIC / filename).resolve()
            if not target.is_relative_to(STATIC) or not target.is_file():
                self.send_error(404)
                return
            mime = mimetypes.guess_type(target)[0] or "application/octet-stream"
            self.respond(target.read_bytes(), mime)

    def log_message(self, fmt, *args):
        if not self.path.startswith("/tiles/"):
            super().log_message(fmt, *args)


if __name__ == "__main__":
    port = int(os.getenv("PORT", "3000"))
    print(f"SpritRadar hört auf Port {port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
