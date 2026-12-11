import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client.js";
import { STATUS_LABEL, slaLabel, useNow, when } from "../lib/tickets.js";
import { DownloadIcon, SearchIcon } from "./Icons.jsx";
import TicketDetail from "./TicketDetail.jsx";

// Quick views along the top; the selects below narrow them further.
const VIEWS = [
  { id: "active", label: "Not resolved" },
  { id: "mine", label: "Mine" },
  { id: "unassigned", label: "Unassigned" },
  { id: "late", label: "Late" },
  { id: "all", label: "All" },
];
const EMPTY = { status: "", module: "", priority: "", assignee: "", q: "", from: "", to: "" };

/** The server filters for a view plus the selects. "Late" is filtered here (it moves with time). */
function serverFilters(view, f) {
  const out = { ...f };
  if (view === "mine") out.assignee = "me";
  if (view === "unassigned") out.assignee = "unassigned";
  return out;
}

export default function TicketsPanel({ onCountsChanged }) {
  const [tickets, setTickets] = useState([]);
  const [view, setView] = useState("active");
  const [filters, setFilters] = useState(EMPTY);
  const [search, setSearch] = useState("");
  const [counts, setCounts] = useState(null);
  const [staff, setStaff] = useState({ staff: [], me: null });
  const [openId, setOpenId] = useState(null);
  const [loading, setLoading] = useState(true);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState("");
  const now = useNow();

  const refreshCounts = useCallback(() => {
    api.ticketCounts().then((c) => { setCounts(c); onCountsChanged?.(c); }).catch(() => {});
  }, [onCountsChanged]);

  const load = useCallback(() => {
    setLoading(true);
    api.listTickets(serverFilters(view, filters))
      .then((t) => { setTickets(t); setError(""); })
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
    refreshCounts();
  }, [view, filters, refreshCounts]);

  useEffect(load, [load]);
  useEffect(() => { api.ticketStaff().then(setStaff).catch(() => {}); }, []);

  // Search as you type, after a short pause.
  useEffect(() => {
    const t = setTimeout(() => setFilters((f) => (f.q === search.trim() ? f : { ...f, q: search.trim() })), 350);
    return () => clearTimeout(t);
  }, [search]);

  const set = (key) => (e) => setFilters((f) => ({ ...f, [key]: e.target.value }));
  const changed = (updated) => {
    setTickets((ts) => ts.map((t) => (t.id === updated.id ? { ...t, ...updated } : t)));
    refreshCounts();
  };

  async function update(id, changes) {
    try {
      changed(await api.updateTicket(id, changes));
      setError("");
    } catch (e) {
      setError(e.message);
    }
  }

  async function exportExcel() {
    setExporting(true);
    try {
      await api.exportTickets(serverFilters(view, filters));
    } catch (e) {
      setError(e.message);
    } finally {
      setExporting(false);
    }
  }

  if (openId) {
    return (
      <TicketDetail ticketId={openId} staff={staff.staff} me={staff.me} onChanged={changed}
        onBack={() => { setOpenId(null); load(); }} />
    );
  }

  let shown = tickets;
  if (view === "active") shown = shown.filter((t) => t.status !== "resolved");
  if (view === "late") shown = shown.filter((t) => slaLabel(t.sla, now).tone === "late");
  if (view === "mine" || view === "unassigned") shown = shown.filter((t) => t.status !== "resolved");
  const countFor = { mine: counts?.mine, unassigned: counts?.unassigned, late: counts?.late };
  const filtered = Object.values(filters).some(Boolean);

  return (
    <section className="card tickets">
      <div className="panel-head">
        <h2>Support tickets</h2>
        <div className="row">
          <button className="ghost" onClick={exportExcel} disabled={exporting}
            title="Download the tickets shown, with every filter applied, as an Excel file">
            <DownloadIcon width={15} height={15} /> {exporting ? "Exporting…" : "Export to Excel"}
          </button>
          <button className="ghost" onClick={load}>Refresh</button>
        </div>
      </div>

      <div className="ticket-views" role="tablist" aria-label="Ticket views">
        {VIEWS.map((v) => (
          <button key={v.id} role="tab" aria-selected={view === v.id}
            className={`chip ${view === v.id ? "active" : ""} ${v.id === "late" && counts?.late ? "chip-late" : ""}`}
            onClick={() => setView(v.id)}>
            {v.label}{countFor[v.id] ? <span className="chip-count">{countFor[v.id]}</span> : null}
          </button>
        ))}
      </div>

      <div className="ticket-filters">
        <label className="ticket-search">
          <SearchIcon width={16} height={16} />
          <input type="search" value={search} onChange={(e) => setSearch(e.target.value)}
            placeholder="Search subject, customer, serial, site or #number" aria-label="Search tickets" />
        </label>
        <select value={filters.status} onChange={set("status")} aria-label="Status">
          <option value="">Any status</option>
          {Object.entries(STATUS_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <select value={filters.module} onChange={set("module")} aria-label="Module">
          <option value="">Service and Sales</option>
          <option value="service">Service</option>
          <option value="sales">Sales</option>
        </select>
        <select value={filters.priority} onChange={set("priority")} aria-label="Priority">
          <option value="">Any priority</option>
          <option value="high">High</option>
          <option value="medium">Medium</option>
          <option value="low">Low</option>
        </select>
        {(view === "active" || view === "all" || view === "late") && (
          <select value={filters.assignee} onChange={set("assignee")} aria-label="Assigned to">
            <option value="">Anyone</option>
            {staff.staff.map((p) => <option key={p.key} value={p.key}>{p.name}</option>)}
          </select>
        )}
        <label className="date-filter">From
          <input type="date" value={filters.from} onChange={set("from")} /></label>
        <label className="date-filter">To
          <input type="date" value={filters.to} onChange={set("to")} /></label>
        {filtered && (
          <button className="link-btn" onClick={() => { setFilters(EMPTY); setSearch(""); }}>Clear filters</button>
        )}
      </div>

      {error && <p className="error">{error}</p>}
      {loading && tickets.length === 0 ? <p className="muted">Loading…</p> : shown.length === 0 ? (
        <p className="muted">{filtered || view !== "all" ? "No tickets match." : "No tickets yet. Escalated chats show up here."}</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>#</th><th>Subject</th><th>Module</th><th>Priority</th><th>Status</th>
                <th>Assigned to</th><th>Time left</th><th>Created</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((t) => {
                const timer = slaLabel(t.sla, now);
                return (
                  <tr key={t.id}>
                    <td>{t.id}</td>
                    <td className="ticket-subject">
                      <button className="subject-link" onClick={() => setOpenId(t.id)} title={t.summary}>
                        {t.subject}
                      </button>
                      <span className="muted">{t.customer_name || "Guest"}</span>
                    </td>
                    <td><span className={`module-tag module-${t.module}`}>
                      {t.module === "sales" ? "Sales" : "Service"}</span></td>
                    <td>
                      <select value={t.priority} className={`prio-${t.priority}`}
                        onChange={(e) => update(t.id, { priority: e.target.value })}
                        aria-label={`Priority for ticket ${t.id}`}>
                        <option value="low">low</option>
                        <option value="medium">medium</option>
                        <option value="high">high</option>
                      </select>
                    </td>
                    <td>
                      <select value={t.status} onChange={(e) => update(t.id, { status: e.target.value })}
                        aria-label={`Status for ticket ${t.id}`}>
                        <option value="open">open</option>
                        <option value="in_progress">in progress</option>
                        <option value="resolved">resolved</option>
                      </select>
                    </td>
                    <td>
                      {t.assignee ? t.assignee.name : (
                        staff.me ? <button className="link-btn" onClick={() => update(t.id, { assignee: "me" })}>
                          Assign to me</button> : <span className="muted">Nobody</span>
                      )}
                    </td>
                    <td><span className={`sla-chip sla-${timer.tone}`} title={timer.title}>{timer.text}</span></td>
                    <td className="nowrap">{when(t.created_at)}</td>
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
