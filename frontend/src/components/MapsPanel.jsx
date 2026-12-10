import { useState } from "react";
import { CopyIcon, LocateIcon, MapIcon, NavigateIcon, SearchIcon } from "./Icons.jsx";

// Places come from OpenStreetMap's free search (Nominatim); the map is its embeddable view.
const SEARCH_URL = "https://nominatim.openstreetmap.org/search";
const NAIROBI = { lat: -1.2864, lon: 36.8172 };
const NEAR_KM = 15;

const IDEAS = ["Petrol station", "Hospital", "ATM", "Hardware shop", "Restaurant"];

/** The OpenStreetMap embed for a point, zoomed to about `km` around it. */
function embedUrl({ lat, lon }, km = 1.5, marker = true) {
  const d = km / 111;
  const box = [lon - d, lat - d * 0.7, lon + d, lat + d * 0.7].map((n) => n.toFixed(5)).join(",");
  return `https://www.openstreetmap.org/export/embed.html?bbox=${box}&layer=mapnik`
    + (marker ? `&marker=${lat.toFixed(5)},${lon.toFixed(5)}` : "");
}

/** Straight-line distance in km. */
function distanceKm(a, b) {
  const r = (x) => (x * Math.PI) / 180;
  const h = Math.sin(r(b.lat - a.lat) / 2) ** 2
    + Math.cos(r(a.lat)) * Math.cos(r(b.lat)) * Math.sin(r(b.lon - a.lon) / 2) ** 2;
  return 12742 * Math.asin(Math.sqrt(h));
}

const directionsUrl = (p) => `https://www.google.com/maps/dir/?api=1&destination=${p.lat},${p.lon}`;

