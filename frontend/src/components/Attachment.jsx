import { useEffect, useRef, useState } from "react";
import { api } from "../api/client.js";
import { attachmentUrl, formatSize } from "../lib/files.js";
import { FORMAT_LABELS } from "../lib/formats.js";
import { ChevronDownIcon, FileIcon } from "./Icons.jsx";
import Menu from "./Menu.jsx";
import { usePlugin } from "../lib/plugins.js";

/** "Convert" under an uploaded file: download it as PDF, Word, Excel, ... */
function ConvertButton({ att, token }) {
  const [open, setOpen] = useState(false);
  const [state, setState] = useState("idle");   // idle | working | failed
  const [error, setError] = useState("");
  const anchorRef = useRef(null);

  async function convert(format) {
    setState("working");
    setError("");
    try {
      await api.convertAttachment(att.id, token, format);
      setState("idle");
    } catch (err) {
      setState("failed");
      setError(err.message);
    }
  }

  const items = att.convert_to.map((format) => ({
    label: FORMAT_LABELS[format] || format, icon: <FileIcon width={18} height={18} />,
    onSelect: () => convert(format) }));
  return (
    <div className="menu-anchor convert-wrap">
      <button ref={anchorRef} type="button" className="convert-btn" onClick={() => setOpen((o) => !o)}
        disabled={state === "working"} aria-haspopup="menu" aria-expanded={open}
        aria-label={`Convert ${att.filename}`}>
        {state === "working" ? "Converting…" : "Convert"} <ChevronDownIcon width={14} height={14} />
      </button>
      {open && (
        <Menu items={items} label={`Convert ${att.filename} to`} anchorRef={anchorRef}
          className="menu-up menu-left" onClose={() => setOpen(false)} />
      )}
      {error && <p className="convert-error" role="alert">{error}</p>}
    </div>
  );
}

/** One file with a Convert menu when it can be turned into other formats. */
export default function Attachment({ att, token, convertible = true }) {
  const documentsOn = usePlugin("documents");
  const canConvert = Boolean(convertible && documentsOn && token && typeof att.id === "number"
    && att.convert_to?.length);
  if (!canConvert) return <AttachmentCard att={att} token={token} />;
  return (
    <div className="att-with-convert">
      <AttachmentCard att={att} token={token} />
      <ConvertButton att={att} token={token} />
    </div>
  );
}

/** Shows one file: a thumbnail for photos, a download chip for other files. */
function AttachmentCard({ att, token }) {
  const [url, setUrl] = useState(att.localUrl || null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (att.localUrl || !token || typeof att.id !== "number") return;
    let live = true;
    attachmentUrl(att, token)
      .then((u) => live && setUrl(u))
      .catch(() => live && setFailed(true));
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [att.id, att.key, att.localUrl, token]);

  if (att.kind === "image" && !failed) {
    return url ? (
      <a className="att-image" href={url} target="_blank" rel="noreferrer" title={att.filename}>
        <img src={url} alt={att.filename} />
      </a>
    ) : <div className="att-image placeholder" aria-label={`Loading ${att.filename}`} />;
  }

  const body = (
    <>
      <span className="att-icon"><FileIcon width={18} height={18} /></span>
      <span className="att-text">
        <span className="att-name">{att.filename}</span>
        <span className="att-meta">{failed ? "Unavailable" : formatSize(att.size || 0)}</span>
      </span>
    </>
  );
  return url ? (
    <a className="att-file" href={url} download={att.filename}>{body}</a>
  ) : <div className="att-file">{body}</div>;
}
