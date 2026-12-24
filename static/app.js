"use strict";

const $ = (id) => document.getElementById(id);
const fuelNames = {e10: "Super E10", e5: "Super E5", diesel: "Diesel"};
const precise = new Intl.NumberFormat("de-DE", {minimumFractionDigits: 3, maximumFractionDigits: 3});
const cents = new Intl.NumberFormat("de-DE", {maximumFractionDigits: 1});
const clock = new Intl.DateTimeFormat("de-DE", {hour: "2-digit", minute: "2-digit", timeZone: "Europe/Berlin"});
const dayName = new Intl.DateTimeFormat("de-DE", {weekday: "long"});
const shortDay = new Intl.DateTimeFormat("de-DE", {weekday: "short"});
const dateLabel = new Intl.DateTimeFormat("de-DE", {day: "2-digit", month: "2-digit"});
const fullDate = new Intl.DateTimeFormat("de-DE", {weekday: "long", day: "numeric", month: "long"});
const measurementDate = new Intl.DateTimeFormat("de-DE", {
  day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: "Europe/Berlin",
});
const pages = document.querySelector('meta[name="spritradar-mode"]').content === "pages";
const locationStorageKey = "spritradar.location.v1";
const settingsStorageKey = "spritradar.settings.v1";
const defaultPreferences = {provider: "", fuel: "e10", minimumPower: 0, maximumOccupancy: 100};
const powerLabels = {all: "", 50: "≤ 50 kW", 150: "≤ 150 kW", fast: "> 150 kW"};
const evSnapshotMaxAge = 9 * 3600;
const state = {
  place: {name: "München", region: "Bayern", lat: 48.1374, lon: 11.5755},
  radius: 5, fuel: "e10", sort: "price", data: null, places: [],
  mode: null, selectedDay: null, loading: false,
  ev: null, evLimit: 6, evError: false, gps: null, gpsRestored: false,
  view: "tanken", power: "all", preferences: loadPreferences(),
  placeIndex: new Set(), chargingTiles: null, registerUpdated: null, publishedAt: null,
  fuelApiUrl: null,
};
const viewport = $("map-viewport");
const map = {lat: state.place.lat, lon: state.place.lon, zoom: 12, tiles: new Map()};
let areaRequest, placeRequest, placeTimer, evRequest;
let gpsRequest = 0;
let chartCoordinates = [];

function loadPreferences() {
  try {
    const saved = JSON.parse(localStorage.getItem(settingsStorageKey));
    if (saved && typeof saved === "object") {
      return {
        provider: typeof saved.provider === "string" ? saved.provider.trim().slice(0, 120) : "",
        fuel: Object.hasOwn(fuelNames, saved.fuel) ? saved.fuel : "e10",
        minimumPower: Number.isFinite(saved.minimumPower) && saved.minimumPower >= 0 ? saved.minimumPower : 0,
        maximumOccupancy: Number.isFinite(saved.maximumOccupancy) && saved.maximumOccupancy >= 0 &&
          saved.maximumOccupancy <= 100 ? saved.maximumOccupancy : 100,
      };
    }
  } catch {
    // The defaults also work when browser storage is disabled.
  }
  return {...defaultPreferences};
}

function syncFuel(value) {
  state.fuel = value;
  document.querySelectorAll("[data-fuel]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.fuel === value));
  });
}

function syncPower(value) {
  state.power = value;
  document.querySelectorAll("[data-power]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.power === value));
  });
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function icon(name, classes = "") {
  return `<span class="icon ${classes}" aria-hidden="true">${name}</span>`;
}

async function getJSON(path, params, signal, refresh) {
  if (refresh) {
    const timeout = AbortSignal.timeout(15000);
    signal = signal ? AbortSignal.any([signal, timeout]) : timeout;
  }
  let url;
  const remoteFuel = pages && path === "/api/area" && params.postal;
  if (remoteFuel) {
    url = new URL(state.fuelApiUrl);
    url.search = new URLSearchParams({postal: params.postal, radius: params.radius, fuel: params.fuel,
      collect: params.requestPrices ? "1" : "0"});
  } else if (pages) {
    if (path === "/api/places") {
      return {places: await searchPublishedPlaces(params.q, signal)};
    }
    if (path === "/api/ev" && state.chargingTiles) return loadChargingTiles(signal, refresh);
    const file = path === "/api/config" ? "config.json" : path === "/api/ev"
      ? `ev/${state.place.id}.json` : `${state.place.id}/${params.radius}.json`;
    url = new URL(`data/${file}`, document.baseURI);
    if (path !== "/api/config" && state.publishedAt) url.searchParams.set("v", state.publishedAt);
    if (refresh) url.searchParams.set("refresh", refresh);
  } else {
    url = new URL(path, location.origin);
    url.search = new URLSearchParams(params || {});
  }
  const response = await fetch(url, {signal, cache: refresh ? "no-store" : "no-cache"});
  if (!response.ok && pages && !remoteFuel) {
    throw new Error("Die zuletzt veröffentlichten Messwerte konnten nicht geladen werden.");
  }
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || "Die Anfrage ist fehlgeschlagen.");
    error.retryAfter = data.retryAfter;
    error.status = response.status;
    throw error;
  }
  return pages && path === "/api/area" && !remoteFuel ? data[params.fuel] : data;
}

async function publishedData(path, signal, refresh) {
  const url = new URL(`data/${path}`, document.baseURI);
  if (state.publishedAt) url.searchParams.set("v", state.publishedAt);
  if (refresh) url.searchParams.set("refresh", refresh);
  const response = await fetch(url, {signal, cache: refresh ? "no-store" : "default"});
  if (!response.ok) throw new Error("Die veröffentlichten Daten konnten nicht geladen werden.");
  return response.json();
}

function searchKey(value) {
  return value.toLocaleLowerCase("de").replaceAll("ß", "ss")
    .normalize("NFD").replace(/[^a-z0-9]/g, "");
}

async function searchPublishedPlaces(query, signal) {
  const key = searchKey(query);
  if (key.length < 2) return [];
  const numeric = /^[0-9]+$/.test(key);
  const known = state.places.filter((place) => numeric ? place.postal.startsWith(key)
    : searchKey(place.name).startsWith(key) || searchKey(place.id).startsWith(key));
  if (known.some((place) => key === place.postal || key === searchKey(place.name))) return known.slice(0, 8);
  const prefix = `${numeric ? "plz" : "ort"}-${key.slice(0, 2)}`;
  if (!state.placeIndex.has(prefix)) return known.slice(0, 8);
  const items = await publishedData(`orte/${prefix}.json`, signal);
  const choices = new Map(known.map((place) => [place.postal, place]));
  const seenNames = new Set(known.map((place) => searchKey(place.name) + "/" + place.region));
  for (const [postal, name, region, lat, lon] of items) {
    if (choices.size >= 8) break;
    const nameKey = searchKey(name) + "/" + region;
    if (!(numeric ? postal.startsWith(key) : searchKey(name).startsWith(key)) ||
        choices.has(postal) || (!numeric && seenNames.has(nameKey))) continue;
    choices.set(postal, state.places.find((place) => place.postal === postal) ||
      {id: `plz-${postal}`, postal, name, region, lat, lon, maxRadius: 25});
    seenNames.add(nameKey);
  }
  return [...choices.values()];
}

async function loadChargingTiles(signal, refresh) {
  const center = state.gps || state.place;
  const radius = state.place.maxRadius;
  const latMargin = radius / 110;
  const lonMargin = radius / 60;
  const tiles = [];
  for (let lat = Math.floor((center.lat - latMargin) * 2); lat <= Math.floor((center.lat + latMargin) * 2); lat++) {
    for (let lon = Math.floor((center.lon - lonMargin) * 2); lon <= Math.floor((center.lon + lonMargin) * 2); lon++) {
      const tile = `${lat}-${lon}`;
      if (state.chargingTiles.has(tile)) tiles.push(publishedData(`laden-de/${tile}.json`, signal, refresh));
    }
  }
  const stations = (await Promise.all(tiles)).flat().map((station) => ({
    ...station, distance: distanceKm(center, station),
  })).filter((station) => station.distance <= radius);
  stations.sort((a, b) => (a.source === "register") - (b.source === "register") || a.distance - b.distance);
  return {stations, hasFeed: stations.some((station) => station.source !== "register"), registerUpdated: state.registerUpdated};
}

