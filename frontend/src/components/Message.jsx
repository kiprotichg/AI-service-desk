import { useEffect, useRef, useState } from "react";
import { api } from "../api/client.js";
import { FORMAT_LABELS, hasTable } from "../lib/formats.js";
import Attachment from "./Attachment.jsx";
import Menu from "./Menu.jsx";
import { usePlugin } from "../lib/plugins.js";
import { CheckIcon, CopyIcon, DownloadIcon, EditIcon, FileIcon, HeadsetIcon, RegenerateIcon, SparkIcon,
  StopIcon, ThumbDownIcon, ThumbUpIcon, VolumeIcon } from "./Icons.jsx";
import { readAloud, ttsSupported, useSpeakingId } from "../lib/speech.js";

/** Speaker button: read this answer aloud through the computer's speakers; click again to stop. */
function ReadAloudButton({ id, text }) {
  const speaking = useSpeakingId() === id;
  if (!ttsSupported) return null;
  return (
    <button className={`icon-btn small ${speaking ? "reading" : ""}`}
      onClick={() => (speaking ? readAloud.stop() : readAloud.start(id, text))} disabled={!text}
      title={speaking ? "Stop reading" : "Read aloud"} aria-label={speaking ? "Stop reading" : "Read aloud"}
      aria-pressed={speaking}>
      {speaking ? <StopIcon width={16} height={16} /> : <VolumeIcon width={16} height={16} />}
    </button>
  );
}

/** Thumbs up / down on a reply. Click the chosen one again to take it back. */
function RateButtons({ convId, token, message }) {
  const [rating, setRating] = useState(message.rating || null);
  const [thanks, setThanks] = useState(false);
  useEffect(() => setRating(message.rating || null), [message.rating]);

  async function rate(value) {
    const next = rating === value ? null : value;
    const before = rating;
    setRating(next);
    try {
      await api.rateMessage(convId, token, message.id, next);
      setThanks(Boolean(next));
      if (next) setTimeout(() => setThanks(false), 2500);
    } catch {
      setRating(before);
    }
  }

  return (
    <>
      <button className={`icon-btn small ${rating === "up" ? "rated" : ""}`} onClick={() => rate("up")}
        title="Helpful" aria-label="Helpful" aria-pressed={rating === "up"}>
        <ThumbUpIcon width={16} height={16} />
      </button>
      <button className={`icon-btn small ${rating === "down" ? "rated" : ""}`} onClick={() => rate("down")}
        title="Not helpful" aria-label="Not helpful" aria-pressed={rating === "down"}>
        <ThumbDownIcon width={16} height={16} />
      </button>
      {thanks && <span className="rate-thanks" role="status">Thanks for the feedback</span>}
    </>
  );
}

/** Copy text; falls back to a hidden textarea when the Clipboard API is refused. */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;top:-1000px;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch { ok = false; }
    ta.remove();
    return ok;
  }
}

function CopyButton({ text, label }) {
  const [state, setState] = useState("idle"); // idle | copied | failed
  async function copy() {
    setState((await copyText(text)) ? "copied" : "failed");
    setTimeout(() => setState("idle"), 1500);
  }
  const copied = state === "copied";
  return (
    <button className="icon-btn small" onClick={copy}
      title={copied ? "Copied" : state === "failed" ? "Couldn't copy" : "Copy"}
      aria-label={copied ? "Copied" : state === "failed" ? "Couldn't copy" : label}
      disabled={!text}>
      {copied ? <CheckIcon width={16} height={16} /> : <CopyIcon width={16} height={16} />}
    </button>
  );
}

/** "Download as": this answer as a PDF, Word, Excel (when it has a table), Markdown or text file. */
function DownloadButton({ convId, messageId, token, content }) {
  const [open, setOpen] = useState(false);
  const [state, setState] = useState("idle");   // idle | working | failed
  const anchorRef = useRef(null);
  if (!convId || !token) return null;

  async function save(format) {
    setState("working");
    try {
      await api.exportMessage(convId, messageId, token, format);
      setState("idle");
    } catch {
      setState("failed");
      setTimeout(() => setState("idle"), 2500);
    }
  }

  const items = Object.entries(FORMAT_LABELS)
    .filter(([format]) => format !== "xlsx" || hasTable(content))
    .map(([format, label]) => ({ label, icon: <FileIcon width={18} height={18} />,
      onSelect: () => save(format) }));
  const title = state === "working" ? "Preparing download…"
    : state === "failed" ? "Couldn't download. Try again" : "Download as…";
  return (
    <div className="menu-anchor action-menu">
      <button ref={anchorRef} className={`icon-btn small ${state === "working" ? "working" : ""}`}
        onClick={() => setOpen((o) => !o)} disabled={!content || state === "working"}
        title={title} aria-label={title} aria-haspopup="menu" aria-expanded={open}>
        <DownloadIcon width={16} height={16} />
      </button>
      {open && (
        <Menu items={items} label="Download as" anchorRef={anchorRef}
          className="menu-up menu-left" onClose={() => setOpen(false)} />
      )}
    </div>
  );
}

const hostOf = (url) => { try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return url; } };

/** Web pages a web-search answer was based on. */
export function Sources({ sources }) {
  if (!sources?.length) return null;
  return (
    <div className="sources">
      <span className="sources-label">Sources</span>
      {sources.map((s) => (
        <a key={s.url} href={s.url} target="_blank" rel="noopener noreferrer nofollow"
          className="source" title={s.url}>
          {s.title && s.title !== s.url ? s.title : hostOf(s.url)}
        </a>
      ))}
    </div>
  );
}