/** Find places on a map: search, near me, directions. */
export default function MapsPanel() {
  const [query, setQuery] = useState("");
  const [me, setMe] = useState(null);              // {lat, lon, label?}: your location or a typed area
  const [nearMe, setNearMe] = useState(false);
  const [results, setResults] = useState(null);
  const [picked, setPicked] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(null);
  const [areaNote, setAreaNote] = useState("");    // why we're asking for an area instead
  const [areaText, setAreaText] = useState("");
  const [areaBusy, setAreaBusy] = useState(false);

  function locate() {
    return new Promise((resolve, reject) => {
      // Browsers only share location with secure (https://) sites, and localhost.
      if (!window.isSecureContext) {
        reject(new Error("Your browser only shares your location with secure (https://) sites, "
          + "and this one isn't yet. Type your area instead:"));
        return;
      }
      if (!navigator.geolocation) {
        reject(new Error("This browser can't share its location. Type your area instead:"));
        return;
      }
      navigator.geolocation.getCurrentPosition(
        (pos) => resolve({ lat: pos.coords.latitude, lon: pos.coords.longitude }),
        (err) => reject(new Error(err.code === 1
          ? "Location is blocked for this site. Allow it in the browser's site settings, or type your area instead:"
          : "Couldn't find your location just now. Type your area instead:")),
        { enableHighAccuracy: false, timeout: 10000, maximumAge: 300000 });
    });
  }

  async function useMyLocation() {
    setError("");
    try {
      const here = await locate();
      setMe(here);
      setNearMe(true);
      setPicked(null);
      setAreaNote("");
    } catch (e) { setAreaNote(e.message); }
  }

  /** "Near me" without location: search around an area the person types. */
  async function useArea(e) {
    e.preventDefault();
    const q = areaText.trim();
    if (!q) return;
    setAreaBusy(true);
    setError("");
    try {
      const params = new URLSearchParams({ q, format: "jsonv2", limit: "1" });
      const res = await fetch(`${SEARCH_URL}?${params}`, { headers: { Accept: "application/json" } });
      if (!res.ok) throw new Error("The map search isn't answering right now. Try again in a moment.");
      const [place] = await res.json();
      if (!place) throw new Error(`Couldn't find “${q}”. Try a town or neighbourhood, e.g. Westlands, Nairobi.`);
      setMe({ lat: Number(place.lat), lon: Number(place.lon), label: place.name || q.split(",")[0] });
      setNearMe(true);
      setPicked(null);
      setAreaNote("");
    } catch (err) {
      setError(err.message === "Failed to fetch" ? "Couldn't reach the map search. Check the internet connection." : err.message);
    } finally {
      setAreaBusy(false);
    }
  }

  const nearLabel = me?.label ? `Near ${me.label}` : "Near me";

  async function search(text = query) {
    const q = text.trim();
    if (!q) return;
    setQuery(q);
    setBusy(true);
    setError("");
    try {
      const params = new URLSearchParams({ q, format: "jsonv2", limit: "12", addressdetails: "0" });
      if (nearMe && me) {
        const d = NEAR_KM / 111;
        params.set("viewbox", [me.lon - d, me.lat + d, me.lon + d, me.lat - d].join(","));
        params.set("bounded", "1");
      }
      const res = await fetch(`${SEARCH_URL}?${params}`, { headers: { Accept: "application/json" } });
      if (!res.ok) throw new Error("The map search isn't answering right now. Try again in a moment.");
      const found = (await res.json()).map((p) => {
        const [name, ...rest] = p.display_name.split(", ");
        const point = { lat: Number(p.lat), lon: Number(p.lon) };
        return { id: p.place_id, name: p.name || name, address: rest.join(", "), ...point,
                 km: me ? distanceKm(me, point) : null };
      });
      if (me) found.sort((a, b) => a.km - b.km);
      setResults(found);
      setPicked(found[0] || null);
    } catch (e) {
      setError(e.message === "Failed to fetch" ? "Couldn't reach the map search. Check the internet connection." : e.message);
    } finally {
      setBusy(false);
    }
  }

  async function copy(p) {
    try {
      await navigator.clipboard.writeText(`${p.name}, ${p.address}`);
      setCopied(p.id);
      setTimeout(() => setCopied(null), 1500);
    } catch { /* clipboard blocked: nothing to do */ }
  }

  const center = picked || me || NAIROBI;
  return (
    <section className="card maps">
      <div className="panel-head"><h2>Maps</h2></div>
      <form className="maps-search" onSubmit={(e) => { e.preventDefault(); search(); }}>
        <label className="lib-search maps-input">
          <SearchIcon width={16} height={16} />
          <input value={query} onChange={(e) => setQuery(e.target.value)}
            placeholder={nearMe ? `Search ${me?.label ? `near ${me.label}` : "near you"}, e.g. petrol station`
              : "Search for a place or address"}
            aria-label="Search for a place" />
        </label>
        <button type="button" className={`ghost near-btn ${nearMe ? "on" : ""}`} aria-pressed={nearMe}
          onClick={() => (nearMe ? setNearMe(false) : useMyLocation())}
          title={nearMe ? "Search everywhere" : "Search near my location"}>
          <LocateIcon width={16} height={16} /> {nearMe ? nearLabel : "Near me"}
        </button>
        <button type="submit" className="primary" disabled={busy || !query.trim()}>
          {busy ? "Searching…" : "Search"}
        </button>
      </form>
      {!results && (
        <div className="maps-ideas" aria-label="Try">
          {IDEAS.map((idea) => (
            <button key={idea} type="button" className="chip" onClick={() => search(idea)}>{idea}</button>
          ))}
        </div>
      )}
      {areaNote && (
        <form className="maps-area" onSubmit={useArea}>
          <p className="maps-area-note" role="status">{areaNote}</p>
          <div className="maps-area-row">
            <input value={areaText} onChange={(e) => setAreaText(e.target.value)} autoFocus
              placeholder="e.g. Westlands, Nairobi" aria-label="Your area" />
            <button type="submit" className="primary" disabled={areaBusy || !areaText.trim()}>
              {areaBusy ? "Finding…" : "Search near here"}
            </button>
            <button type="button" className="ghost" onClick={() => setAreaNote("")}>Cancel</button>
          </div>
        </form>
      )}
      {error && <p className="error" role="alert">{error}</p>}

      <div className="maps-body">
        {results && (
          <ul className="maps-results" aria-label="Places found">
            {results.length === 0 && <li className="muted maps-none">No places found{nearMe ? ` ${me?.label ? `near ${me.label}` : "near you"}` : ""}.</li>}
            {results.map((p) => (
              <li key={p.id} className={picked?.id === p.id ? "active" : ""}>
                <button className="maps-place" onClick={() => setPicked(p)} aria-current={picked?.id === p.id}>
                  <MapIcon width={16} height={16} />
                  <span className="maps-place-text">
                    <span className="maps-name">{p.name}</span>
                    <span className="maps-address">{p.address}</span>
                  </span>
                  {p.km != null && <span className="maps-km">{p.km < 10 ? p.km.toFixed(1) : Math.round(p.km)} km</span>}
                </button>
                <div className="maps-actions">
                  <a className="small-btn" href={directionsUrl(p)} target="_blank" rel="noopener noreferrer">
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
          <iframe key={`${center.lat},${center.lon}`} title={picked ? `Map of ${picked.name}` : "Map"}
            src={embedUrl(center, picked ? 1.5 : 6, Boolean(picked || me))}
            loading="lazy" referrerPolicy="no-referrer-when-downgrade" />
        </div>
      </div>
      <p className="muted maps-note">Map data © OpenStreetMap contributors. Searches are sent to OpenStreetMap,
        and with Near me so is the area around you (never your exact position).</p>
    </section>
  );
}