function status(message = "") {
  $("message").textContent = message;
  $("message").hidden = !message;
}

function renderAreaLabels() {
  const {name, region} = state.place;
  const place = region && name !== region ? `${name}, ${region}` : name;
  const display = state.gps && name !== "Mein Standort" ? `Mein Standort · ${place}` : place;
  $("map-area").textContent = state.gps ? "Mein Standort" : name;
  $("map-area").title = name;
  $("station-subtitle").textContent = `${fuelNames[state.fuel]} · Preis pro Liter`;
  $("chart-title").textContent = `${fuelNames[state.fuel]} · € / l`;
  $("fuel-context").textContent = `${display} · ${state.radius} km · ${fuelNames[state.fuel]}`;
}

function publishedPriceArea() {
  return state.places.some((place) => place.id === state.place.id);
}

function remotePostcode() {
  return pages && state.fuelApiUrl && state.place.postal;
}

function setMode(mode) {
  state.mode = mode;
  renderMode();
}

function renderMode() {
  const charging = state.view === "laden";
  const measured = charging ? Boolean(state.ev?.hasFeed) : state.mode === "live" || state.mode === "snapshot";
  $("mode").classList.toggle("live", measured);
  const label = charging ? "Ladedaten" : measured ? "Messwerte" : state.mode === "demo" ? "Beispieldaten"
    : state.mode === "unavailable" ? "Keine Messwerte" : "Datenquelle …";
  $("mode-text").textContent = label;
  $("mode").setAttribute("aria-label", `${label} – Quellen und Aktualisierung`);
}

async function loadArea({reset = false, requestPrices = false, refresh, widen = false} = {}) {
  areaRequest?.abort();
  const postal = remotePostcode();
  const published = publishedPriceArea();
  if (pages && state.places.length && !published && !postal) {
    state.loading = false;
    state.data = null;
    state.selectedDay = null;
    $("refresh").setAttribute("aria-busy", "false");
    $("station-list").setAttribute("aria-busy", "false");
    setMode("unavailable");
    status("Für dieses Gebiet sind noch keine Tankstellenpreise veröffentlicht.");
    renderData();
    return;
  }
  const controller = new AbortController();
  areaRequest = controller;
  state.loading = true;
  if (reset) {
    state.data = null;
    state.selectedDay = null;
    renderData();
  }
  $("refresh").setAttribute("aria-busy", "true");
  $("station-list").setAttribute("aria-busy", "true");
  status();
  const previous = state.data;
  try {
    const {lat, lon} = state.gps || state.place;
    const params = {lat, lon, radius: pages && state.gps ? state.place.maxRadius : state.radius, fuel: state.fuel};
    let data;
    let archiveFallback = false;
    if (postal) {
      try {
        const remote = {...params, postal, requestPrices};
        data = await getJSON("/api/area", remote, controller.signal, refresh || Date.now());
      } catch (error) {
        if (controller.signal.aborted || !published) throw error;
        archiveFallback = requestPrices || error.status !== 404;
      }
    }
    data ??= await getJSON("/api/area", params, controller.signal, refresh);
    if (controller.signal.aborted) return;
    const wider = pages ? Math.min(10, state.place.maxRadius) : state.radius;
    if (widen && state.radius < wider && !stationsInRadius(data.stations).length) {
      const expanded = state.gps ? data : await getJSON("/api/area", {
        ...params, radius: wider, postal: data.mode === "live" ? postal : null,
      }, controller.signal, refresh);
      if (controller.signal.aborted) return;
      if (expanded.stations.some((station) => (state.gps ? distanceKm(state.gps, station) : station.distance) <= wider)) {
        data = expanded;
        state.radius = wider;
        updateRadii();
        renderGpsStatus();
      }
    }
    state.data = pages && (state.gps || data.mode === "live") ? {...data, stations: stationsInRadius(data.stations)} : data;
    setMode(data.mode);
    if (archiveFallback) status("Live-Abruf momentan nicht verfügbar. Letzte veröffentlichte Preise geladen.");
    else if (refresh) {
      if (data.mode === "demo") status("Geprüft. Für dieses Gebiet sind nur Beispieldaten verfügbar.");
      else if (!previous || previous.mode === "demo" || data.updated > previous.updated) status("Neuere Preismessung geladen.");
      else if (data.forecast.generatedAt > previous.forecast.generatedAt) {
        status("Prognose aktualisiert. Der Preisstand ist unverändert.");
      } else status("Geprüft. Keine neuere Preismessung verfügbar.");
    }
  } catch (error) {
    if (controller.signal.aborted) return;
    if (!state.data) setMode("unavailable");
    if (error.retryAfter) {
      const next = measurementDate.format(Date.now() + error.retryAfter * 1000);
      status(`${error.message} Erneut abrufbar ab ${next} Uhr.`);
    } else {
      status(state.data ? "Aktualisierung fehlgeschlagen. Die zuletzt geladenen Preise bleiben sichtbar." : error.message);
    }
  } finally {
    if (!controller.signal.aborted) {
      state.loading = false;
      $("refresh").setAttribute("aria-busy", "false");
      $("station-list").setAttribute("aria-busy", "false");
      renderData();
    }
  }
}

function sortedStations() {
  const stations = [...(state.data?.stations || [])];
  const byPrice = (a, b) => (a.price ?? Infinity) - (b.price ?? Infinity) || a.distance - b.distance;
  if (state.sort === "distance") return stations.sort((a, b) => a.distance - b.distance || byPrice(a, b));
  if (state.sort === "change") return stations.sort((a, b) => (b.changedAt || 0) - (a.changedAt || 0) || byPrice(a, b));
  return stations.sort(byPrice);
}

function lowestPrice(stations) {
  return Math.min(...stations.flatMap((station) => station.price === null ? [] : [station.price]));
}

function priceMarkup(value) {
  const formatted = precise.format(value);
  return `${formatted.slice(0, -1)}<sup class="minor">${formatted.slice(-1)}</sup>`;
}

function deltaMarkup(station) {
  if (!station.change) return "";
  const lower = station.change < 0;
  const amount = cents.format(Math.abs(station.change) * 100);
  return `<span class="delta ${lower ? "down" : "up"}" title="Erfasst um ${clock.format(station.changedAt * 1000)} Uhr">
    ${icon(lower ? "arrow_downward" : "arrow_upward")}${lower ? "−" : "+"}${amount} ct</span>`;
}

function stationRow(station, bestPrice) {
  const best = station.price === bestPrice;
  const brand = station.brand;
  const color = {JET: "badge-yellow", Aral: "badge-blue", Shell: "badge-yellow", Esso: "badge-red",
    TotalEnergies: "badge-red", OMV: "badge-blue"}[brand] || "";
  const price = station.price === null
    ? `<small>${station.isOpen ? "Kein Preis" : "Geschlossen"}</small>`
    : `<strong aria-label="${precise.format(station.price)} Euro pro Liter">${priceMarkup(station.price)} <small>€</small></strong>${deltaMarkup(station)}`;
  return `<button class="station-row" type="button" data-station="${escapeHtml(station.id)}">
    <span class="station-badge ${color}">${icon("local_gas_station")}</span>
    <span class="station-info">
      <span class="station-name">${escapeHtml(brand)}</span>
      <span class="station-address">${escapeHtml(station.address || station.name)}</span>
      <span class="station-distance">${cents.format(station.distance)} km</span>
    </span>
    <span class="station-cost ${best ? "best" : ""}">${price}</span>
    ${icon("chevron_right", "chevron")}
  </button>`;
}

