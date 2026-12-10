"""Scheduled tasks: questions the assistant answers by itself, once or on a repeat.

A background thread in each server process wakes every SCHEDULER_INTERVAL seconds and
runs the tasks that are due. Each task is claimed with a compare-and-set UPDATE on its
next_run_at, so with several server processes a task still runs only once.
Each answer is added to the task's own chat, and emailed if the owner asked for that.
"""
import calendar
import logging
import os
import re
import threading
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import current_app

from ..extensions import db

log = logging.getLogger(__name__)

FREQUENCIES = ("once", "daily", "weekdays", "weekly", "monthly")
MODES = ("service", "sales", "general")
MAX_TASKS_PER_USER = 10
MAX_PROMPT = 2000
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _utc(dt):
    """SQLite gives back naive datetimes; they are UTC."""
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def now():
    return datetime.now(timezone.utc)


def zone(name):
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def _matches(task, day):
    f = task.frequency
    if f == "daily":
        return True
    if f == "weekdays":
        return day.weekday() < 5
    if f == "weekly":
        return day.weekday() == (task.weekday or 0)
    if f == "monthly":
        last = calendar.monthrange(day.year, day.month)[1]
        return day.day == min(task.day_of_month or 1, last)
    return False


def next_run(task, after):
    """The first time after `after` (UTC) the task should run, in UTC; None when no more."""
    tz = zone(task.timezone)
    hour, minute = map(int, task.time_of_day.split(":"))
    at = lambda d: datetime.combine(d, time(hour, minute), tz)
    if task.frequency == "once":
        when = at(date.fromisoformat(task.run_on))
        return when.astimezone(timezone.utc) if when > after else None
    day = after.astimezone(tz).date()
    for _ in range(400):
        if _matches(task, day) and at(day) > after:
            return at(day).astimezone(timezone.utc)
        day += timedelta(days=1)
    return None


