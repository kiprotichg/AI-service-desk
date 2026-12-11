import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client.js";
import { STATUS_LABEL, slaLabel, useNow, when } from "../lib/tickets.js";
import ArticleDialog from "./ArticleDialog.jsx";
import { ArrowLeftIcon, BookIcon, SparkIcon, TrashIcon } from "./Icons.jsx";

/** One field that saves when you leave it or press Enter, and only if it changed. */
function Field({ label, value, maxLength, onSave }) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  const commit = () => { if (draft.trim() !== value) onSave(draft.trim()); };
  return (
    <label className="td-field">
      <span>{label}</span>
      <input value={draft} maxLength={maxLength} placeholder="Missing"
        className={value ? "" : "is-missing"}
        onChange={(e) => setDraft(e.target.value)} onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") e.currentTarget.blur();
          if (e.key === "Escape") { setDraft(value); e.currentTarget.blur(); }
        }} />
    </label>
  );
}

function Transcript({ conversation }) {
  const endRef = useRef(null);
  const count = conversation?.messages.length || 0;
  useEffect(() => { endRef.current?.scrollIntoView({ block: "nearest" }); }, [count]);
  if (!conversation) return <p className="muted">This ticket's chat was deleted.</p>;
  return (
    <ol className="td-chat" aria-label="The customer's chat">
      {conversation.messages.map((m) => {
        const who = m.role === "user" ? `${conversation.customer_name || "Customer"}`
          : m.role === "agent" ? `${m.author || "Support"} · support` : "AI assistant";
        return (
          <li key={m.id} className={`td-msg td-${m.role}`}>
            <div className="td-who">
              {who} <span className="muted">{when(m.created_at)}</span>
              {m.rating && <span className={`td-rating ${m.rating}`}>
                {m.rating === "up" ? "Rated helpful" : "Rated not helpful"}</span>}
            </div>
            <div className="td-text">{m.content}</div>
            {m.attachments?.length > 0 && (
              <div className="td-files muted">
                {m.attachments.map((a) => a.filename).join(", ")}
              </div>
            )}
          </li>
        );
      })}
      <li ref={endRef} aria-hidden="true" />
    </ol>
  );
}

