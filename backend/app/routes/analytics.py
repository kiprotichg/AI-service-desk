from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, jsonify
from sqlalchemy import func

from ..auth import agent_required
from ..extensions import db
from ..models import Conversation, Message, Ticket
from ..services import sla
from ..services.mailer import email_enabled

TREND_DAYS = 30

bp = Blueprint("analytics", __name__, url_prefix="/api")


def _counts(column, *filters):
    rows = db.session.query(column, func.count()).filter(*filters).group_by(column).all()
    return {key or "unknown": n for key, n in rows}


@bp.get("/analytics")
@agent_required
def analytics():
    total_convs = db.session.query(func.count(Conversation.id)).scalar()
    escalated = db.session.query(func.count(Conversation.id)).filter(
        Conversation.status == "escalated").scalar()
    return jsonify({
        "conversations": total_convs,
        "messages": db.session.query(func.count(Message.id)).scalar(),
        "escalation_rate": round(escalated / total_convs, 3) if total_convs else 0,
        "intents": _counts(Message.intent, Message.role == "user"),
        "sentiment": _counts(Message.sentiment, Message.role == "user"),
        "tickets": _counts(Ticket.status),
        "modes": _counts(func.coalesce(Conversation.mode, "service")),
        **_trends(),
        **_satisfaction(),
    })


def _hours(start, end):
    return (sla.aware(end) - sla.aware(start)).total_seconds() / 3600


def _avg(values):
    return round(sum(values) / len(values), 1) if values else None


def _trends():
    """Tickets per day for the last TREND_DAYS days, response and resolve times, SLA."""
    now = datetime.now(timezone.utc)
    first_day = (now - timedelta(days=TREND_DAYS - 1)).date()
    since = datetime(first_day.year, first_day.month, first_day.day, tzinfo=timezone.utc)
    per_day = {(first_day + timedelta(days=i)).isoformat(): 0 for i in range(TREND_DAYS)}
    recent = Ticket.query.filter(Ticket.created_at >= since).all()
    for t in recent:
        day = sla.aware(t.created_at).date().isoformat()
        if day in per_day:
            per_day[day] += 1
    resolved = [t for t in recent if t.status == "resolved" and t.resolved_at]
    answered = [t for t in recent if t.first_response_at]
    judged = [sla.status(t)["state"] for t in resolved]
    return {
        "tickets_per_day": per_day,
        "avg_first_reply_hours": _avg([_hours(t.created_at, t.first_response_at) for t in answered]),
        "avg_resolve_hours": _avg([_hours(t.created_at, t.resolved_at) for t in resolved]),
        "sla_met_rate": (round(judged.count("met") / len(judged), 3) if judged else None),
        "trend_days": TREND_DAYS,
        "unanswered": _unanswered(),
    }


def _unanswered(limit=15):
    """Questions the AI couldn't settle: what opened a ticket, and answers rated down.
    These show which help articles to write next."""
    items = [{"question": (t.summary or t.subject)[:300], "why": "ticket", "ticket_id": t.id,
              "at": sla.iso(t.created_at)}
             for t in Ticket.query.order_by(Ticket.id.desc()).limit(limit).all()]
    down = (Message.query.filter(Message.rating == "down")
            .order_by(Message.id.desc()).limit(limit).all())
    for m in down:
        asked = (Message.query.filter(Message.conversation_id == m.conversation_id,
                                      Message.role == "user", Message.id < m.id)
                 .order_by(Message.id.desc()).first())
        if asked and asked.content:
            items.append({"question": asked.content[:300], "why": "rated down",
                          "ticket_id": None, "at": sla.iso(m.created_at)})
    items.sort(key=lambda i: i["at"] or "", reverse=True)
    # The same question can open a ticket and be rated down: list it once, as the ticket.
    out, seen = [], {}
    for item in items:
        key = " ".join(item["question"].lower().split())
        if key in seen:
            if item["why"] == "ticket":
                out[seen[key]] = item
            continue
        seen[key] = len(out)
        out.append(item)
    return out[:limit]


def _satisfaction():
    rows = dict(db.session.query(Message.rating, func.count())
                .filter(Message.rating.isnot(None)).group_by(Message.rating).all())
    up, down = rows.get("up", 0), rows.get("down", 0)
    by_who = dict(db.session.query(Message.role, func.count())
                  .filter(Message.rating == "up").group_by(Message.role).all())
    rated_by_who = dict(db.session.query(Message.role, func.count())
                        .filter(Message.rating.isnot(None)).group_by(Message.role).all())
    rate = lambda role: (round(by_who.get(role, 0) / rated_by_who[role], 3)
                         if rated_by_who.get(role) else None)
    return {"ratings": {"up": up, "down": down,
                        "rate": round(up / (up + down), 3) if up + down else None,
                        "ai_rate": rate("assistant"), "agent_rate": rate("agent")}}


@bp.get("/health")
def health():
    cfg = current_app.config
    out = {"status": "ok", "ai_mode": cfg["AI_PROVIDER"] if cfg["AI_ENABLED"] else "offline"}
    # Once the site has an https address, pages opened over http move there (browsers
    # only allow the microphone and location on https).
    url = (cfg.get("APP_URL") or "").strip().rstrip("/")
    if url.lower().startswith("https://"):
        out["secure_url"] = url
    return jsonify(out)


def whatsapp_number(raw):
    """Digits-only international number for wa.me links, or None if it isn't valid.

    "+254 712-345 678" -> "254712345678". International numbers are 8-15 digits
    (E.164); a leading 0 means a local number without the country code, which
    wa.me can't use.
    """
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    if raw and raw.strip().startswith("00"):  # 00 254 ... is the same as +254 ...
        digits = digits[2:]
    if not 8 <= len(digits) <= 15 or digits.startswith("0"):
        return None
    return digits


@bp.get("/config")
def public_config():
    """Settings the page needs before anyone signs in (the help desk contact)."""
    cfg = current_app.config
    raw = cfg.get("HELPDESK_WHATSAPP_NUMBER", "")
    number = whatsapp_number(raw)
    if raw and number is None:
        current_app.logger.warning(
            "HELPDESK_WHATSAPP_NUMBER %r isn't a valid international number "
            "(include the country code, e.g. +254 712 345 678)", raw)
    return jsonify({
        "helpdesk": {
            "name": cfg.get("HELPDESK_NAME") or "ICT Help Desk",
            "whatsapp": number,                   # None = not set up yet
            "hours": cfg.get("HELPDESK_HOURS") or "",
        },
        # Lets the Forgot-password page say where the code went in development.
        "email_enabled": email_enabled(),
        "require_login": bool(cfg.get("REQUIRE_USER_LOGIN")),
    })
