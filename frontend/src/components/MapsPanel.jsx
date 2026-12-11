import { useEffect, useRef, useState } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { CopyIcon, LocateIcon, MapIcon, NavigateIcon, SearchIcon } from "./Icons.jsx";

// All map data is OpenStreetMap's: tiles for the map, Nominatim to look up a place or
// address, and Overpass to list every place of a kind (e.g. petrol stations) in a radius.
const TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const SEARCH_URL = "https://nominatim.openstreetmap.org/search";
const OVERPASS_URL = "https://overpass-api.de/api/interpreter";
const NAIROBI = { lat: -1.2864, lon: 36.8172 };
const RADII = [1, 2, 5, 10, 15];

// Kinds of place, as OpenStreetMap tags them. A search matching one of these, near a
// point, lists every such place in the radius instead of a text search.
const KINDS = [
  { words: /\b(petrol|fuel|gas station|filling station|service station)\b/i, label: "Petrol station", tags: [["amenity", "fuel"]] },
  { words: /\b(hospital|clinic|health cent(er|re))\b/i, label: "Hospital or clinic", tags: [["amenity", "hospital"], ["amenity", "clinic"]] },
  { words: /\batms?\b/i, label: "ATM", tags: [["amenity", "atm"]] },
  { words: /\bbanks?\b/i, label: "Bank", tags: [["amenity", "bank"]] },
  { words: /\b(pharmacy|pharmacies|chemist)\b/i, label: "Pharmacy", tags: [["amenity", "pharmacy"]] },
  { words: /\b(restaurant|food|eat|cafe|café)\b/i, label: "Restaurant", tags: [["amenity", "restaurant"], ["amenity", "fast_food"], ["amenity", "cafe"]] },
  { words: /\bhardware\b/i, label: "Hardware shop", tags: [["shop", "hardware"], ["shop", "doityourself"]] },
  { words: /\bsupermarkets?\b/i, label: "Supermarket", tags: [["shop", "supermarket"]] },
  { words: /\bpolice\b/i, label: "Police station", tags: [["amenity", "police"]] },
  { words: /\bhotels?\b/i, label: "Hotel", tags: [["tourism", "hotel"]] },
  { words: /\b(garage|mechanic|car repair)\b/i, label: "Garage", tags: [["shop", "car_repair"]] },
];
const IDEAS = ["Petrol station", "Hospital", "ATM", "Pharmacy", "Hardware shop", "Restaurant"];

/** Straight-line distance in km. */
function distanceKm(a, b) {
  const r = (x) => (x * Math.PI) / 180;
  const h = Math.sin(r(b.lat - a.lat) / 2) ** 2
    + Math.cos(r(a.lat)) * Math.cos(r(b.lat)) * Math.sin(r(b.lon - a.lon) / 2) ** 2;
  return 12742 * Math.asin(Math.sqrt(h));
}

const km = (d) => (d < 1 ? `${Math.round(d * 1000)} m` : `${d < 10 ? d.toFixed(1) : Math.round(d)} km`);
const directionsUrl = (p, from) => `https://www.google.com/maps/dir/?api=1&destination=${p.lat},${p.lon}`
  + (from ? `&origin=${from.lat},${from.lon}` : "");
const pinIcon = (cls) => L.divIcon({ className: "", html: `<span class="map-pin ${cls}"></span>`,
  iconSize: [22, 22], iconAnchor: [11, 22], popupAnchor: [0, -20] });
const meIcon = L.divIcon({ className: "", html: '<span class="map-me"></span>', iconSize: [20, 20], iconAnchor: [10, 10] });
const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

function friendlyFetchError(e) {
  return e.message === "Failed to fetch" ? "Couldn't reach the map service. Check the internet connection." : e.message;
}

/** fetch that gives up after ms milliseconds. */
async function fetchWithin(url, options, ms) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), ms);
  try { return await fetch(url, { ...options, signal: ctl.signal }); } finally { clearTimeout(timer); }
}

/** Every place of one kind within radiusKm of a point, from OpenStreetMap's Overpass. */
async function overpassNearby(kind, at, radiusKm) {
  const around = `(around:${Math.round(radiusKm * 1000)},${at.lat},${at.lon})`;
  const parts = kind.tags.map(([k, v]) => `nwr["${k}"="${v}"]${around};`).join("");
  const q = `[out:json][timeout:15];(${parts});out center tags 100;`;
  const res = await fetchWithin(OVERPASS_URL, { method: "POST", body: new URLSearchParams({ data: q }) }, 8000);
  if (!res.ok) throw new Error(`Overpass ${res.status}`);
  return (await res.json()).elements.map((el) => {
    const t = el.tags || {};
    const street = [t["addr:housenumber"], t["addr:street"]].filter(Boolean).join(" ");
    const address = [street, t["addr:suburb"], t["addr:city"]].filter(Boolean).join(", ")
      || [t.operator && t.operator !== t.name ? t.operator : "", kind.label].filter(Boolean).join(" · ");
    return { id: `${el.type}${el.id}`, name: t.name || t.brand || kind.label, address,
             lat: el.lat ?? el.center?.lat, lon: el.lon ?? el.center?.lon };
  }).filter((p) => p.lat != null);
}