def clean(data, partial=False, existing=None):
    """Check a task sent by the page. Returns the fields to save; raises ValueError."""
    out = {}
    if not partial or "title" in data:
        title = " ".join(str(data.get("title") or "").split())[:80]
        if not title:
            raise ValueError("Give the task a name")
        out["title"] = title
    if not partial or "prompt" in data:
        prompt = str(data.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("Write what the assistant should do")
        if len(prompt) > MAX_PROMPT:
            raise ValueError(f"Keep the instructions under {MAX_PROMPT} characters")
        out["prompt"] = prompt
    if not partial or "mode" in data:
        mode = data.get("mode") or "general"
        if mode not in MODES:
            raise ValueError("mode must be service, sales or general")
        out["mode"] = mode
    if not partial or "timezone" in data:
        name = str(data.get("timezone") or "UTC")[:64]
        out["timezone"] = name if zone(name) is not timezone.utc or name == "UTC" else "UTC"
    for flag in ("web_search", "email_me", "enabled"):
        if flag in data:
            if not isinstance(data[flag], bool):
                raise ValueError(f"{flag} must be true or false")
            out[flag] = data[flag]

    schedule_keys = ("frequency", "time", "weekday", "day_of_month", "run_on")
    if not partial or any(k in data for k in schedule_keys):
        merged = {"frequency": getattr(existing, "frequency", None),
                  "time": getattr(existing, "time_of_day", None),
                  "weekday": getattr(existing, "weekday", None),
                  "day_of_month": getattr(existing, "day_of_month", None),
                  "run_on": getattr(existing, "run_on", None)}
        merged.update({k: data[k] for k in schedule_keys if k in data})
        freq = merged["frequency"]
        if freq not in FREQUENCIES:
            raise ValueError("Choose how often: once, daily, weekdays, weekly or monthly")
        if not _TIME.match(str(merged["time"] or "")):
            raise ValueError("Choose a time like 08:00")
        out.update(frequency=freq, time_of_day=merged["time"], weekday=None, day_of_month=None,
                   run_on=None)
        if freq == "weekly":
            wd = merged["weekday"]
            if not isinstance(wd, int) or isinstance(wd, bool) or not 0 <= wd <= 6:
                raise ValueError("Choose a day of the week")
            out["weekday"] = wd
        if freq == "monthly":
            dm = merged["day_of_month"]
            if not isinstance(dm, int) or isinstance(dm, bool) or not 1 <= dm <= 31:
                raise ValueError("Choose a day of the month (1-31)")
            out["day_of_month"] = dm
        if freq == "once":
            try:
                date.fromisoformat(str(merged["run_on"]))
            except ValueError:
                raise ValueError("Choose the date to run it") from None
            out["run_on"] = str(merged["run_on"])
    return out


def reschedule(task, after=None):
    """Work out next_run_at from the schedule (None when paused or a past one-off)."""
    task.next_run_at = next_run(task, after or now()) if task.enabled else None


# ---------------------------------------------------------------------- running
def run_task(task):
    """Ask the assistant the task's question in its chat. Returns the assistant message."""
    from ..models import Conversation, Message, User
    from ..routes import chat as chat_routes
    from . import mailer

    task_id = task.id
    user = db.session.get(User, task.user_id)
    conv = db.session.get(Conversation, task.conversation_id) if task.conversation_id else None
    if conv is None or conv.user_id != task.user_id:
        conv = Conversation(user_id=task.user_id, customer_name=(user.name if user else "Guest"),
                            title=task.title[:120], mode=task.mode)
        db.session.add(conv)
        db.session.flush()
        task.conversation_id = conv.id
    user_msg = Message(conversation=conv, role="user", content=task.prompt)
    db.session.add(user_msg)
    db.session.flush()
    try:
        _ai, bot_msg, _ticket = chat_routes._answer(conv, user_msg, [], task.mode,
                                                    web_search=bool(task.web_search))
        task.last_status, task.last_error = "ok", None
    except Exception as exc:   # record it on the task; the next run tries again
        db.session.rollback()
        log.exception("scheduled task %s failed", task_id)
        from ..models import ScheduledTask
        task = db.session.get(ScheduledTask, task_id)
        task.last_status, task.last_error = "failed", str(exc)[:300] or "Something went wrong"
        task.last_run_at = now()
        db.session.commit()
        return None
    task.last_run_at = now()
    db.session.commit()
    if task.email_me and user and user.email and mailer.email_enabled():
        mailer.send_email(user.email, f"Scheduled: {task.title}",
                          f"{bot_msg.content}\n\n(Your scheduled task “{task.title}” in AI in "
                          "Ideal. The answer is also saved in its chat.)")
    return bot_msg


def due_tasks(at):
    from ..models import ScheduledTask
    return (ScheduledTask.query.filter(ScheduledTask.enabled.is_(True),
                                       ScheduledTask.next_run_at.isnot(None),
                                       ScheduledTask.next_run_at <= at)
            .order_by(ScheduledTask.next_run_at).limit(50).all())


def run_due(at=None):
    """Run every task that is due. Returns how many ran here."""
    from ..models import ScheduledTask
    at = at or now()
    ran = 0
    for task in due_tasks(at):
        old = task.next_run_at
        new = next_run(task, max(at, _utc(old)))
        changes = {"next_run_at": new}
        if new is None:
            changes["enabled"] = False      # a one-off that has now run
        claimed = (ScheduledTask.query
                   .filter(ScheduledTask.id == task.id, ScheduledTask.next_run_at == old)
                   .update(changes, synchronize_session=False))
        db.session.commit()
        if claimed != 1:
            continue                        # another server process took it
        task = db.session.get(ScheduledTask, task.id)
        db.session.refresh(task)
        run_task(task)
        ran += 1
    return ran


def start(app):
    """Start the background runner (once per process; not in tests or the reloader's parent)."""
    if not app.config.get("SCHEDULER_ENABLED", True) or app.config.get("TESTING"):
        return
    if app.debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return   # the debug reloader's watcher process; the child runs the app
    interval = max(15, int(app.config.get("SCHEDULER_INTERVAL", 60)))

    def loop():
        while True:
            _time.sleep(interval)
            try:
                with app.app_context():
                    run_due()
            except Exception:
                log.exception("scheduled task runner failed")
            finally:
                with app.app_context():
                    db.session.remove()

    threading.Thread(target=loop, name="scheduled-tasks", daemon=True).start()
    log.info("Scheduled tasks: checking every %s seconds", interval)


def max_tasks():
    return current_app.config.get("MAX_SCHEDULED_TASKS", MAX_TASKS_PER_USER)