function renderData() {
  const stations = sortedStations();
  const best = lowestPrice(stations);
  renderAreaLabels();
  $("updated").textContent = state.data ? measurementDate.format(state.data.updated * 1000) : "–";
  if ((state.mode === "snapshot" || state.mode === "live") && state.data &&
      Date.now() / 1000 - state.data.updated >= 12 * 3600 && $("message").hidden) {
    status("Die letzte Preismessung liegt mindestens zwölf Stunden zurück.");
  }
  $("map-count").textContent = state.data
    ? `${stations.length} ${stations.length === 1 ? "Tankstelle" : "Tankstellen"} · ${state.radius} km`
    : "";
  $("station-list").innerHTML = stations.length ? stations.slice(0, 4).map((s) => stationRow(s, best)).join("")
    : `<div class="empty">${state.loading ? "Preise werden geladen …" : state.data
      ? "Keine Tankstellen in diesem Umkreis." : "Keine Preisdaten verfügbar."}</div>`;
  $("all-stations").hidden = stations.length <= 4;
  $("all-stations").innerHTML = `Alle ${stations.length} Tankstellen ${icon("arrow_forward")}`;
  const cheapest = stations.filter((station) => station.price === best)
    .sort((a, b) => a.distance - b.distance)[0];
  $("current-price").innerHTML = cheapest
    ? `<strong class="metric-value">${precise.format(best)} <small>€ / l</small></strong>
      <p class="metric-meta">${escapeHtml(cheapest.brand)} · ${cents.format(cheapest.distance)} km${state.mode === "demo" ? " · Beispielpreis" : ""}</p>
      <button class="metric-detail" type="button" data-station="${escapeHtml(cheapest.id)}">Tankstelle ${icon("arrow_forward")}</button>`
    : `<p class="metric-empty">${state.loading ? "Preise werden geladen …" : "Kein Preis verfügbar"}</p>`;
  renderPins();
  renderForecast();
}

function showDialog(title, body) {
  $("dialog-title").textContent = title;
  $("dialog-body").innerHTML = body;
  if (!$("dialog").open) $("dialog").showModal();
  else $("dialog").querySelector(".icon-button").focus();
}

function stationDetails(station) {
  const {price, changedAt, change, isOpen, address, distance, lat, lon, name, brand} = station;
  const changeText = changedAt && change ? `<p>Letzte erfasste Änderung: <strong>${change < 0 ? "−" : "+"}${cents.format(Math.abs(change) * 100)} ct</strong> · ${fullDate.format(new Date(changedAt * 1000))}, ${clock.format(changedAt * 1000)} Uhr.</p>`
    : '<p class="dialog-note">Keine erfasste Preisänderung in den letzten 24 Stunden.</p>';
  const directions = state.mode === "live" || state.mode === "snapshot"
    ? `<a class="directions" href="https://www.openstreetmap.org/?mlat=${Number(lat)}&amp;mlon=${Number(lon)}#map=17/${Number(lat)}/${Number(lon)}" target="_blank" rel="noopener">Standort öffnen ${icon("arrow_forward")}</a>`
    : '<p class="dialog-note">Beispielstandort im Demo-Modus.</p>';
  const history = station.history?.length ? `<table class="history-table">
    <caption>Letzte Stichproben · ${fuelNames[state.fuel]}</caption><thead><tr><th>Zeitpunkt</th><th>€ / l</th></tr></thead>
    <tbody>${[...station.history].reverse().map((sample) => `<tr><td>${measurementDate.format(sample.at * 1000)}</td>
    <td>${precise.format(sample.price)}</td></tr>`).join("")}</tbody></table>` : "";
  showDialog(brand, `<div class="dialog-copy">
    <p>${escapeHtml(address || name)} · ${cents.format(distance)} km vom Suchort</p>
    <p class="dialog-price"><strong>${price === null ? "Kein Preis verfügbar" : `${precise.format(price)} €/l`}</strong></p>
    <p>${fuelNames[state.fuel]} · ${isOpen ? "Geöffnet" : "Geschlossen"}</p>
    ${changeText}${history}${directions}</div>`);
}

function closePlaces() {
  clearTimeout(placeTimer);
  placeRequest?.abort();
  $("place-results").hidden = true;
}

function showPlaces(places) {
  const results = $("place-results");
  results.hidden = false;
  results.innerHTML = places.length ? places.map((place, i) => `<button type="button" data-place="${i}">
    ${icon("location_on")}<span><strong>${escapeHtml(place.name)}</strong>
    <small>${escapeHtml([place.postal, place.region].filter(Boolean).join(" · "))}</small></span></button>`).join("")
    : "<p>Kein Ort in Deutschland gefunden.</p>";
}

async function searchPlaces({acceptSingle = false} = {}) {
  clearTimeout(placeTimer);
  placeRequest?.abort();
  const query = $("place-input").value.trim();
  if (query.length < 2) {
    $("place-results").hidden = false;
    state.results = state.places;
    showPlaces(state.places);
    return;
  }
  const controller = new AbortController();
  placeRequest = controller;
  try {
    const {places} = await getJSON("/api/places", {q: query}, controller.signal);
    if (controller.signal.aborted) return;
    if (acceptSingle && places.length === 1) {
      selectPlace(places[0]);
      return;
    }
    state.results = places;
    showPlaces(places);
  } catch {
    if (controller.signal.aborted) return;
    $("place-results").hidden = false;
    $("place-results").innerHTML = "<p>Ortssuche gerade nicht erreichbar.</p>";
  }
}

function setPlace(place, gps = null, gpsRestored = false) {
  state.place = place;
  state.gps = gps;
  state.gpsRestored = gpsRestored;
  $("gps").setAttribute("aria-pressed", String(Boolean(gps)));
  $("place-input").value = gps ? "Mein Standort" : place.name;
  updateRadii();
  renderGpsStatus();
  resetMap();
}

function selectPlace(place, gps = null) {
  cancelGpsRequest();
  closePlaces();
  setPlace(place, gps);
  try {
    const saved = pages ? {placeId: place.id, place, gps} : {place, gps};
    localStorage.setItem(locationStorageKey, JSON.stringify(saved));
  } catch {
    // The selection still works when browser storage is disabled.
  }
  loadArea({reset: true, requestPrices: true, widen: true});
  if (pages) loadEv();
}

function validPosition(position) {
  return position && typeof position.lat === "number" && typeof position.lon === "number" &&
    position.lat >= 47 && position.lat <= 56 && position.lon >= 5 && position.lon <= 16;
}

function savedPlace() {
  let saved;
  try {
    saved = JSON.parse(localStorage.getItem(locationStorageKey));
  } catch {
    return;
  }
  if (!saved) return;
  const place = pages ? state.places.find((item) => item.id === saved.placeId) ||
    (saved.place && {...saved.place, maxRadius: 25}) : saved.place;
  if (!validPosition(place) || typeof place.name !== "string" || !place.name.trim()) return;
  const gps = validPosition(saved.gps) && (!pages || distanceKm(saved.gps, place) <= place.maxRadius)
    ? saved.gps : null;
  return {place, gps};
}

function distanceKm(a, b) {
  const radians = (degrees) => degrees * Math.PI / 180;
  const latitude = Math.sin(radians(b.lat - a.lat) / 2);
  const longitude = Math.sin(radians(b.lon - a.lon) / 2);
  const haversine = latitude ** 2 + Math.cos(radians(a.lat)) * Math.cos(radians(b.lat)) * longitude ** 2;
  return 12742 * Math.asin(Math.sqrt(Math.min(1, haversine)));
}

function stationsInRadius(stations) {
  const nearby = state.gps ? stations.map((station) => ({
    ...station, distance: distanceKm(state.gps, station),
  })) : stations;
  return nearby.filter((station) => station.distance <= state.radius);
}