/** The same from Nominatim ("[amenity=fuel]" in a box), when Overpass is busy. Up to 40 per type. */
async function nominatimNearby(kind, at, radiusKm) {
  const lists = await Promise.all(kind.tags.map(([k, v]) => textSearch(`[${k}=${v}]`, at, radiusKm, 40)));
  const seen = new Set();
  return lists.flat().filter((p) => !seen.has(p.id) && seen.add(p.id))
    .map((p) => ({ ...p, address: p.address.split(", ").slice(0, 3).join(", ") }));
}

/** Every place of one kind within radiusKm of a point: Overpass first, Nominatim if it's busy. */
async function nearbyOfKind(kind, at, radiusKm) {
  let found;
  try {
    found = await overpassNearby(kind, at, radiusKm);
  } catch {
    found = await nominatimNearby(kind, at, radiusKm);    // public Overpass servers are often busy
  }
  return found.filter((p) => distanceKm(at, p) <= radiusKm);   // a circle, not the search box
}

/** A text search for places and addresses (OpenStreetMap Nominatim), within a box if given. */
async function textSearch(q, near, radiusKm, limit = 12) {
  const params = new URLSearchParams({ q, format: "jsonv2", limit: String(limit) });
  if (near) {
    const d = radiusKm / 111;
    params.set("viewbox", [near.lon - d, near.lat + d, near.lon + d, near.lat - d].join(","));
    params.set("bounded", "1");
  }
  const res = await fetch(`${SEARCH_URL}?${params}`, { headers: { Accept: "application/json" } });
  if (!res.ok) throw new Error("The map search isn't answering right now. Try again in a moment.");
  return (await res.json()).map((p) => {
    const [name, ...rest] = p.display_name.split(", ");
    return { id: p.place_id, name: p.name || name, address: rest.join(", "), lat: Number(p.lat), lon: Number(p.lon) };
  });
}

