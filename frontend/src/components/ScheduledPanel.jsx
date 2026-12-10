import { useEffect, useState } from "react";
import { api } from "../api/client.js";
import { usePlugin } from "../lib/plugins.js";
import Dialog from "./Dialog.jsx";
import { EditIcon, PlayIcon, PlusIcon, ScheduledIcon, TrashIcon } from "./Icons.jsx";

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const FREQUENCIES = [
  ["daily", "Every day"], ["weekdays", "Weekdays (Mon-Fri)"], ["weekly", "Every week"],
  ["monthly", "Every month"], ["once", "Once"],
];
const MODES = [["service", "Service module"], ["sales", "Sales module"], ["general", "General"]];

const IDEAS = [
  { title: "Morning service summary", mode: "service", frequency: "weekdays", time: "08:00",
    prompt: "Summarise the open service requests: how many, which are urgent, and which are overdue." },
  { title: "Weekly warranty check", mode: "service", frequency: "weekly", weekday: 0, time: "09:00",
    prompt: "List warranties and service contracts that expire in the next 30 days." },
  { title: "Monthly sales report", mode: "sales", frequency: "monthly", day_of_month: 1, time: "08:00",
    prompt: "Give me last month's sales summary: total, top customers and top items, as a table." },
];

const browserZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
const today = () => new Date().toLocaleDateString("en-CA");   // YYYY-MM-DD

function scheduleText(t) {
  const at = `at ${t.time}`;
  switch (t.frequency) {
    case "daily": return `Every day ${at}`;
    case "weekdays": return `Weekdays ${at}`;
    case "weekly": return `Every ${DAYS[t.weekday ?? 0]} ${at}`;
    case "monthly": return `Monthly on day ${t.day_of_month} ${at}`;
    default: return `Once on ${new Date(`${t.run_on}T00:00`).toLocaleDateString(undefined,
      { day: "numeric", month: "short", year: "numeric" })} ${at}`;
  }
}

