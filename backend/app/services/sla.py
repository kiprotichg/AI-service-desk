"""SLA timers for tickets: how long each priority may stay unresolved.

The targets come from SLA_HOURS_HIGH / SLA_HOURS_MEDIUM / SLA_HOURS_LOW (hours from the
ticket being opened until it's resolved). A ticket is "soon" in the last quarter of its
time, "late" once past it, and when resolved it either "met" or "missed" the target.
"""
from datetime import datetime, timedelta, timezone

from flask import current_app

DEFAULT_HOURS = {"high": 4, "medium": 24, "low": 72}


def aware(dt):
    """SQLite gives back naive datetimes; everything here is stored in UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt):
    return aware(dt).isoformat() if dt else None


def hours_for(priority):
    cfg = current_app.config
    key = f"SLA_HOURS_{(priority or 'medium').upper()}"
    try:
        return float(cfg.get(key) or DEFAULT_HOURS.get(priority, 24))
    except (TypeError, ValueError):
        return DEFAULT_HOURS.get(priority, 24)


def due_at(ticket):
    return aware(ticket.created_at) + timedelta(hours=hours_for(ticket.priority))


def status(ticket, now=None):
    """{"due_at", "hours", "state"}: state is ok | soon | late | met | missed | done."""
    now = now or datetime.now(timezone.utc)
    hours = hours_for(ticket.priority)
    due = due_at(ticket)
    if ticket.status == "resolved":
        done = aware(ticket.resolved_at)
        state = "done" if done is None else ("met" if done <= due else "missed")
    elif now > due:
        state = "late"
    elif due - now <= timedelta(hours=hours) / 4:
        state = "soon"
    else:
        state = "ok"
    return {"due_at": due.isoformat(), "hours": hours, "state": state}