function renderGpsStatus(message = "") {
  if (!message && state.gps) {
    const partial = pages && publishedPriceArea() && distanceKm(state.gps, state.place) + state.radius > state.place.maxRadius;
    const prefix = state.gpsRestored ? "Gespeicherter Standort." : "GPS aktiv.";
    message = partial ? `${prefix} Die veröffentlichten Tankpreise decken diesen Suchradius teilweise ab.`
      : `${prefix} Entfernungen werden ab diesem Standort berechnet.`;
  }
  $("gps-status").textContent = message;
  $("gps-status").hidden = !message;
}

function cancelGpsRequest() {
  if ($("gps").getAttribute("aria-busy") !== "true") return;
  gpsRequest++;
  $("gps").removeAttribute("aria-busy");
  $("gps").disabled = false;
  renderGpsStatus();
}

async function nearestPostcode(gps) {
  const tiles = [];
  const lat = Math.floor(gps.lat * 2);
  const lon = Math.floor(gps.lon * 2);
  for (let y = lat - 1; y <= lat + 1; y++) {
    for (let x = lon - 1; x <= lon + 1; x++) {
      const key = `geo-${y}-${x}`;
      if (state.placeIndex.has(key)) tiles.push(publishedData(`orte/${key}.json`));
    }
  }
  const centers = (await Promise.all(tiles)).flat().map(([postal, name, region, lat, lon]) => {
    const published = state.places.find((place) => place.postal === postal);
    const place = published || {id: `plz-${postal}`, postal, name, region, lat, lon, maxRadius: 25};
    return {place, km: distanceKm(gps, place)};
  });
  return centers.filter(({km}) => km <= 10).sort((a, b) => a.km - b.km)[0]?.place;
}

function locate() {
  closePlaces();
  if (!window.isSecureContext || !navigator.geolocation) {
    renderGpsStatus("Standortbestimmung ist in diesem Browser oder auf dieser Seite nicht verfügbar.");
    return;
  }
  const request = ++gpsRequest;
  $("gps").disabled = true;
  $("gps").setAttribute("aria-busy", "true");
  renderGpsStatus("Dein Standort wird ermittelt …");
  const finish = () => {
    $("gps").disabled = false;
    $("gps").removeAttribute("aria-busy");
  };
  navigator.geolocation.getCurrentPosition(async ({coords}) => {
    if (request !== gpsRequest) return;
    const gps = {lat: coords.latitude, lon: coords.longitude};
    if (pages && validPosition(gps)) {
      const nearbyPublished = state.places.map((place) => ({place, km: distanceKm(gps, place)}))
        .filter(({place, km}) => km <= place.maxRadius).sort((a, b) => a.km - b.km)[0];
      const nearby = state.fuelApiUrl ? await nearestPostcode(gps).catch(() => undefined) : null;
      if (request !== gpsRequest) return;
      finish();
      selectPlace(nearby || nearbyPublished?.place || {name: "Mein Standort", id: null, maxRadius: 25, ...gps}, gps);
    } else if (validPosition(gps)) {
      finish();
      selectPlace({name: "Mein Standort", ...gps}, gps);
    } else {
      finish();
      renderGpsStatus("Dein Standort liegt außerhalb des unterstützten Suchgebiets in Deutschland.");
    }
  }, (error) => {
    if (request !== gpsRequest) return;
    finish();
    renderGpsStatus(error.code === 1 ? "Standortzugriff wurde nicht erlaubt. Du kannst Ort oder PLZ eingeben."
      : "Der Standort konnte nicht ermittelt werden. Versuche es erneut oder suche nach Ort oder PLZ.");
  }, {timeout: 10000});
}

function updateRadii() {
  if (!pages) return;
  const select = $("radius");
  const limit = state.place.maxRadius;
  for (const option of select.options) {
    option.disabled = Number(option.value) > limit;
    option.hidden = option.disabled;
  }
  state.radius = Math.min(state.radius, limit);
  select.value = String(state.radius);
}

