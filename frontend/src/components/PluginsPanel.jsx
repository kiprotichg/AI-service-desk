import { useEffect, useState } from "react";
import { api } from "../api/client.js";
import { ChartIcon, FileIcon, GlobeIcon, HeadsetIcon, MailIcon, PluginIcon, FolderIcon } from "./Icons.jsx";

const ICONS = {
  web_search: GlobeIcon, erp: ChartIcon, documents: FileIcon, helpdesk: HeadsetIcon,
  gmail: MailIcon, google_drive: FolderIcon, google_calendar: PluginIcon,
};

function PluginCard({ plugin, busy, onToggle }) {
  const Icon = ICONS[plugin.id] || PluginIcon;
  const id = `plugin-${plugin.id}`;
  return (
    <li className={`plugin-card ${plugin.available ? "" : "unavailable"}`}>
      <span className="plugin-icon"><Icon width={20} height={20} /></span>
      <div className="plugin-text">
        <span className="plugin-name" id={`${id}-name`}>{plugin.name}</span>
        <span className="plugin-desc">{plugin.description}</span>
        {!plugin.available && <span className="plugin-reason">{plugin.reason}</span>}
      </div>
      {!plugin.later && (
        <label className="switch" title={plugin.available ? (plugin.enabled ? "Turn off" : "Turn on") : plugin.reason}>
          <input type="checkbox" role="switch" checked={plugin.enabled} aria-label={plugin.name}
            disabled={!plugin.available || busy} onChange={(e) => onToggle(plugin, e.target.checked)} />
          <span className="switch-track" aria-hidden="true" />
        </label>
      )}
    </li>
  );
}

/** Switch the app's tools on or off for your account. */
export default function PluginsPanel({ onUserChange }) {
  const [plugins, setPlugins] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    api.listPlugins().then(setPlugins).catch((e) => { setPlugins([]); setError(e.message); });
  }, []);

  async function toggle(plugin, enabled) {
    setBusy(plugin.id);
    setError("");
    setPlugins((list) => list.map((p) => (p.id === plugin.id ? { ...p, enabled } : p)));
    try {
      const res = await api.setPlugin(plugin.id, enabled);
      setPlugins(res.plugins);
      onUserChange(res.user);
    } catch (e) {
      setError(e.message);
      setPlugins((list) => list.map((p) => (p.id === plugin.id ? { ...p, enabled: !enabled } : p)));
    } finally {
      setBusy("");
    }
  }

  const ready = (plugins || []).filter((p) => !p.later);
  const later = (plugins || []).filter((p) => p.later);
  return (
    <section className="card plugins">
      <div className="panel-head"><h2>Plugins</h2></div>
      <p className="muted plugins-intro">Choose which tools the assistant uses for your account.
        Changes apply to your next message.</p>
      {error && <p className="error" role="alert">{error}</p>}
      {plugins === null ? <p className="muted">Loading…</p> : (
        <>
          <ul className="plugin-grid">
            {ready.map((p) => <PluginCard key={p.id} plugin={p} busy={busy === p.id} onToggle={toggle} />)}
          </ul>
          {later.length > 0 && (
            <>
              <h3 className="plugins-sub">Not available yet</h3>
              <ul className="plugin-grid">
                {later.map((p) => <PluginCard key={p.id} plugin={p} />)}
              </ul>
            </>
          )}
        </>
      )}
    </section>
  );
}