export default function TicketDetail({ ticketId, staff, me, onBack, onChanged }) {
  const [t, setT] = useState(null);
  const [error, setError] = useState("");
  const [reply, setReply] = useState("");
  const [undo, setUndo] = useState(null);      // the text a draft replaced
  const [drafting, setDrafting] = useState(false);
  const [draftNote, setDraftNote] = useState("");
  const [sending, setSending] = useState(false);
  const [note, setNote] = useState("");
  const [article, setArticle] = useState(null);
  const [saved, setSaved] = useState("");
  const now = useNow();

  const load = useCallback(() => api.getTicket(ticketId)
    .then((data) => { setT(data); setError(""); })
    .catch((e) => setError(e.message)), [ticketId]);

  useEffect(() => {
    load();
    const timer = setInterval(load, 30000);   // the customer may write again meanwhile
    return () => clearInterval(timer);
  }, [load]);

  async function update(changes) {
    try {
      const updated = await api.updateTicket(ticketId, changes);
      setT((old) => ({ ...old, ...updated }));
      onChanged?.(updated);
      setError("");
    } catch (e) {
      setError(e.message);
    }
  }

  async function draft() {
    setDrafting(true);
    setDraftNote("");
    try {
      const res = await api.draftTicketReply(ticketId);
      if (reply.trim()) setUndo(reply);
      setReply(res.draft);
      setDraftNote(res.notice || "Drafted by the AI: check it before you send.");
    } catch (e) {
      setError(e.message);
    } finally {
      setDrafting(false);
    }
  }

  async function send(e) {
    e.preventDefault();
    if (!reply.trim()) return;
    setSending(true);
    try {
      const res = await api.replyToTicket(ticketId, reply.trim());
      setT((old) => ({ ...old, ...res.ticket, conversation: old.conversation && {
        ...old.conversation, messages: [...old.conversation.messages, res.message] } }));
      onChanged?.(res.ticket);
      setReply("");
      setUndo(null);
      setDraftNote("");
      setSaved("Sent. The customer sees it in their chat.");
      setTimeout(() => setSaved(""), 4000);
      setError("");
    } catch (err) {
      setError(err.message);
    } finally {
      setSending(false);
    }
  }

  async function addNote(e) {
    e.preventDefault();
    if (!note.trim()) return;
    try {
      const n = await api.addTicketNote(ticketId, note.trim());
      setT((old) => ({ ...old, notes: [...old.notes, n] }));
      setNote("");
    } catch (err) {
      setError(err.message);
    }
  }

  async function removeNote(id) {
    try {
      await api.deleteTicketNote(ticketId, id);
      setT((old) => ({ ...old, notes: old.notes.filter((n) => n.id !== id) }));
    } catch (err) {
      setError(err.message);
    }
  }

  if (!t) {
    return (
      <section className="card">
        <button className="ghost back-btn" onClick={onBack}><ArrowLeftIcon width={16} height={16} /> Tickets</button>
        {error ? <p className="error">{error}</p> : <p className="muted">Loading…</p>}
      </section>
    );
  }

  const service = t.module !== "sales";
  const timer = slaLabel(t.sla, now);
  const lastAgentReply = [...(t.conversation?.messages || [])].reverse().find((m) => m.role === "agent");
  const canReply = Boolean(t.conversation);

  return (
    <section className="ticket-detail">
      <div className="td-head">
        <button className="ghost back-btn" onClick={onBack}>
          <ArrowLeftIcon width={16} height={16} /> Tickets
        </button>
        <div className="td-title">
          <h2>#{t.id} {t.subject}</h2>
          <div className="td-tags">
            <span className={`module-tag module-${t.module}`}>{service ? "Service" : "Sales"}</span>
            <span className={`sla-chip sla-${timer.tone}`} title={timer.title}>{timer.text}</span>
            <span className="muted">Opened {when(t.created_at)}</span>
          </div>
        </div>
      </div>
      {error && <p className="error">{error}</p>}

      <div className="td-grid">
        <div className="td-main card">
          <div className="card-head">
            <h3>Conversation</h3>
            <button className="ghost small-btn" onClick={() => setArticle({
              question: t.subject, answer: lastAgentReply?.content || "", module: t.module })}
              title="Save the answer to this problem as a help article, so the AI can answer it next time">
              <BookIcon width={15} height={15} /> Turn into help article
            </button>
          </div>
          <Transcript conversation={t.conversation} />

          {canReply && (
            <form className="td-reply" onSubmit={send}>
              <label htmlFor="td-reply-text" className="td-label">
                Reply to {t.conversation.customer_name || "the customer"}
              </label>
              <textarea id="td-reply-text" rows={5} value={reply} maxLength={5000}
                onChange={(e) => setReply(e.target.value)}
                placeholder="Write your answer. It appears in the customer's chat, signed with your name." />
              {draftNote && <p className="muted small-hint">{draftNote}
                {undo !== null && (
                  <> <button type="button" className="link-btn" onClick={() => {
                    setReply(undo); setUndo(null); setDraftNote(""); }}>Undo</button></>
                )}</p>}
              <div className="td-reply-actions">
                <button type="button" className="ghost" onClick={draft} disabled={drafting}>
                  <SparkIcon width={15} height={15} /> {drafting ? "Drafting…" : "Draft with AI"}
                </button>
                <span className="muted small-hint">
                  {t.conversation.customer_email ? `They're also emailed at ${t.conversation.customer_email}.`
                    : "They see it next time they open the chat."}
                </span>
                <button className="primary" disabled={sending || !reply.trim()}>
                  {sending ? "Sending…" : "Send reply"}
                </button>
              </div>
              {saved && <p className="ok-note">{saved}</p>}
            </form>
          )}
        </div>

        <aside className="td-side">
          <div className="card td-props">
            <label className="td-field">
              <span>Status</span>
              <select value={t.status} onChange={(e) => update({ status: e.target.value })}>
                {Object.entries(STATUS_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </label>
            <label className="td-field">
              <span>Priority</span>
              <select value={t.priority} className={`prio-${t.priority}`}
                onChange={(e) => update({ priority: e.target.value })}>
                <option value="low">Low</option>
                <option value="medium">Medium</option>
                <option value="high">High</option>
              </select>
            </label>
            <label className="td-field">
              <span>Assigned to</span>
              <select value={t.assignee?.key || ""} onChange={(e) => update({ assignee: e.target.value })}>
                <option value="">Nobody</option>
                {staff.map((p) => (
                  <option key={p.key} value={p.key}>{p.name}{p.key === me ? " (you)" : ""}</option>
                ))}
                {t.assignee && !staff.some((p) => p.key === t.assignee.key) && (
                  <option value={t.assignee.key}>{t.assignee.name}</option>
                )}
              </select>
            </label>
            {me && t.assignee?.key !== me && (
              <button className="ghost small-btn" onClick={() => update({ assignee: me })}>Assign to me</button>
            )}
            {service && (
              <>
                <Field label="Equipment serial" value={t.serial_number} maxLength={100}
                  onSave={(v) => update({ serial_number: v })} />
                <Field label="Customer site" value={t.customer_site} maxLength={200}
                  onSave={(v) => update({ customer_site: v })} />
              </>
            )}
            <dl className="td-facts">
              <dt>Customer</dt><dd>{t.customer_name || "Guest"}
                {t.conversation?.customer_email && <span className="muted"> · {t.conversation.customer_email}</span>}</dd>
              <dt>First reply</dt><dd>{t.first_response_at ? when(t.first_response_at) : "Not yet"}</dd>
              <dt>Resolved</dt><dd>{t.resolved_at ? when(t.resolved_at) : "Not yet"}</dd>
            </dl>
          </div>

          <div className="card td-notes">
            <h3>Internal notes</h3>
            <p className="muted small-hint">Only the support team sees these.</p>
            {t.notes.length === 0 ? <p className="muted">No notes yet.</p> : (
              <ul>
                {t.notes.map((n) => (
                  <li key={n.id}>
                    <div className="td-who">{n.author} <span className="muted">{when(n.created_at)}</span>
                      {n.author_key === me && (
                        <button className="icon-btn small" onClick={() => removeNote(n.id)}
                          title="Delete note" aria-label="Delete note"><TrashIcon width={14} height={14} /></button>
                      )}
                    </div>
                    <div className="td-text">{n.body}</div>
                  </li>
                ))}
              </ul>
            )}
            <form onSubmit={addNote} className="td-note-form">
              <textarea rows={3} value={note} maxLength={3000} aria-label="New internal note"
                onChange={(e) => setNote(e.target.value)}
                placeholder="e.g. Called the site, technician booked for Monday" />
              <button className="ghost" disabled={!note.trim()}>Add note</button>
            </form>
          </div>
        </aside>
      </div>

      {article && (
        <ArticleDialog article={article} onClose={() => setArticle(null)}
          onSaved={() => { setSaved("Help article saved. The AI uses it from now on."); setTimeout(() => setSaved(""), 5000); }} />
      )}
    </section>
  );
}
