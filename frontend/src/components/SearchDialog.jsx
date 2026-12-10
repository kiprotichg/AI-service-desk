import { useEffect, useRef, useState } from "react";
import { api } from "../api/client.js";
import { CloseIcon, NewChatIcon, SearchIcon } from "./Icons.jsx";

const DAY = 86400000;

/** "Today", "Yesterday", "3 days ago" or a date. */
function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const days = Math.floor((Date.now() - d.getTime()) / DAY);
  if (days < 1) return "Today";
  if (days < 2) return "Yesterday";
  if (days < 7) return `${days} days ago`;
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

/** Highlight where the search words appear. */
function Highlight({ text, query }) {
  const q = query.trim();
  if (!q) return text;
  const at = text.toLowerCase().indexOf(q.toLowerCase());
  if (at < 0) return text;
  return (
    <>{text.slice(0, at)}<mark>{text.slice(at, at + q.length)}</mark>{text.slice(at + q.length)}</>
  );
}

/**
 * Search chats (Ctrl+K): titles and everything said in them, for signed-in users;
 * without an account, the titles of the chats in this browser.
 */
export default function SearchDialog({ chats, signedIn, onOpen, onNewChat, onClose }) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState(null);   // null: show recent chats
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [active, setActive] = useState(0);
  const inputRef = useRef(null);
  const listRef = useRef(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useEffect(() => {
    const prev = document.activeElement;
    inputRef.current?.focus();
    const onKey = (e) => { if (e.key === "Escape") closeRef.current(); };
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("keydown", onKey); prev?.focus?.(); };
  }, []);

  // Search as you type (a short pause first, so not every key press asks the server).
  useEffect(() => {
    const q = query.trim();
    setActive(0);
    if (q.length < 2) { setResults(null); setError(""); return undefined; }
    if (!signedIn) {
      setResults(chats.filter((c) => (c.title || "").toLowerCase().includes(q.toLowerCase()))
        .map((c) => ({ id: c.id, title: c.title || "New chat", updated_at: c.updated_at, snippet: "" })));
      return undefined;
    }
    let live = true;
    setLoading(true);
    const t = setTimeout(() => {
      api.searchChats(q)
        .then((r) => { if (live) { setResults(r); setError(""); } })
        .catch((e) => live && setError(e.message))
        .finally(() => live && setLoading(false));
    }, 250);
    return () => { live = false; clearTimeout(t); };
  }, [query, signedIn, chats]);

  const shown = results ?? chats.slice(0, 8).map((c) => ({
    id: c.id, title: c.title || "New chat", updated_at: c.updated_at, snippet: "" }));
  const known = new Map(chats.map((c) => [c.id, c]));

  function open(item) {
    const chat = known.get(item.id);
    if (chat) { onOpen(chat); onClose(); }
    else setError("That chat isn't in your recent list, so it can't be opened from here.");
  }

  function onKeyDown(e) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const next = Math.max(0, Math.min(shown.length - 1, active + (e.key === "ArrowDown" ? 1 : -1)));
      setActive(next);
      listRef.current?.children[next]?.scrollIntoView({ block: "nearest" });
    }
    if (e.key === "Enter" && shown[active]) { e.preventDefault(); open(shown[active]); }
  }

  return (
    <div className="modal-backdrop search-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal search-modal" role="dialog" aria-modal="true" aria-label="Search chats">
        <div className="search-head">
          <SearchIcon width={18} height={18} />
          <input ref={inputRef} value={query} onChange={(e) => setQuery(e.target.value)}
            onKeyDown={onKeyDown} placeholder="Search chats…" aria-label="Search chats"
            role="combobox" aria-expanded="true" aria-controls="search-results"
            aria-activedescendant={shown[active] ? `search-${shown[active].id}` : undefined} />
          <button className="icon-btn small" onClick={onClose} aria-label="Close search"><CloseIcon width={16} height={16} /></button>
        </div>
        <button className="search-row new" onClick={() => { onNewChat(); onClose(); }}>
          <NewChatIcon width={16} height={16} /> New chat
        </button>
        <div className="search-label">{results ? (loading ? "Searching…" : "Results") : "Recent chats"}</div>
        {error && <p className="error search-error">{error}</p>}
        <ul id="search-results" ref={listRef} className="search-results" role="listbox">
          {shown.map((r, i) => (
            <li key={r.id} id={`search-${r.id}`} role="option" aria-selected={i === active}>
              <button className={`search-row ${i === active ? "active" : ""}`}
                onMouseEnter={() => setActive(i)} onClick={() => open(r)}>
                <span className="search-title"><Highlight text={r.title} query={query} /></span>
                {r.snippet && <span className="search-snippet"><Highlight text={r.snippet} query={query} /></span>}
                <span className="search-when">{when(r.updated_at)}</span>
              </button>
            </li>
          ))}
        </ul>
        {results && !loading && results.length === 0 && (
          <p className="muted search-empty">No chats match “{query.trim()}”.</p>
        )}
        {!signedIn && <p className="muted search-empty">Sign in to search inside your messages too.</p>}
      </div>
    </div>
  );
}
