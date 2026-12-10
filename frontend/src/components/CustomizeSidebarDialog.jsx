import { pagesFor } from "../lib/sidebarPages.js";
import Dialog from "./Dialog.jsx";

/** Choose which pages sit in the sidebar; the others stay under More. */
export default function CustomizeSidebarDialog({ pinned, signedIn, onChange, onClose }) {
  const pages = pagesFor(signedIn);
  return (
    <Dialog title="Customize sidebar" onClose={onClose} className="small">
      <p className="muted customize-intro">Choose what shows in the sidebar. Everything else stays under More.</p>
      <ul className="customize-list">
        {pages.map((p) => (
          <li key={p.key}>
            <span className="customize-icon"><p.Icon width={18} height={18} /></span>
            <span className="customize-label">{p.label}</span>
            <label className="switch" title={pinned[p.key] ? "Move under More" : "Show in sidebar"}>
              <input type="checkbox" role="switch" aria-label={`Show ${p.label} in the sidebar`}
                checked={Boolean(pinned[p.key])}
                onChange={(e) => onChange({ ...pinned, [p.key]: e.target.checked })} />
              <span className="switch-track" aria-hidden="true" />
            </label>
          </li>
        ))}
      </ul>
      <div className="dialog-actions">
        <button type="button" className="primary" onClick={onClose}>Done</button>
      </div>
    </Dialog>
  );
}
