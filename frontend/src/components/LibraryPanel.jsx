import { useEffect, useRef, useState } from "react";
import { api } from "../api/client.js";
import { formatSize } from "../lib/files.js";
import { FORMAT_LABELS } from "../lib/formats.js";
import { usePlugin } from "../lib/plugins.js";
import { ChevronDownIcon, DownloadIcon, FileIcon, SearchIcon, SparkIcon } from "./Icons.jsx";
import Menu from "./Menu.jsx";

const TABS = [
  { key: "all", label: "All" },
  { key: "images", label: "Images" },
  { key: "documents", label: "Documents" },
  { key: "created", label: "Made by AI" },
];

const EMPTY = {
  all: "Files you upload in chats, and files the assistant makes for you, show up here.",
  images: "No images yet. Photos and screenshots you add to chats show up here.",
  documents: "No documents yet. PDFs, Word, Excel and text files from your chats show up here.",
  created: "Nothing yet. Ask the assistant for a PDF, Word or Excel file and it shows up here.",
};

const when = (iso) => (iso ? new Date(iso).toLocaleDateString(undefined,
  { day: "numeric", month: "short", year: "numeric" }) : "");

/** The file type as a short badge: PDF, DOCX, PNG, ... */
const badge = (name) => (name.match(/\.([^.]+)$/)?.[1] || "file").toUpperCase().slice(0, 4);

/** Image thumbnail, loaded as the signed-in owner. */
function Thumb({ file }) {
  const [url, setUrl] = useState(null);
  useEffect(() => {
    let live = true;
    let made = null;
    api.fileBlob(file.id).then((b) => {
      made = URL.createObjectURL(b);
      if (live) setUrl(made);
    }).catch(() => {});
    return () => { live = false; if (made) URL.revokeObjectURL(made); };
  }, [file.id]);
  return url ? <img className="lib-thumb" src={url} alt="" /> : <span className="lib-thumb placeholder" />;
}

function RowActions({ file, onError }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const anchorRef = useRef(null);
  const documents = usePlugin("documents");

  async function run(fn) {
    setBusy(true);
    onError("");
    try { await fn(); } catch (e) { onError(e.message); } finally { setBusy(false); }
  }

  const convertItems = (documents ? file.convert_to || [] : []).map((format) => ({
    label: FORMAT_LABELS[format] || format, icon: <FileIcon width={18} height={18} />,
    onSelect: () => run(() => api.convertFile(file.id, format)) }));
  return (
    <div className="lib-actions">
      <button className="icon-btn small" disabled={busy} title="Download" aria-label={`Download ${file.filename}`}
        onClick={() => run(() => api.downloadFile(file.id, file.filename))}>
        <DownloadIcon width={16} height={16} />
      </button>
      {convertItems.length > 0 && (
        <div className="menu-anchor">
          <button ref={anchorRef} className="convert-btn" disabled={busy} aria-haspopup="menu"
            aria-expanded={open} onClick={() => setOpen((o) => !o)} aria-label={`Convert ${file.filename}`}>
            {busy ? "Working…" : "Convert"} <ChevronDownIcon width={14} height={14} />
          </button>
          {open && (
            <Menu items={convertItems} label={`Convert ${file.filename} to`} anchorRef={anchorRef}
              className="lib-menu" onClose={() => setOpen(false)} />
          )}
        </div>
      )}
    </div>
  );
}

/** Every file from your chats: what you uploaded and what the assistant made. */
export default function LibraryPanel({ chats, onOpenChat }) {
  const [tab, setTab] = useState("all");
  const [query, setQuery] = useState("");
  const [files, setFiles] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    const t = setTimeout(() => {
      api.myFiles(tab, query.trim())
        .then((f) => { if (live) { setFiles(f); setError(""); } })
        .catch((e) => live && setError(e.message));
    }, query ? 250 : 0);
    return () => { live = false; clearTimeout(t); };
  }, [tab, query]);

  const known = new Map(chats.map((c) => [c.id, c]));

  return (
    <section className="card library">
      <div className="panel-head">
        <h2>Library</h2>
        <label className="lib-search">
          <SearchIcon width={16} height={16} />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search library"
            aria-label="Search library by file name" />
        </label>
      </div>
      <div className="lib-tabs" role="tablist" aria-label="Show">
        {TABS.map((t) => (
          <button key={t.key} role="tab" aria-selected={tab === t.key}
            className={tab === t.key ? "active" : ""} onClick={() => setTab(t.key)}>{t.label}</button>
        ))}
      </div>

      {error && <p className="error" role="alert">{error}</p>}
      {files === null ? <p className="muted">Loading…</p> : files.length === 0 ? (
        <p className="muted lib-empty">{query.trim() ? `No files match “${query.trim()}”.` : EMPTY[tab]}</p>
      ) : (
        <div className="table-wrap">
          <table className="lib-table">
            <thead>
              <tr><th>Name</th><th className="lib-chat-col">Chat</th><th>Added</th><th>Size</th><th aria-label="Actions" /></tr>
            </thead>
            <tbody>
              {files.map((f) => {
                const chat = known.get(f.conversation_id);
                return (
                  <tr key={f.id}>
                    <td>
                      <div className="lib-name">
                        {f.kind === "image" ? <Thumb file={f} /> : <span className="lib-badge">{badge(f.filename)}</span>}
                        <span className="lib-file">
                          <span className="lib-filename" title={f.filename}>{f.filename}</span>
                          {f.source === "created" && (
                            <span className="lib-made"><SparkIcon width={11} height={11} /> Made by AI</span>
                          )}
                        </span>
                      </div>
                    </td>
                    <td className="lib-chat-col">
                      {chat ? (
                        <button className="link-button lib-chat" onClick={() => onOpenChat(chat)}
                          title={`Open “${f.conversation_title}”`}>{f.conversation_title}</button>
                      ) : <span className="muted">{f.conversation_title}</span>}
                    </td>
                    <td className="nowrap">{when(f.created_at)}</td>
                    <td className="nowrap">{formatSize(f.size)}</td>
                    <td><RowActions file={f} onError={setError} /></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