function projected(lat, lon, zoom) {
  const scale = 256 * 2 ** zoom;
  const sin = Math.sin(lat * Math.PI / 180);
  return {x: (lon + 180) / 360 * scale,
    y: (.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * scale};
}

function unprojected(x, y, zoom) {
  const scale = 256 * 2 ** zoom;
  return {lon: x / scale * 360 - 180,
    lat: Math.atan(Math.sinh(Math.PI * (1 - 2 * y / scale))) * 180 / Math.PI};
}

function renderMap() {
  const width = viewport.clientWidth;
  const height = viewport.clientHeight;
  if (!width || !height) return;
  const tileZoom = Math.min(17, Math.ceil(map.zoom));
  const factor = 2 ** (map.zoom - tileZoom);
  const center = projected(map.lat, map.lon, tileZoom);
  const left = center.x - width / (2 * factor);
  const top = center.y - height / (2 * factor);
  const visible = new Set();
  for (let x = Math.floor(left / 256); x <= Math.floor((left + width / factor) / 256); x++) {
    for (let y = Math.floor(top / 256); y <= Math.floor((top + height / factor) / 256); y++) {
      if (x < 0 || y < 0 || x >= 2 ** tileZoom || y >= 2 ** tileZoom) continue;
      const key = `${tileZoom}/${x}/${y}`;
      visible.add(key);
      let tile = map.tiles.get(key);
      if (!tile) {
        tile = new Image();
        tile.alt = "";
        tile.draggable = false;
        tile.src = pages ? `https://tile.openstreetmap.org/${key}.png` : `/tiles/${key}.png`;
        tile.addEventListener("error", () => { tile.hidden = true; }, {once: true});
        $("tiles").append(tile);
        map.tiles.set(key, tile);
      }
      const size = 256 * factor;
      tile.style.width = `${size + .45}px`;
      tile.style.height = `${size + .45}px`;
      tile.style.transform = `translate(${(x * 256 - left) * factor}px,${(y * 256 - top) * factor}px)`;
    }
  }
  for (const [key, tile] of map.tiles) {
    if (!visible.has(key)) {
      tile.remove();
      map.tiles.delete(key);
    }
  }
  for (const pin of $("pins").children) {
    const point = projected(Number(pin.dataset.lat), Number(pin.dataset.lon), tileZoom);
    const x = (point.x - left) * factor;
    const y = (point.y - top) * factor;
    pin.hidden = x < 12 || y < 15 || x > width - 12 || y > height - 12;
    pin.style.left = `${x}px`;
    pin.style.top = `${y}px`;
  }
  $("zoom-in").disabled = map.zoom >= 17;
  $("zoom-out").disabled = map.zoom <= 7;
}

function renderPins() {
  const stations = state.data?.stations || [];
  const best = lowestPrice(stations);
  $("pins").innerHTML = stations.filter((s) => s.price !== null).map((s) => {
    const cost = precise.format(s.price);
    return `<button class="map-pin ${s.price === best ? "best" : ""}" type="button" data-station="${escapeHtml(s.id)}"
      data-lat="${Number(s.lat)}" data-lon="${Number(s.lon)}" aria-label="${escapeHtml(s.brand)}: ${cost} Euro pro Liter">
      ${icon("local_gas_station")}${cost}</button>`;
  }).join("") + (state.gps
    ? `<span class="gps-marker" data-lat="${state.gps.lat}" data-lon="${state.gps.lon}" title="Mein Standort" role="img" aria-label="Mein Standort"></span>` : "");
  renderMap();
}

function resetMap() {
  const center = state.gps || state.place;
  map.lat = center.lat;
  map.lon = center.lon;
  const pixels = Math.max(75, Math.min(viewport.clientWidth, viewport.clientHeight) / 2 - 13);
  const metersPerPixel = state.radius * 1000 / pixels;
  map.zoom = Math.max(7, Math.min(17, Math.log2(156543.03 * Math.cos(map.lat * Math.PI / 180) / metersPerPixel)));
  renderMap();
}

function changeZoom(delta) {
  map.zoom = Math.max(7, Math.min(17, map.zoom + delta));
  renderMap();
}

function panMap(dx, dy) {
  const center = projected(map.lat, map.lon, map.zoom);
  const next = unprojected(center.x - dx, center.y - dy, map.zoom);
  map.lat = Math.max(-80, Math.min(80, next.lat));
  map.lon = Math.max(-179, Math.min(179, next.lon));
  renderMap();
}

function localDate(point) {
  return new Date(`${point.date}T12:00:00`);
}

function renderForecast() {
  const forecast = state.data?.forecast;
  const points = forecast?.points || [];
  const valid = points.filter((p) => p.price !== null);
  const best = valid.reduce((lowest, point) => lowest && lowest.price <= point.price ? lowest : point, null);
  const distinct = best && valid.some((p) => p.price !== best.price);
  const forecastLabel = forecast?.mode === "demo" ? "Beispielprognose"
    : forecast?.mode === "baseline" ? "Letzter Median fortgeschrieben" : "";
  const forecastArea = pages && state.gps && valid.length ? `${state.place.name} · ${state.place.maxRadius} km` : "";
  const subtitle = [forecastLabel, forecastArea].filter(Boolean).join(" · ");
  $("forecast-subtitle").textContent = subtitle;
  $("forecast-subtitle").hidden = !subtitle;
  $("range-key").hidden = !valid.some((p) => p.low !== null);
  $("chart-empty").hidden = Boolean(valid.length);
  $("chart-empty").textContent = state.loading ? "Prognose wird geladen …" : "Für diese Auswahl sind keine Preise verfügbar.";
  const cardLabel = distinct ? "Niedrigster erwarteter Preis" : "Prognosebasis";
  const cardDetail = distinct ? `${dayName.format(localDate(best))}, ${dateLabel.format(localDate(best))}`
    : forecast?.mode === "baseline" ? "Letzter gemessener Median" : "Gleicher Schätzwert für alle Tage";
  $("best-day").innerHTML = best ? `<div class="best-label">${icon("show_chart")}${cardLabel}</div>
    <div class="best-date">${cardDetail}</div>
    <strong class="best-price">${precise.format(best.price)} <small>€ / l</small></strong>`
    : `<div class="best-label">${icon("show_chart")}7-Tage-Prognose</div><div class="best-date">${state.loading ? "Lädt …" : "Keine Prognose verfügbar"}</div>`;
  $("chart-dates").innerHTML = points.map((point, index) => {
    const date = localDate(point);
    const range = point.low === null ? "" : `, Spanne ${precise.format(point.low)} bis ${precise.format(point.high)} Euro`;
    const cost = point.price === null ? "kein Preis" : `${precise.format(point.price)} Euro pro Liter${range}`;
    return `<button type="button" data-day="${index}" aria-pressed="${index === state.selectedDay}"
      aria-label="${fullDate.format(date)}: ${cost}" ${point.price === null ? "disabled" : ""}>
      ${shortDay.format(date).replace(".", "")}<time datetime="${point.date}">${dateLabel.format(date)}</time></button>`;
  }).join("");
  drawChart();
}

function canvasCurve(ctx, points) {
  for (let i = 1; i < points.length; i++) {
    const previous = points[i - 1];
    const current = points[i];
    const middle = (previous.x + current.x) / 2;
    ctx.bezierCurveTo(middle, previous.y, middle, current.y, current.x, current.y);
  }
}

function drawChart() {
  const canvas = $("chart");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const dpr = devicePixelRatio || 1;
  canvas.width = width * dpr;
  canvas.height = height * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const points = state.data?.forecast.points || [];
  const tooltip = $("chart-tooltip");
  tooltip.hidden = true;
  chartCoordinates = [];
  if (!points.some((p) => p.price !== null)) return;

  const left = 40, right = width - 4, top = 14, bottom = height - 5;
  const extent = points.flatMap((p) => p.price === null ? [] : [p.low ?? p.price, p.high ?? p.price]);
  const step = Math.max(.02, Math.ceil((Math.max(...extent) - Math.min(...extent)) / .06) * .02);
  const low = Math.floor((Math.min(...extent) - .002) / step) * step;
  const high = low + step * Math.max(3, Math.ceil((Math.max(...extent) - low + .002) / step));
  const y = (n) => bottom - (n - low) / (high - low) * (bottom - top);
  const x = (i) => left + (i + .5) * (right - left) / 7;

  ctx.font = "10px Manrope, sans-serif";
  ctx.textBaseline = "middle";
  for (let n = low; n <= high + .00001; n += step) {
    const lineY = y(n);
    ctx.strokeStyle = "#e7ebdf";
    ctx.setLineDash([3, 4]);
    ctx.beginPath();
    ctx.moveTo(left, lineY);
    ctx.lineTo(right, lineY);
    ctx.stroke();
    ctx.fillStyle = "#5f6e54";
    ctx.fillText(n.toFixed(2).replace(".", ",") + " €", 1, lineY);
  }
  ctx.setLineDash([]);
  chartCoordinates = points.map((point, i) => ({x: x(i), y: y(point.price)}));
  if (points.every((p) => p.low !== null)) {
    const upper = points.map((p, i) => ({x: x(i), y: y(p.high)}));
    const lower = points.map((p, i) => ({x: x(i), y: y(p.low)})).reverse();
    ctx.beginPath();
    ctx.moveTo(upper[0].x, upper[0].y);
    canvasCurve(ctx, upper);
    ctx.lineTo(lower[0].x, lower[0].y);
    canvasCurve(ctx, lower);
    ctx.closePath();
    ctx.fillStyle = "#eaf1dd";
    ctx.fill();
  }
  ctx.beginPath();
  ctx.moveTo(chartCoordinates[0].x, chartCoordinates[0].y);
  canvasCurve(ctx, chartCoordinates);
  ctx.strokeStyle = "#668839";
  ctx.lineWidth = 2.4;
  ctx.stroke();
  chartCoordinates.forEach((point, i) => {
    ctx.beginPath();
    ctx.arc(point.x, point.y, i === state.selectedDay ? 5 : 3.1, 0, 2 * Math.PI);
    ctx.fillStyle = i === state.selectedDay ? "#d8f56e" : "#fff";
    ctx.fill();
    ctx.stroke();
  });
  const selected = chartCoordinates[state.selectedDay];
  if (selected) {
    tooltip.textContent = `${precise.format(points[state.selectedDay].price)} €/l`;
    tooltip.style.left = `${selected.x}px`;
    tooltip.style.top = `${Math.max(28, selected.y)}px`;
    tooltip.hidden = false;
  }
}

function selectDay(index) {
  if (index === state.selectedDay) return;
  state.selectedDay = index;
  for (const button of $("chart-dates").children) {
    button.setAttribute("aria-pressed", Number(button.dataset.day) === index);
  }
  drawChart();
}

function showMethod() {
  const forecast = state.data?.forecast;
  const mode = forecast?.mode;
  const description = mode === "demo" ? "Preise, Änderungen und Prognose sind Beispieldaten."
    : mode === "history" ? `Letzter Median und Wochentagsmuster aus ${forecast.historyDays} Messtagen. Die Schätzspanne beruht auf beobachteten Abweichungen.`
    : pages ? "Der letzte Median gilt für alle sieben Tage. Wochentagsmuster fließen ein, sobald sie bei früheren Messungen genauer waren."
    : "Der zuletzt gemessene Median wird für alle sieben Tage fortgeschrieben.";
  showDialog("So entsteht die Prognose", `<div class="dialog-copy"><p>${description}</p>
    ${forecast?.importedDays ? '<p class="dialog-note">Ein Teil der täglichen Preisstände wurde aus historischen Preisänderungen rekonstruiert. <a href="https://data.tankerkoenig.de/tankerkoenig-organization/tankerkoenig-data" target="_blank" rel="noopener">Tankerkönig-Historienarchiv</a> · <a href="https://creativecommons.org/licenses/by-nc-sa/4.0/deed.de" target="_blank" rel="noopener">CC BY-NC-SA 4.0</a></p>' : ''}
    <p class="dialog-note">Preisänderungen tragen den Zeitpunkt der ersten Messung mit dem neuen Preis.</p></div>`);
}

async function loadEv(refresh) {
  evRequest?.abort();
  const controller = new AbortController();
  evRequest = controller;
  if (!refresh) state.ev = null;
  state.evError = false;
  state.evLimit = 6;
  if (!state.chargingTiles && !state.places.some((place) => place.id === state.place.id)) {
    state.evError = true;
    renderEv();
    return;
  }
  renderEv();
  try {
    const data = await getJSON("/api/ev", {}, controller.signal, refresh);
    if (controller.signal.aborted) return;
    state.ev = data;
    renderEv();
  } catch {
    if (!controller.signal.aborted) {
      state.evError = true;
      renderEv();
    }
  }
}

function slotLabel(slot) {
  const hour = String(slot.hour).padStart(2, "0");
  return `${hour}:00–${String(slot.hour + 3).padStart(2, "0")}:00 Uhr`;
}

function evOccupancy(station) {
  if (station.source === "enbw") {
    const unknown = station.total - station.free - station.occupied - station.reserved - station.unavailable;
    return [`${station.free} frei`, `${station.occupied} belegt`,
      station.reserved && `${station.reserved} reserviert`,
      station.unavailable && `${station.unavailable} nicht verfügbar`,
      unknown && `${unknown} unbekannt`].filter(Boolean).join(" · ");
  }
  return station.free + station.occupied
    ? `${station.free} frei · ${station.occupied} laden · ${station.total - station.free - station.occupied} sonstige`
    : "Kein auswertbarer Belegungsstatus in der Stichprobe";
}

function powerMatches(powers) {
  const {minimumPower} = state.preferences;
  if (!minimumPower && state.power === "all") return true;
  return (powers || []).some((power) => power >= minimumPower &&
    (state.power === "all" || (state.power === "fast" ? power > 150 : power <= Number(state.power))));
}

function renderChargingDashboard(stations) {
  const {provider, minimumPower, maximumOccupancy} = state.preferences;
  const context = [
    state.gps ? "Mein Standort" : state.place.name,
    `${state.radius} km`, powerLabels[state.power], provider,
    minimumPower ? `ab ${cents.format(minimumPower)} kW` : "",
    maximumOccupancy < 100 ? `bis ${cents.format(maximumOccupancy)} % belegt` : "",
  ];
  $("ev-context").textContent = context.filter(Boolean).join(" · ");
  $("charging-providers").replaceChildren(...Array.from(new Set((state.ev?.stations || [])
    .map((station) => (station.provider || station.name || "").trim()).filter(Boolean)))
    .sort((a, b) => a.localeCompare(b, "de")).map((name) => {
      const option = document.createElement("option");
      option.value = name;
      return option;
    }));

  const matching = stations.filter((station) => (station.provider || station.name)
    .toLocaleLowerCase("de").includes(provider.toLocaleLowerCase("de")) && powerMatches(station.powersKw));
  const now = Date.now() / 1000;
  const free = matching.filter((station) => {
    const known = station.free + station.occupied;
    return station.free > 0 && known >= station.total * .75 &&
      station.occupied / known <= maximumOccupancy / 100 &&
      now - station.sampled <= evSnapshotMaxAge && powerMatches(station.freePowersKw);
  }).sort((a, b) => a.distance - b.distance);
  const feedNote = !pages ? "Ladedaten nur auf GitHub Pages"
    : state.evError ? "Ladedaten konnten nicht geladen werden"
    : !state.ev ? "Lädt …" : !state.ev.hasFeed ? "Belegung unbekannt"
    : "Keine freie Station bestätigt";
  [$("nearby-charge"), $("second-charge")].forEach((card, index) => {
    const station = free[index];
    if (!station) {
      card.innerHTML = `<p class="metric-empty">${index ? "–" : feedNote}</p>`;
      return;
    }
    const matchingFree = (station.freePowersKw || []).filter((power) => powerMatches([power])).length;
    const freeCount = minimumPower || state.power !== "all" ? matchingFree : station.free;
    card.innerHTML = `<strong class="metric-value">${cents.format(station.distance)} <small>km</small></strong>
      <p class="metric-meta">${escapeHtml(station.name)} · ${freeCount} bei letzter Messung frei</p>
      <p class="metric-meta">${measurementDate.format(station.sampled * 1000)} Uhr</p>
      <button class="metric-detail" type="button" data-charging="${escapeHtml(station.id)}">Ladestation ${icon("arrow_forward")}</button>`;
  });
  const best = matching.flatMap((station) => station.slots?.length >= 2
    ? station.slots.filter((slot) => slot.utilization <= maximumOccupancy / 100).map((slot) => ({station, slot})) : [])
    .sort((a, b) => a.slot.utilization - b.slot.utilization || b.slot.days - a.slot.days || a.station.distance - b.station.distance)[0];
  $("charging-time-result").innerHTML = best
    ? `<strong class="metric-value">${slotLabel(best.slot)}</strong><p class="metric-meta">
      ${escapeHtml(best.station.name)} · Ø ${Math.round(best.slot.utilization * 100)} % belegt · ${best.slot.days} Messtage</p>
      <button class="metric-detail" type="button" data-charging="${escapeHtml(best.station.id)}">Ladeprofil ${icon("arrow_forward")}</button>`
    : `<p class="metric-empty">${state.ev?.hasFeed ? "Zu wenige Messungen" : "–"}</p>`;
}

function renderEv() {
  const data = state.ev;
  const nearby = data ? stationsInRadius(data.stations) : [];
  renderChargingDashboard(nearby);
  if (state.view === "laden") renderMode();
  $("charging-subtitle").textContent = `${state.gps ? "Mein Standort" : state.place.name} · ${state.radius} km`;
  $("charging-list").replaceChildren();
  $("ev-more").hidden = true;
  $("charging-status").hidden = Boolean(data);
  if (!data) {
    $("charging-status").textContent = state.evError ? "Die Ladedaten konnten nicht geladen werden." : "Die Ladepunkte werden geladen.";
    return;
  }
  const measured = $("ev-only-measured").checked;
  const stations = nearby.filter((station) => !measured || station.source !== "register");
  if (state.gps) stations.sort((a, b) => (a.source === "register") - (b.source === "register") || a.distance - b.distance);
  if (!stations.length) {
    $("charging-list").innerHTML = `<p class="ev-status">${measured ? "Keine Ladestationen mit Belegungsdaten im Suchradius."
      : "Keine Ladestationen im gewählten Suchradius gefunden."}</p>`;
    return;
  }
  $("charging-list").innerHTML = stations.slice(0, state.evLimit).map((station) => `<button class="ev-card" type="button" data-charging="${escapeHtml(station.id)}">
      <span class="ev-card-top"><strong>${escapeHtml(station.name)}</strong><span class="ev-tag">${cents.format(station.distance)} km</span></span>
      <span class="ev-row-text">${escapeHtml(station.address)} · ${station.total} Ladepunkte${station.powersKw?.length ? ` · bis ${cents.format(Math.max(...station.powersKw))} kW` : ""}</span>
      <span class="ev-row-text">${station.source !== "register" ? `${evOccupancy(station)} · ${measurementDate.format(station.sampled * 1000)}`
        : "Belegung unbekannt"}</span>
      ${station.best ? `<span class="ev-best">Geringste Belegung · ${slotLabel(station.best)}</span>` : ""}
    </button>`).join("");
  $("ev-more").hidden = stations.length <= state.evLimit;
  $("ev-more").textContent = `Weitere Ladestationen (${stations.length - state.evLimit})`;
}

function chargingDetails(station) {
  const feed = station.source !== "register";
  const enbw = station.source === "enbw";
  const slots = station.slots || [];
  showDialog(station.name, `<div class="dialog-copy">
    <p>${escapeHtml(station.address)} · ${station.total} Ladepunkte</p>
    ${feed ? `<p>${evOccupancy(station)} · zuletzt gemessen am ${measurementDate.format(station.sampled * 1000)} Uhr.</p>`
      : '<p>Belegung unbekannt. Das Ladesäulenregister liefert Standortdaten.</p>'}
    ${station.best ? `<p><strong>Geringste beobachtete Auslastung: ${slotLabel(station.best)}</strong></p>
      <table class="history-table"><caption>Auslastung nach Zeitfenster</caption><thead><tr><th>Uhrzeit</th><th>Messtage</th><th>Auslastung*</th></tr></thead>
      <tbody>${slots.map((slot) => `<tr><td>${slotLabel(slot)}</td><td>${slot.days}</td><td>${Math.round(slot.utilization * 100)} %</td></tr>`).join("")}</tbody></table>
      <p class="dialog-note">* Durchschnittlicher Anteil ladender Ladepunkte unter den Ladepunkten mit eindeutigem Status. Grundlage sind Stichproben aus bis zu 42 Tagen.</p>`
      : feed ? `<p class="dialog-note">Für einen Vergleich werden mindestens zwei Zeitfenster mit je ${enbw ? "sieben" : "drei"} Messtagen benötigt.</p>` : ''}
    ${enbw ? '<p class="dialog-note source-links">Quelle: <a href="https://mobilithek.info/offers/907575401287241728" target="_blank" rel="noopener">EnBW mobility+ über die Mobilithek</a> · <a href="https://creativecommons.org/licenses/by/4.0/deed.de" target="_blank" rel="noopener">CC BY 4.0</a>. Die Statusdaten wurden mit dem Ladesäulenregister verknüpft und auf Stationsebene zusammengefasst.</p>' : ''}
    <a class="directions" href="https://www.openstreetmap.org/?mlat=${Number(station.lat)}&amp;mlon=${Number(station.lon)}#map=17/${Number(station.lat)}/${Number(station.lon)}" target="_blank" rel="noopener">Standort öffnen ${icon("arrow_forward")}</a>
  </div>`);
}

function showSource() {
  const ccBy = '<a href="https://creativecommons.org/licenses/by/4.0/deed.de" target="_blank" rel="noopener">CC BY 4.0</a>';
  const note = state.view === "laden" ? "Freie Ladepunkte werden anhand der letzten bestätigten Messung angezeigt, maximal neun Stunden alt."
    : state.mode === "demo" ? "Für dieses Gebiet werden Beispieldaten angezeigt."
    : state.mode === "unavailable" ? "Für dieses Gebiet wurden noch keine Preise veröffentlicht."
    : "Preisabruf auf Anforderung, frühestens nach zwölf Stunden pro Gebiet.";
  const archiveSource = state.data?.forecast.importedDays
    ? '<li>Preishistorie: <a href="https://data.tankerkoenig.de/tankerkoenig-organization/tankerkoenig-data" target="_blank" rel="noopener">Tankerkönig-Archiv</a> · <a href="https://creativecommons.org/licenses/by-nc-sa/4.0/deed.de" target="_blank" rel="noopener">CC BY-NC-SA 4.0</a></li>' : "";
  const enbwSource = state.ev?.stations.some((station) => station.source === "enbw")
    ? `<li>Belegung: <a href="https://mobilithek.info/offers/907575401287241728" target="_blank" rel="noopener">EnBW mobility+ / Mobilithek</a> · ${ccBy}</li>` : "";
  showDialog("Quellen und Lizenzen", `<div class="dialog-copy">
    <ul class="data-sources source-links">
      <li>Tankpreise: <a href="https://creativecommons.tankerkoenig.de/" target="_blank" rel="noopener">Tankerkönig</a> · ${ccBy}</li>
      ${archiveSource}
      <li>Ladestandorte: <a href="https://www.bundesnetzagentur.de/DE/Fachthemen/ElektrizitaetundGas/E-Mobilitaet/Ladesaeulenkarte/start.html" target="_blank" rel="noopener">Bundesnetzagentur.de</a> · ${ccBy}</li>
      ${enbwSource}
      <li>Orte und PLZ: <a href="https://www.geonames.org/" target="_blank" rel="noopener">GeoNames</a> · ${ccBy}${pages ? "" : ' · <a href="https://open-meteo.com/en/docs/geocoding-api" target="_blank" rel="noopener">Open-Meteo</a>'}</li>
      <li>Karte: <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap-Mitwirkende · ODbL</a></li>
    </ul>
    <p class="dialog-source-note">${note}</p>
    ${pages && state.view !== "laden" && !state.fuelApiUrl
      ? `<a class="directions" href="https://github.com/LuckyGeorge1975/tdc.tools.spritradar/actions/workflows/pages.yml" target="_blank" rel="noopener">Preisabruf auf GitHub ${icon("arrow_forward")}</a>` : ""}
    </div>`);
}

function viewFromHash() {
  const hash = location.hash.slice(1);
  if (hash === "laden") return "laden";
  if (hash === "uebersicht" || hash === "ladestationen-uebersicht") return "uebersicht";
  return "tanken";
}

function showView(view) {
  state.view = view;
  document.querySelector("main").dataset.view = view;
  for (const tab of $("view-tabs").querySelectorAll("[role=tab]")) {
    const active = tab.dataset.view === view;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    $(tab.getAttribute("aria-controls")).hidden = !active;
  }
  const charging = view === "laden";
  const overview = view === "uebersicht";
  closePlaces();
  const controls = overview ? $("overview-controls") : charging ? $("ev-controls") : $("fuel-controls");
  if ($("filters").parentElement !== controls) controls.append($("filters"));
  $("power-field").hidden = !charging;
  $("fuel-field").hidden = charging;
  $("filters").setAttribute("aria-label", charging ? "Gebiet und Ladeleistung" : "Gebiet und Kraftstoff");
  if (!charging) {
    if (overview) {
      $("forecast-grid").prepend($("best-day"));
      $("overview-forecast-slot").append($("prognose"));
      $("overview-freshness").append($("freshness"));
      resetMap();
    } else {
      $("fuel-best-slot").append($("best-day"));
      $("fuel-forecast-slot").append($("prognose"));
      $("fuel-freshness").append($("freshness"));
    }
  }
  renderMode();
  renderData();
  renderEv();
}

function goToView(view) {
  if (location.hash !== `#${view}`) history.pushState(null, "", `#${view}`);
  showView(view);
  window.scrollTo({top: 0, behavior: "instant"});
}

function fillSettings() {
  const preferences = state.preferences;
  $("setting-provider").value = preferences.provider;
  $("setting-fuel").value = preferences.fuel;
  $("setting-minimum").value = preferences.minimumPower;
  $("setting-occupancy").value = preferences.maximumOccupancy;
}

function applyPreferences(preferences, reset = false) {
  state.preferences = preferences;
  try {
    if (reset) localStorage.removeItem(settingsStorageKey);
    else localStorage.setItem(settingsStorageKey, JSON.stringify(preferences));
  } catch {
    // The preference remains available within this tab.
  }
  const previousFuel = state.fuel;
  syncFuel(preferences.fuel);
  if (reset) syncPower("all");
  if (state.fuel !== previousFuel) loadArea({reset: true});
  renderEv();
}

$("view-tabs").addEventListener("click", (event) => {
  const tab = event.target.closest("[role=tab]");
  if (tab) goToView(tab.dataset.view);
});
$("view-tabs").addEventListener("keydown", (event) => {
  const tabs = Array.from($("view-tabs").querySelectorAll("[role=tab]"));
  const index = tabs.indexOf(event.target);
  if (index < 0 || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  event.preventDefault();
  const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
    : (index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
  goToView(tabs[next].dataset.view);
  tabs[next].focus();
});
window.addEventListener("hashchange", () => showView(viewFromHash()));
$("ev-overview").addEventListener("click", () => {
  goToView("uebersicht");
  if (pages) $("ladestationen-uebersicht").scrollIntoView();
});
$("ev-overview").hidden = !pages;
$("open-settings").addEventListener("click", () => {
  fillSettings();
  $("settings-dialog").showModal();
});
$("close-settings").addEventListener("click", () => $("settings-dialog").close());
$("settings-form").addEventListener("submit", (event) => {
  if (event.submitter?.value !== "save") return;
  applyPreferences({
    provider: $("setting-provider").value.trim(),
    fuel: $("setting-fuel").value,
    minimumPower: $("setting-minimum").valueAsNumber,
    maximumOccupancy: $("setting-occupancy").valueAsNumber,
  });
});
$("reset-settings").addEventListener("click", () => {
  applyPreferences({...defaultPreferences}, true);
  fillSettings();
});

$("place-form").addEventListener("submit", (event) => {
  event.preventDefault();
  cancelGpsRequest();
  searchPlaces({acceptSingle: true});
});
$("gps").addEventListener("click", locate);
$("place-input").addEventListener("focus", () => {
  if (!$("place-results").hidden) return;
  state.results = state.places;
  showPlaces(state.places);
});
$("place-input").addEventListener("input", () => {
  cancelGpsRequest();
  clearTimeout(placeTimer);
  placeRequest?.abort();
  $("place-results").hidden = true;
  placeTimer = setTimeout(searchPlaces, 290);
});
$("place-input").addEventListener("keydown", (event) => {
  if (event.key === "Escape") closePlaces();
  if (event.key === "ArrowDown" && !$("place-results").hidden) {
    event.preventDefault();
    $("place-results").querySelector("button")?.focus();
  }
});
$("place-results").addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    $("place-input").focus();
    closePlaces();
  }
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    const next = event.key === "ArrowDown" ? event.target.nextElementSibling : event.target.previousElementSibling;
    if (next) next.focus();
    else if (event.key === "ArrowUp") $("place-input").focus();
  }
});
$("place-results").addEventListener("click", (event) => {
  const button = event.target.closest("[data-place]");
  if (button) selectPlace(state.results[Number(button.dataset.place)]);
});
document.addEventListener("click", (event) => {
  if (!event.target.closest(".location-field")) closePlaces();
  const charging = event.target.closest("[data-charging]");
  if (charging) {
    const station = state.ev?.stations.find((item) => item.id === charging.dataset.charging);
    if (station) chargingDetails(station);
    return;
  }
  const button = event.target.closest("[data-station]");
  if (!button) return;
  const station = state.data?.stations.find((item) => item.id === button.dataset.station);
  if (station) stationDetails(station);
});
$("radius").addEventListener("change", (event) => {
  state.radius = Number(event.target.value);
  renderGpsStatus();
  resetMap();
  loadArea({reset: true});
  state.evLimit = 6;
  if (pages) renderEv();
});
$("station-sort").addEventListener("change", (event) => {
  state.sort = event.target.value;
  renderData();
});
for (const button of document.querySelectorAll("[data-fuel]")) {
  button.addEventListener("click", () => {
    if (state.fuel === button.dataset.fuel) return;
    syncFuel(button.dataset.fuel);
    loadArea({reset: true});
  });
}
for (const button of document.querySelectorAll("[data-power]")) {
  button.addEventListener("click", () => {
    syncPower(button.dataset.power);
    renderEv();
  });
}
$("refresh").addEventListener("click", refreshData);
$("all-stations").addEventListener("click", () => {
  const stations = sortedStations();
  const best = lowestPrice(stations);
  showDialog(`Alle Tankstellen in ${state.place.name}`, stations.map((station) => stationRow(station, best)).join(""));
});
$("method").addEventListener("click", showMethod);
$("ev-only-measured").addEventListener("change", () => {
  state.evLimit = 6;
  renderEv();
});
$("ev-more").addEventListener("click", () => {
  state.evLimit += 12;
  renderEv();
});
$("mode").addEventListener("click", showSource);
$("open-sources").addEventListener("click", showSource);
$("zoom-in").addEventListener("click", () => changeZoom(1));
$("zoom-out").addEventListener("click", () => changeZoom(-1));
$("map-reset").addEventListener("click", resetMap);

