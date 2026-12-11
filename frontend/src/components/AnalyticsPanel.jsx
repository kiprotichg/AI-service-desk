import { useEffect, useState } from "react";
import { api } from "../api/client.js";
import { span, when } from "../lib/tickets.js";
import ArticleDialog from "./ArticleDialog.jsx";

const pct = (x) => (x === null || x === undefined ? "–" : `${Math.round(x * 100)}%`);
const hours = (h) => (h === null || h === undefined ? "–" : span(h * 60));
const dayLabel = (iso) => new Date(`${iso}T00:00:00`).toLocaleDateString([], { day: "numeric", month: "short" });

/** Tickets opened per day: one series, so one colour and no legend; hover a day for its count. */
function TicketsPerDay({ data, days }) {
  const entries = Object.entries(data || {});
  const max = Math.max(1, ...entries.map(([, n]) => n));
  const total = entries.reduce((sum, [, n]) => sum + n, 0);
  const [hover, setHover] = useState(null);
  const ticks = [0, Math.floor(entries.length / 2), entries.length - 1];
  return (
    <div className="card trend-card">
      <div className="card-head">
        <h3>Tickets opened, last {days} days</h3>
        <span className="muted">{total} in all</span>
      </div>
      <div className="trend-plot" onMouseLeave={() => setHover(null)}>
        <span className="trend-max muted" aria-hidden="true">{max}</span>
        <div className="trend-bars" role="img"
          aria-label={`Tickets opened per day over the last ${days} days, ${total} in all, at most ${max} in a day`}>
          {entries.map(([day, n], i) => (
            <div key={day} className="trend-slot" onMouseEnter={() => setHover(i)}
              onFocus={() => setHover(i)} tabIndex={0} aria-label={`${dayLabel(day)}: ${n}`}>
              <span className={`trend-bar ${n ? "" : "zero"}`} style={{ height: `${(n / max) * 100}%` }} />
            </div>
          ))}
        </div>
        {hover !== null && entries[hover] && (
          <div role="status"
            className={`trend-tip ${hover < entries.length / 4 ? "from-left" : hover > entries.length * 3 / 4 ? "from-right" : ""}`}
            style={{ left: `${((hover + 0.5) / entries.length) * 100}%` }}>
            <strong>{entries[hover][1]}</strong> {entries[hover][1] === 1 ? "ticket" : "tickets"}
            <span className="muted"> · {dayLabel(entries[hover][0])}</span>
          </div>
        )}
      </div>
      <div className="trend-axis muted" aria-hidden="true">
        {ticks.map((i) => entries[i] && <span key={i}>{dayLabel(entries[i][0])}</span>)}
      </div>
    </div>
  );
}

/** What the AI couldn't settle: each one can become a help article. */
function Unanswered({ items, onWrite }) {
  return (
    <div className="card">
      <h3>Questions the AI couldn't answer</h3>
      <p className="muted small-hint">What opened a ticket, and answers people rated not helpful.
        A help article for each stops the next one.</p>
      {items.length === 0 ? <p className="muted">Nothing yet.</p> : (
        <ul className="unanswered">
          {items.map((item, i) => (
            <li key={i}>
              <div>
                <p>{item.question}</p>
                <span className="muted small-hint">
                  {item.why === "ticket" ? `Opened ticket #${item.ticket_id}` : "Rated not helpful"} · {when(item.at)}
                </span>
              </div>
              <button className="ghost small-btn" onClick={() => onWrite(item.question)}>Write article</button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function BarList({ title, data }) {
  const entries = Object.entries(data).sort((a, b) => b[1] - a[1]);
  const max = Math.max(1, ...entries.map(([, n]) => n));
  return (
    <div className="card">
      <h3>{title}</h3>
      {entries.length === 0 ? <p className="muted">No data yet.</p> : (
        <ul className="bars">
          {entries.map(([label, n]) => (
            <li key={label}>
              <span className="bar-label">{label.replace("_", " ")}</span>
              <span className="bar-track">
                <span className="bar-fill" style={{ width: `${(n / max) * 100}%` }} />
              </span>
              <span className="bar-value">{n}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function AnalyticsPanel() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [article, setArticle] = useState(null);
  const [note, setNote] = useState("");

  useEffect(() => {
    api.analytics().then(setData).catch((e) => setError(e.message));
  }, []);

  if (error) return <p className="error">{error}</p>;
  if (!data) return <p className="muted">Loading…</p>;

  return (
    <div className="analytics">
      <div className="stats">
        <div className="card stat"><span>Conversations</span><strong>{data.conversations}</strong></div>
        <div className="card stat"><span>Messages</span><strong>{data.messages}</strong></div>
        <div className="card stat">
          <span>Escalation rate</span><strong>{Math.round(data.escalation_rate * 100)}%</strong>
        </div>
      </div>
      <div className="stats">
        <div className="card stat" title="From a ticket opening to the first reply by a person (last 30 days)">
          <span>Average first reply</span><strong>{hours(data.avg_first_reply_hours)}</strong>
        </div>
        <div className="card stat" title="From a ticket opening to it being resolved (last 30 days)">
          <span>Average time to resolve</span><strong>{hours(data.avg_resolve_hours)}</strong>
        </div>
        <div className="card stat" title="Resolved tickets that met their time target (last 30 days)">
          <span>Resolved on time</span><strong>{pct(data.sla_met_rate)}</strong>
        </div>
        <div className="card stat" title="Thumbs up out of all thumbs up and down on replies">
          <span>Satisfaction</span><strong>{pct(data.ratings?.rate)}</strong>
          <small className="muted">
            {data.ratings && data.ratings.up + data.ratings.down > 0
              ? `${data.ratings.up} up · ${data.ratings.down} down`
                + (data.ratings.ai_rate !== null ? ` · AI ${pct(data.ratings.ai_rate)}` : "")
                + (data.ratings.agent_rate !== null ? ` · agents ${pct(data.ratings.agent_rate)}` : "")
              : "No ratings yet"}
          </small>
        </div>
      </div>
      <TicketsPerDay data={data.tickets_per_day} days={data.trend_days || 30} />
      {note && <p className="ok-note">{note}</p>}
      <Unanswered items={data.unanswered || []}
        onWrite={(question) => setArticle({ question, answer: "", module: "service" })} />
      <div className="grid">
        <BarList title="Question topics" data={data.intents} />
        <BarList title="Sentiment" data={data.sentiment} />
        <BarList title="Tickets by status" data={data.tickets} />
        <BarList title="Chat modes" data={data.modes || {}} />
      </div>
      {article && (
        <ArticleDialog article={article} onClose={() => setArticle(null)}
          onSaved={() => { setNote("Help article saved. The AI uses it from now on."); setTimeout(() => setNote(""), 5000); }} />
      )}
    </div>
  );
}