/** Find places on a map: search, your exact spot (located, typed or pinned), radius, directions. */
export default function MapsPanel() {
  const [query, setQuery] = useState("");
  const [me, setMe] = useState(null);              // {lat, lon, label, accuracy?}
  const [nearMe, setNearMe] = useState(false);
  const [radius, setRadius] = useState(5);
  const [results, setResults] = useState(null);
  const [picked, setPicked] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(null);
  const [areaNote, setAreaNote] = useState("");
  const [areaText, setAreaText] = useState("");
  const [areaBusy, setAreaBusy] = useState(false);

  const mapDiv = useRef(null);
  const map = useRef(null);
  const layers = useRef({});
  const markers = useRef(new Map());
  const lastQuery = useRef("");                   // searched again when your spot or radius changes

  // ---- the map (Leaflet), created once
  useEffect(() => {
    const m = L.map(mapDiv.current, { zoomControl: true }).setView([NAIROBI.lat, NAIROBI.lon], 12);
    L.tileLayer(TILES, { maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors' }).addTo(m);
    layers.current = { results: L.layerGroup().addTo(m), me: L.layerGroup().addTo(m) };
    // Click anywhere: "I'm here". The most precise way when the browser can't locate you.
    m.on("click", (e) => {
      setMe({ lat: e.latlng.lat, lon: e.latlng.lng, label: "pinned spot" });
      setNearMe(true);
      setAreaNote("");
    });
    map.current = m;
    const fix = setTimeout(() => m.invalidateSize(), 100);
    return () => { clearTimeout(fix); m.remove(); map.current = null; };
  }, []);

  // ---- your spot: a draggable pin, the search radius, and GPS accuracy
  useEffect(() => {
    const group = layers.current.me;
    if (!group) return;
    group.clearLayers();
    if (!me) return;
    if (nearMe) {
      L.circle([me.lat, me.lon], { radius: radius * 1000, color: "#4b3aa6", weight: 1, fillOpacity: 0.05,
        interactive: false }).addTo(group);
    }
    if (me.accuracy) {
      L.circle([me.lat, me.lon], { radius: me.accuracy, color: "#2563eb", weight: 1, fillOpacity: 0.15,
        interactive: false }).addTo(group);
    }
    const pin = L.marker([me.lat, me.lon], { icon: meIcon, draggable: true, keyboard: true,
      title: "You are here. Drag to move.", zIndexOffset: 1000 }).addTo(group);
    pin.on("dragend", () => {
      const p = pin.getLatLng();
      setMe({ lat: p.lat, lon: p.lng, label: "pinned spot" });
    });
  }, [me, nearMe, radius]);

  // ---- results on the map
  useEffect(() => {
    const group = layers.current.results;
    if (!group) return;
    group.clearLayers();
    markers.current = new Map();
    (results || []).forEach((p) => {
      const mk = L.marker([p.lat, p.lon], { icon: pinIcon(""), title: p.name })
        .bindPopup(`<strong>${escapeHtml(p.name)}</strong><br>${escapeHtml(p.address || "")}`)
        .on("click", () => setPicked(p))
        .addTo(group);
      markers.current.set(p.id, mk);
    });
    const m = map.current;
    if (!m) return;
    if (results?.length) {
      const pts = results.map((p) => [p.lat, p.lon]);
      if (nearMe && me) pts.push([me.lat, me.lon]);
      m.fitBounds(L.latLngBounds(pts).pad(0.15), { maxZoom: 16 });
    }
  }, [results]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- the picked place: highlight it and open its popup
  useEffect(() => {
    markers.current.forEach((mk, id) => mk.setIcon(pinIcon(picked?.id === id ? "picked" : "")));
    if (picked && map.current) {
      map.current.panTo([picked.lat, picked.lon]);
      markers.current.get(picked.id)?.openPopup();
    }
  }, [picked]);

  // Move the view to your spot when it's set (unless results are showing).
  useEffect(() => {
    if (me && map.current && !results?.length) {
      map.current.setView([me.lat, me.lon], me.accuracy && me.accuracy < 200 ? 16 : 15);
    }
  }, [me]); // eslint-disable-line react-hooks/exhaustive-deps

  // Distances follow your spot when you move it.
  const shown = results && results.map((p) => ({ ...p, km: me ? distanceKm(me, p) : null }));
  if (shown && me) shown.sort((a, b) => a.km - b.km);

  function locate() {
    return new Promise((resolve, reject) => {
      // Browsers only share location with secure (https://) sites, and localhost.
      if (!window.isSecureContext) {
        reject(new Error("Your browser only shares your location with secure (https://) sites, "
          + "and this one isn't yet. Type your area, then click the map or drag the pin to your exact spot:"));
        return;
      }
      if (!navigator.geolocation) {
        reject(new Error("This browser can't share its location. Type your area, or click your spot on the map:"));
        return;
      }
      navigator.geolocation.getCurrentPosition(
        (pos) => resolve({ lat: pos.coords.latitude, lon: pos.coords.longitude,
                           accuracy: Math.round(pos.coords.accuracy), label: "you" }),
        (err) => reject(new Error(err.code === 1
          ? "Location is blocked for this site. Allow it in the browser's site settings, or type your area:"
          : "Couldn't find your location just now. Type your area, or click your spot on the map:")),
        { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
    });
  }

  async function useMyLocation() {
    setError("");
    try {
      setMe(await locate());
      setNearMe(true);
      setPicked(null);
      setAreaNote("");
    } catch (e) { setAreaNote(e.message); }
  }

  /** Without location: start from an area the person types, then they can fine-tune the pin. */
  async function useArea(e) {
    e.preventDefault();
    const q = areaText.trim();
    if (!q) return;
    setAreaBusy(true);
    setError("");
    try {
      const [place] = await textSearch(q, null, 0, 1);
      if (!place) throw new Error(`Couldn't find “${q}”. Try a street, building or neighbourhood, e.g. Sarit Centre, Nairobi.`);
      setMe({ lat: place.lat, lon: place.lon, label: q.split(",")[0].trim() });
      setNearMe(true);
      setPicked(null);
      setAreaNote("");
    } catch (err) {
      setError(friendlyFetchError(err));
    } finally {
      setAreaBusy(false);
    }
  }

  // Moved the pin, or changed the radius: search again around the new spot.
  useEffect(() => {
    if (!nearMe || !me || !lastQuery.current) return undefined;
    const t = setTimeout(() => search(lastQuery.current), 500);
    return () => clearTimeout(t);
  }, [me, radius, nearMe]); // eslint-disable-line react-hooks/exhaustive-deps

  async function search(text = query) {
    const q = text.trim();
    if (!q) return;
    lastQuery.current = q;
    setQuery(q);
    setBusy(true);
    setError("");
    try {
      const near = nearMe && me ? me : null;
      const kind = KINDS.find((k) => k.words.test(q));
      let found;
      if (kind && near) {
        found = await nearbyOfKind(kind, near, radius);           // every one in the radius
      } else {
        found = await textSearch(q, near, radius);
        if (kind && !near) {
          setError(`Tip: set your spot with Near me, or click the map, to list every ${kind.label.toLowerCase()} around you.`);
        }
      }
      setResults(found);
      setPicked(null);
    } catch (e) {
      setError(friendlyFetchError(e));
    } finally {
      setBusy(false);
    }
  }

  async function copy(p) {
    try {
      await navigator.clipboard.writeText(`${p.name}${p.address ? `, ${p.address}` : ""}`);
      setCopied(p.id);
      setTimeout(() => setCopied(null), 1500);
    } catch { /* clipboard blocked: nothing to do */ }
  }

  const nearLabel = me?.label && me.label !== "you" ? `Near ${me.label}` : "Near me";
  return (
    <section className="card maps">
      <div className="panel-head"><h2>Maps</h2></div>
      <form className="maps-search" onSubmit={(e) => { e.preventDefault(); search(); }}>
        <label className="lib-search maps-input">
          <SearchIcon width={16} height={16} />
          <input value={query} onChange={(e) => setQuery(e.target.value)}
            placeholder={nearMe ? `Search ${nearLabel.toLowerCase()}, e.g. petrol station` : "Search for a place or address"}
            aria-label="Search for a place" />
        </label>
        <button type="button" className={`ghost near-btn ${nearMe ? "on" : ""}`} aria-pressed={nearMe}
          onClick={() => (nearMe ? setNearMe(false) : useMyLocation())}
          title={nearMe ? "Search everywhere" : "Search near my location"}>
          <LocateIcon width={16} height={16} /> {nearMe ? nearLabel : "Near me"}
        </button>
        {nearMe && (
          <select className="radius-select" value={radius} onChange={(e) => setRadius(Number(e.target.value))}
            aria-label="Search radius">
            {RADII.map((r) => <option key={r} value={r}>Within {r} km</option>)}
          </select>
        )}
        <button type="submit" className="primary" disabled={busy || !query.trim()}>
          {busy ? "Searching…" : "Search"}
        </button>
      </form>
      <div className="maps-ideas" aria-label="Try">
        {IDEAS.map((idea) => (
          <button key={idea} type="button" className="chip" onClick={() => search(idea)}>{idea}</button>
        ))}
      </div>
      {areaNote && (
        <form className="maps-area" onSubmit={useArea}>
          <p className="maps-area-note" role="status">{areaNote}</p>
          <div className="maps-area-row">
            <input value={areaText} onChange={(e) => setAreaText(e.target.value)} autoFocus
              placeholder="e.g. Sarit Centre, Westlands" aria-label="Your area" />
            <button type="submit" className="primary" disabled={areaBusy || !areaText.trim()}>
              {areaBusy ? "Finding…" : "Set my area"}
            </button>
            <button type="button" className="ghost" onClick={() => setAreaNote("")}>Cancel</button>
          </div>
        </form>
      )}
      {me && nearMe && (
        <p className="maps-me-note">
          {me.accuracy ? `Located to within about ${km(me.accuracy / 1000)}. ` : ""}
          Drag the blue pin, or click the map, to put it exactly where you are.
        </p>
      )}
      {error && <p className="error" role="alert">{error}</p>}

      <div className="maps-body">
        {shown && (
          <ul className="maps-results" aria-label="Places found">
            {shown.length === 0 && (
              <li className="muted maps-none">No places found{nearMe ? ` within ${radius} km. Try a bigger radius.` : "."}</li>
            )}
            {shown.length > 0 && <li className="maps-count muted">{shown.length} found{me ? ", nearest first" : ""}</li>}
            {shown.map((p) => (
              <li key={p.id} className={picked?.id === p.id ? "active" : ""}>
                <button className="maps-place" onClick={() => setPicked(p)} aria-current={picked?.id === p.id}>
                  <MapIcon width={16} height={16} />
                  <span className="maps-place-text">
                    <span className="maps-name">{p.name}</span>
                    {p.address && <span className="maps-address">{p.address}</span>}
                  </span>
                  {p.km != null && <span className="maps-km">{km(p.km)}</span>}
                </button>
                <div className="maps-actions">
                  <a className="small-btn" href={directionsUrl(p, nearMe ? me : null)} target="_blank" rel="noopener noreferrer">
                    <NavigateIcon width={14} height={14} /> Directions
                  </a>
                  <button className="small-btn" onClick={() => copy(p)}>
                    <CopyIcon width={14} height={14} /> {copied === p.id ? "Copied" : "Copy address"}
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
        <div className="maps-frame">
          <div ref={mapDiv} className="maps-map" role="application"
            aria-label="Map. Click to set your exact spot." />
        </div>
      </div>
      <p className="muted maps-note">Map data © OpenStreetMap contributors. Searches, and the spot you set,
        are sent to OpenStreetMap to find places. Distances are in a straight line.</p>
    </section>
  );
}