/** In-place editor for one of your messages (Enter sends, Escape cancels). */
function EditBox({ initial, hasFiles, hasLater, onCancel, onSave }) {
  const [text, setText] = useState(initial);
  const ref = useRef(null);
  useEffect(() => {
    const el = ref.current;
    el?.focus();
    el?.setSelectionRange(el.value.length, el.value.length);
  }, []);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 240)}px`;
  }, [text]);

  const canSave = (text.trim() || hasFiles) && text.trim() !== initial.trim();
  return (
    <div className="edit-box">
      <textarea ref={ref} value={text} maxLength={2000} aria-label="Edit message"
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") onCancel();
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            if (canSave) onSave(text.trim());
          }
        }} />
      <div className="edit-foot">
        {hasLater && <span className="edit-hint">The replies after this message will be replaced.</span>}
        <button className="ghost" onClick={onCancel}>Cancel</button>
        <button className="primary" disabled={!canSave} onClick={() => onSave(text.trim())}>Send</button>
      </div>
    </div>
  );
}

/**
 * One chat message with ChatGPT-style actions:
 *  - your messages: Copy, Edit
 *  - assistant replies: Copy, and Regenerate on the latest reply
 */
export default function Message({ message, token, convId, busy, isLast, hasLater, onRegenerate,
  onEdit, onSuggest, closed }) {
  const { id, role, content, attachments = [], suggestions = [], sources = [] } = message;
  const [editing, setEditing] = useState(false);
  const documentsOn = usePlugin("documents");
  const saved = typeof id === "number"; // optimistic messages can't be edited yet

  if (role === "user") {
    return (
      <div className="msg msg-user">
        {attachments.length > 0 && (
          <div className="msg-attachments">
            {attachments.map((a) => <Attachment key={a.key || a.id} att={a} token={token} />)}
          </div>
        )}
        {editing ? (
          <EditBox initial={content} hasFiles={attachments.length > 0} hasLater={hasLater}
            onCancel={() => setEditing(false)}
            onSave={(text) => { setEditing(false); onEdit(id, text); }} />
        ) : (
          <>
            {content && <div className="user-bubble">{content}</div>}
            {saved && (
              <div className="msg-actions user-actions">
                <CopyButton text={content} label="Copy message" />
                <button className="icon-btn small" onClick={() => setEditing(true)} disabled={busy}
                  title="Edit message" aria-label="Edit message">
                  <EditIcon width={16} height={16} />
                </button>
              </div>
            )}
          </>
        )}
      </div>
    );
  }

  if (role === "agent") {
    // A person from the support team answered (from Tickets).
    return (
      <div className="msg msg-assistant msg-agent">
        <div className="avatar agent-avatar" aria-hidden="true"><HeadsetIcon width={16} height={16} /></div>
        <div className="assistant-body">
          <div className="agent-name">{message.author || "Support team"} <span>· Support team</span></div>
          <div className="assistant-text">{content}</div>
          <div className="msg-actions">
            <CopyButton text={content} label="Copy reply" />
            {saved && token && <RateButtons convId={convId} token={token} message={message} />}
          </div>
        </div>
      </div>
    );
  }

  if (message.streaming) {
    // Being written right now: the words so far (typing dots until the first ones).
    return (
      <div className="msg msg-assistant">
        <div className="avatar" aria-hidden="true"><SparkIcon width={16} height={16} /></div>
        <div className="assistant-body">
          {content ? <div className="assistant-text streaming">{content}</div> : (
            <div className="typing" aria-label="Assistant is typing"><span /><span /><span /></div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="msg msg-assistant">
      <div className="avatar" aria-hidden="true"><SparkIcon width={16} height={16} /></div>
      <div className="assistant-body">
        <div className="assistant-text">{content}</div>
        {attachments.length > 0 && (   /* files made for this answer, e.g. a PDF of it */
          <div className="assistant-files">
            {attachments.map((a) => (
              <Attachment key={a.key || a.id} att={a} token={token} convertible={false} />
            ))}
          </div>
        )}
        <Sources sources={sources} />
        {message.notice && <p className="reply-notice">{message.notice}</p>}
        {message.erp_note && <p className="erp-note">{message.erp_note}</p>}
        {message.thought_harder && <p className="thought-note">Thought harder about this answer</p>}
        <div className="msg-actions">
          <CopyButton text={content} label="Copy reply" />
          <ReadAloudButton id={id} text={content} />
          {saved && token && <RateButtons convId={convId} token={token} message={message} />}
          {saved && documentsOn && <DownloadButton convId={convId} messageId={id} token={token} content={content} />}
          {isLast && saved && (
            <button className="icon-btn small" onClick={() => onRegenerate(id)} disabled={busy}
              title="Regenerate response" aria-label="Regenerate response">
              <RegenerateIcon width={16} height={16} />
            </button>
          )}
        </div>
        {/* Follow-up questions, only under the latest reply (older ones go stale). */}
        {isLast && !closed && suggestions.length > 0 && (
          <div className="followups" role="group" aria-label="Suggested follow-up questions">
            {suggestions.map((s) => (
              <button key={s} className="followup" onClick={() => onSuggest(s)} disabled={busy}>
                <span aria-hidden="true" className="followup-arrow">↳</span>{s}
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