let dragPoint = null;
viewport.addEventListener("pointerdown", (event) => {
  if (event.target.closest("button") || event.button !== 0) return;
  dragPoint = {x: event.clientX, y: event.clientY, id: event.pointerId};
  viewport.setPointerCapture(event.pointerId);
  viewport.classList.add("dragging");
});
viewport.addEventListener("pointermove", (event) => {
  if (event.pointerId !== dragPoint?.id) return;
  panMap(event.clientX - dragPoint.x, event.clientY - dragPoint.y);
  dragPoint.x = event.clientX;
  dragPoint.y = event.clientY;
});
for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
  viewport.addEventListener(type, () => {
    dragPoint = null;
    viewport.classList.remove("dragging");
  });
}

$("chart-dates").addEventListener("click", (event) => {
  const button = event.target.closest("[data-day]");
  if (button) selectDay(Number(button.dataset.day));
});
$("chart-dates").addEventListener("focusin", (event) => {
  if (event.target.matches("[data-day]")) selectDay(Number(event.target.dataset.day));
});
$("chart-wrap").addEventListener("pointermove", (event) => {
  if (!chartCoordinates.length || event.pointerType !== "mouse") return;
  const position = event.clientX - $("chart-wrap").getBoundingClientRect().left;
  const closest = chartCoordinates.reduce((best, point, index) =>
    Math.abs(point.x - position) < Math.abs(chartCoordinates[best].x - position) ? index : best, 0);
  selectDay(closest);
});
$("chart-wrap").addEventListener("pointerleave", () => selectDay(null));
new ResizeObserver(renderMap).observe(viewport);
new ResizeObserver(drawChart).observe($("chart-wrap"));
syncFuel(state.preferences.fuel);
showView(viewFromHash());

