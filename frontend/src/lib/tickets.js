import { useEffect, useState } from "react";

/** Re-render every `ms` so timers count down on screen. */
export function useNow(ms = 30000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(t);
  }, [ms]);
  return now;
}

/** 135 minutes -> "2 h 15 m"; 3 days -> "3 d 4 h". */
export function span(minutes) {
  const m = Math.max(0, Math.round(minutes));
  if (m < 60) return `${m} m`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h} h${m % 60 ? ` ${m % 60} m` : ""}`;
  return `${Math.floor(h / 24)} d${h % 24 ? ` ${h % 24} h` : ""}`;
}

/** The SLA timer as shown: {text, tone} where tone is ok | soon | late | met | missed | done. */
export function slaLabel(sla, now = Date.now()) {
  if (!sla) return { text: "", tone: "done" };
  const left = (asDate(sla.due_at).getTime() - now) / 60000;
  const target = `Target: resolved within ${sla.hours} h`;
  switch (sla.state) {
    case "met": return { text: "Met target", tone: "met", title: target };
    case "missed": return { text: "Missed target", tone: "missed", title: target };
    case "done": return { text: "Resolved", tone: "done", title: target };
    default:
      if (left <= 0) return { text: `Late by ${span(-left)}`, tone: "late", title: target };
      // Recompute "soon" locally: the list may have been loaded a while ago.
      return { text: `${span(left)} left`, tone: left <= sla.hours * 15 ? "soon" : "ok", title: target };
  }
}

/** Server times are UTC; some come without a zone (SQLite), so add one before reading. */
export const asDate = (iso) => new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);

export const when = (iso) => (iso ? asDate(iso).toLocaleString([], {
  day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "");

export const STATUS_LABEL = { open: "Open", in_progress: "In progress", resolved: "Resolved" };