const when = (iso) => (iso ? new Date(iso).toLocaleString(undefined,
  { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "");

/** New or edit form. */
function TaskDialog({ initial, onSave, onClose }) {
  const webSearchOn = usePlugin("web_search");
  const [t, setT] = useState({
    title: "", prompt: "", mode: "general", frequency: "daily", time: "08:00", weekday: 0,
    day_of_month: 1, run_on: today(), web_search: false, email_me: false, ...initial,
  });
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const set = (key) => (e) => setT((x) => ({
    ...x, [key]: e.target.type === "checkbox" ? e.target.checked
      : ["weekday", "day_of_month"].includes(key) ? Number(e.target.value) : e.target.value }));

  async function submit(e) {
    e.preventDefault();
    setSaving(true);
    setError("");
    const body = { title: t.title, prompt: t.prompt, mode: t.mode, frequency: t.frequency,
      time: t.time, timezone: initial?.timezone || browserZone(), web_search: t.web_search && webSearchOn,
      email_me: t.email_me };
    if (t.frequency === "weekly") body.weekday = t.weekday;
    if (t.frequency === "monthly") body.day_of_month = t.day_of_month;
    if (t.frequency === "once") body.run_on = t.run_on;
    try {
      await onSave(body);
      onClose();
    } catch (err) {
      setError(err.message);
      setSaving(false);
    }
  }

  return (
    <Dialog title={initial?.id ? "Edit scheduled task" : "New scheduled task"} onClose={onClose}>
      <form className="task-form" onSubmit={submit}>
        <label>Name
          <input value={t.title} onChange={set("title")} maxLength={80} required
            placeholder="e.g. Morning service summary" />
        </label>
        <label>What should the assistant do?
          <textarea value={t.prompt} onChange={set("prompt")} maxLength={2000} rows={4} required
            placeholder="e.g. Summarise the open service requests and flag the overdue ones." />
        </label>
        <label>Answer as
          <select value={t.mode} onChange={set("mode")}>
            {MODES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        <div className="task-row">
          <label>How often
            <select value={t.frequency} onChange={set("frequency")}>
              {FREQUENCIES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
          </label>
          {t.frequency === "weekly" && (
            <label>Day
              <select value={t.weekday} onChange={set("weekday")}>
                {DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
              </select>
            </label>
          )}
          {t.frequency === "monthly" && (
            <label>Day of month
              <input type="number" min={1} max={31} value={t.day_of_month} onChange={set("day_of_month")} />
            </label>
          )}
          {t.frequency === "once" && (
            <label>Date
              <input type="date" min={today()} value={t.run_on} onChange={set("run_on")} required />
            </label>
          )}
          <label>Time
            <input type="time" value={t.time} onChange={set("time")} required />
          </label>
        </div>
        <p className="muted task-zone">Times are in {initial?.timezone || browserZone()}.</p>
        {webSearchOn && (
          <label className="check"><input type="checkbox" checked={t.web_search} onChange={set("web_search")} />
            Search the web for up-to-date answers</label>
        )}
        <label className="check"><input type="checkbox" checked={t.email_me} onChange={set("email_me")} />
          Also email me the answer</label>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="dialog-actions">
          <button type="button" className="ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={saving}>{saving ? "Saving…" : "Save"}</button>
        </div>
      </form>
    </Dialog>
  );
}

function TaskCard({ task, onChange, onEdit, onDelete, onOpenChat, onError }) {
  const [busy, setBusy] = useState("");

  async function act(name, fn) {
    setBusy(name);
    onError("");
    try { onChange(await fn()); } catch (e) { onError(e.message); } finally { setBusy(""); }
  }

  const status = task.last_status === "failed" ? `Last run failed: ${task.last_error}`
    : task.last_run_at ? `Last run ${when(task.last_run_at)}` : "Hasn't run yet";
  return (
    <li className={`task-card ${task.enabled ? "" : "paused"}`}>
      <span className="plugin-icon"><ScheduledIcon width={20} height={20} /></span>
      <div className="task-text">
        <span className="plugin-name">{task.title}</span>
        <span className="task-when">{scheduleText(task)}
          {task.enabled && task.next_run_at && <> · Next: {when(task.next_run_at)}</>}
          {!task.enabled && <> · {task.frequency === "once" && task.last_run_at ? "Done" : "Paused"}</>}
        </span>
        <span className="plugin-desc task-prompt" title={task.prompt}>{task.prompt}</span>
        <span className={`task-status ${task.last_status === "failed" ? "failed" : ""}`}>
          {status}
          {task.chat && <> · <button className="link-button" onClick={() => onOpenChat(task.chat)}>Open chat</button></>}
        </span>
      </div>
      <div className="task-actions">
        <button className="icon-btn small" disabled={Boolean(busy)} title="Run now" aria-label={`Run ${task.title} now`}
          onClick={() => act("run", () => api.runScheduled(task.id))}>
          {busy === "run" ? <span className="spinner" aria-hidden="true" /> : <PlayIcon width={16} height={16} />}
        </button>
        <button className="icon-btn small" disabled={Boolean(busy)} title="Edit" aria-label={`Edit ${task.title}`}
          onClick={() => onEdit(task)}><EditIcon width={16} height={16} /></button>
        <button className="icon-btn small" disabled={Boolean(busy)} title="Delete" aria-label={`Delete ${task.title}`}
          onClick={() => onDelete(task)}><TrashIcon width={16} height={16} /></button>
        <label className="switch" title={task.enabled ? "Pause" : "Resume"}>
          <input type="checkbox" role="switch" aria-label={`${task.title} on`} checked={task.enabled}
            disabled={Boolean(busy)}
            onChange={(e) => act("toggle", () => api.updateScheduled(task.id, { enabled: e.target.checked }))} />
          <span className="switch-track" aria-hidden="true" />
        </label>
      </div>
    </li>
  );
}

/** Questions the assistant answers by itself on a schedule. */
export default function ScheduledPanel({ onOpenChat, onChatChanged }) {
  const [tasks, setTasks] = useState(null);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState(null);     // null | {} (new) | task
  const [deleting, setDeleting] = useState(null);

  useEffect(() => {
    api.listScheduled().then(setTasks).catch((e) => { setTasks([]); setError(e.message); });
  }, []);

  const replace = (t) => {
    if (t.chat) onChatChanged?.(t.chat);     // a run adds to the task's chat: show it in Recent
    setTasks((list) => {
      const rest = list.filter((x) => x.id !== t.id);
      return list.some((x) => x.id === t.id) ? list.map((x) => (x.id === t.id ? t : x)) : [t, ...rest];
    });
  };

  async function save(body) {
    const saved = editing?.id ? await api.updateScheduled(editing.id, body) : await api.createScheduled(body);
    replace(saved);
  }

  async function remove() {
    const t = deleting;
    setDeleting(null);
    try {
      await api.deleteScheduled(t.id);
      setTasks((list) => list.filter((x) => x.id !== t.id));
    } catch (e) { setError(e.message); }
  }

  return (
    <section className="card scheduled">
      <div className="panel-head">
        <h2>Scheduled</h2>
        <button className="primary new-task" onClick={() => setEditing({})}>
          <PlusIcon width={16} height={16} /> New task
        </button>
      </div>
      <p className="muted plugins-intro">The assistant answers these by itself at the times you choose.
        Each answer is saved in the task's own chat.</p>
      {error && <p className="error" role="alert">{error}</p>}
      {tasks === null ? <p className="muted">Loading…</p> : tasks.length === 0 ? (
        <div className="task-empty">
          <p className="muted">No scheduled tasks yet. Start from an idea:</p>
          <ul className="task-ideas">
            {IDEAS.map((idea) => (
              <li key={idea.title}>
                <button className="task-idea" onClick={() => setEditing(idea)}>
                  <span className="plugin-name">{idea.title}</span>
                  <span className="plugin-desc">{scheduleText(idea)}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <ul className="task-list">
          {tasks.map((t) => (
            <TaskCard key={t.id} task={t} onChange={replace} onEdit={setEditing}
              onDelete={setDeleting} onOpenChat={onOpenChat} onError={setError} />
          ))}
        </ul>
      )}

      {editing && <TaskDialog initial={editing} onSave={save} onClose={() => setEditing(null)} />}
      {deleting && (
        <Dialog title="Delete scheduled task?" onClose={() => setDeleting(null)} className="small">
          <p>“{deleting.title}” will stop running. Its chat and earlier answers stay.</p>
          <div className="dialog-actions">
            <button type="button" className="ghost" onClick={() => setDeleting(null)}>Cancel</button>
            <button type="button" className="danger-btn" onClick={remove}>Delete</button>
          </div>
        </Dialog>
      )}
    </section>
  );
}