function applyPublishedConfig(config) {
  state.places = config.places;
  state.placeIndex = new Set(config.placeIndex || []);
  state.chargingTiles = config.chargingTiles ? new Set(config.chargingTiles) : null;
  state.registerUpdated = config.registerUpdated;
  state.publishedAt = config.publishedAt;
  state.fuelApiUrl = config.fuelApiUrl || null;
}

async function refreshData() {
  if (!pages) return loadArea({requestPrices: true, refresh: Date.now()});
  const button = $("refresh");
  const refresh = Date.now();
  const selection = state.place;
  button.disabled = true;
  status("Prüfe auf neue Daten …");
  try {
    const config = await getJSON("/api/config", undefined, undefined, refresh);
    if (state.place !== selection) return;
    applyPublishedConfig(config);
    const published = config.places.find((place) => place.id === selection.id ||
      (selection.postal && place.postal === selection.postal));
    if (published) {
      state.place = published;
      updateRadii();
      renderGpsStatus();
    }
    await Promise.all([loadArea({requestPrices: true, refresh}), loadEv(refresh)]);
  } catch {
    if (state.place === selection) status("Aktualisierung fehlgeschlagen. Bitte erneut versuchen.");
  } finally {
    button.disabled = false;
  }
}

async function start() {
  try {
    const config = await getJSON("/api/config");
    state.places = config.places;
    if (pages) {
      applyPublishedConfig(config);
      $("place-input").title = "Ort oder Postleitzahl in Deutschland suchen";
      document.querySelectorAll("[data-pages]").forEach((item) => { item.hidden = false; });
    } else {
      setMode(config.mode);
    }
    const initial = savedPlace() ?? {place: pages ? config.places[0] : state.place};
    setPlace(initial.place, initial.gps, Boolean(initial.gps));
    if (pages) loadEv();
    $("gps").disabled = false;
  } catch {
    status("Verbindung zum Preisserver fehlgeschlagen.");
  }
  loadArea({reset: true, requestPrices: true, widen: true});
}
start();
