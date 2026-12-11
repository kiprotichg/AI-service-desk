"""Agent tools: Tickets.

List (with search, filters and an Excel export), one ticket with its customer chat and
private notes, assigning, replying to the customer, notes, counts for the sidebar badge,
and an AI-drafted reply.
"""
import io
import logging
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, current_app, jsonify, request, send_file
from sqlalchemy import or_

from ..auth import agent_required, current_staff, current_user
from ..extensions import db
from ..models import AccessGrant, Agent, Conversation, Message, Ticket, TicketNote, User, utcnow
from ..services import ai_service, erp_tools, mailer, sla

log = logging.getLogger(__name__)

bp = Blueprint("tickets", __name__, url_prefix="/api/tickets")

STATUSES = {"open", "in_progress", "resolved"}
PRIORITIES = {"low", "medium", "high"}
MODULES = {"service", "sales"}
MAX_REPLY = 5000
MAX_NOTE = 3000


def _error(msg, code=400):
    return jsonify({"error": msg}), code


def _staff():
    """Every person who can work tickets: [{"key", "name", "email"}], by name."""
    cfg = current_app.config
    emails = set()
    for key in ("ADMIN_EMAILS", "SUPER_ADMIN_EMAILS"):
        emails |= {e.strip().lower() for e in (cfg.get(key) or "").split(",") if "@" in e}
    emails |= {g.email for g in AccessGrant.query.all() if not g.suspended}
    people = []
    if emails:
        for u in User.query.filter(User.email.in_(emails)).all():
            if u.has_agent_access:
                people.append({"key": f"user:{u.id}", "name": u.name, "email": u.email})
    for a in Agent.query.filter_by(is_active=True).all():
        people.append({"key": f"agent:{a.id}", "name": a.username, "email": a.email or ""})
    return sorted(people, key=lambda p: p["name"].lower())


def _parse_day(text):
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def _filtered():
    """The ticket query for the request's filters, or (None, error response)."""
    args = request.args
    query = Ticket.query.outerjoin(Conversation, Ticket.conversation_id == Conversation.id)
    status = args.get("status")
    if status:
        if status not in STATUSES:
            return None, _error(f"status must be one of {sorted(STATUSES)}")
        query = query.filter(Ticket.status == status)
    if args.get("module"):
        if args["module"] not in MODULES:
            return None, _error(f"module must be one of {sorted(MODULES)}")
        query = query.filter(or_(Ticket.module == args["module"], Ticket.module.is_(None))
                             if args["module"] == "service" else Ticket.module == "sales")
    if args.get("priority"):
        if args["priority"] not in PRIORITIES:
            return None, _error(f"priority must be one of {sorted(PRIORITIES)}")
        query = query.filter(Ticket.priority == args["priority"])
    assignee = args.get("assignee")
    if assignee == "me":
        me = current_staff()
        query = query.filter(Ticket.assignee_key == (me["key"] if me else "-"))
    elif assignee == "unassigned":
        query = query.filter(Ticket.assignee_key.is_(None))
    elif assignee:
        query = query.filter(Ticket.assignee_key == assignee)
    start, end = _parse_day(args.get("from")), _parse_day(args.get("to"))
    if start:
        query = query.filter(Ticket.created_at >= datetime(start.year, start.month, start.day,
                                                           tzinfo=timezone.utc))
    if end:
        end = end + timedelta(days=1)
        query = query.filter(Ticket.created_at < datetime(end.year, end.month, end.day,
                                                          tzinfo=timezone.utc))
    q = (args.get("q") or "").strip()
    if q:
        like = f"%{q}%"
        match = [Ticket.subject.ilike(like), Ticket.summary.ilike(like),
                 Ticket.serial_number.ilike(like), Ticket.customer_site.ilike(like),
                 Conversation.customer_name.ilike(like), Ticket.assignee_name.ilike(like)]
        if q.lstrip("#").isdigit():
            match.append(Ticket.id == int(q.lstrip("#")))
        query = query.filter(or_(*match))
    return query.order_by(Ticket.id.desc()), None


@bp.get("")
@agent_required
def list_tickets():
    """Tickets, newest first. Filters: status, module, priority, assignee (me, unassigned
    or a staff key), from / to (YYYY-MM-DD), q (search). format=xlsx downloads them."""
    query, err = _filtered()
    if err:
        return err
    tickets = query.all()
    if request.args.get("format") == "xlsx":
        return _excel(tickets)
    return jsonify([t.to_dict() for t in tickets])


def _excel(tickets):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Tickets"
    head = ["#", "Subject", "Customer", "Module", "Priority", "Status", "Assigned to",
            "Equipment serial", "Customer site", "Created (UTC)", "First reply (UTC)",
            "Resolved (UTC)", "SLA", "Summary"]
    ws.append(head)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E79")
    fmt = lambda dt: sla.aware(dt).strftime("%Y-%m-%d %H:%M") if dt else ""
    for t in tickets:
        d = t.to_dict()
        ws.append([t.id, t.subject, d["customer_name"], d["module"].title(), t.priority,
                   t.status.replace("_", " "), t.assignee_name or "", t.serial_number or "",
                   t.customer_site or "", fmt(t.created_at), fmt(t.first_response_at),
                   fmt(t.resolved_at), d["sla"]["state"], (t.summary or "")[:2000]])
    for col, width in zip("ABCDEFGHIJKLMN", (6, 40, 20, 9, 9, 12, 18, 18, 22, 17, 17, 17, 8, 60)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    name = f"tickets-{utcnow().strftime('%Y-%m-%d')}.xlsx"
    return send_file(out, as_attachment=True, download_name=name, mimetype=(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))


@bp.get("/staff")
@agent_required
def list_staff():
    """People tickets can be assigned to, and which of them is you."""
    me = current_staff()
    return jsonify({"staff": _staff(), "me": me["key"] if me else None})


@bp.get("/counts")
@agent_required
def counts():
    """For the sidebar badge and the quick filters."""
    me = current_staff()
    unresolved = Ticket.query.filter(Ticket.status != "resolved").all()
    return jsonify({
        "open": sum(t.status == "open" for t in unresolved),
        "unassigned": sum(t.assignee_key is None for t in unresolved),
        "mine": sum(bool(me) and t.assignee_key == me["key"] for t in unresolved),
        "late": sum(sla.status(t)["state"] == "late" for t in unresolved),
    })


@bp.get("/<int:ticket_id>")
@agent_required
def get_ticket(ticket_id):
    """The ticket, the customer's whole chat, and the private notes."""
    ticket = db.get_or_404(Ticket, ticket_id)
    conv = db.session.get(Conversation, ticket.conversation_id) if ticket.conversation_id else None
    owner = db.session.get(User, conv.user_id) if conv and conv.user_id else None
    body = ticket.to_dict()
    body["notes"] = [n.to_dict() for n in ticket.notes]
    body["conversation"] = None if conv is None else {
        "id": conv.id, "title": conv.title, "status": conv.status, "mode": conv.mode,
        "customer_name": conv.customer_name,
        "customer_email": owner.email if owner else "",
        "messages": [m.to_dict() for m in conv.messages],
    }
    return jsonify(body)


@bp.patch("/<int:ticket_id>")
@agent_required
def update_ticket(ticket_id):
    ticket = db.get_or_404(Ticket, ticket_id)
    data = request.get_json(silent=True) or {}
    if "status" in data:
        if data["status"] not in STATUSES:
            return _error(f"status must be one of {sorted(STATUSES)}")
        if data["status"] == "resolved" and ticket.status != "resolved":
            ticket.resolved_at = utcnow()
        elif data["status"] != "resolved":
            ticket.resolved_at = None   # reopened: the clock runs again
        ticket.status = data["status"]
    if "priority" in data:
        if data["priority"] not in PRIORITIES:
            return _error(f"priority must be one of {sorted(PRIORITIES)}")
        ticket.priority = data["priority"]
    if "assignee" in data:
        key = data["assignee"]
        if key in (None, ""):
            ticket.assignee_key = ticket.assignee_name = None
        else:
            if key == "me":
                me = current_staff()
                key = me["key"] if me else None
            person = next((p for p in _staff() if p["key"] == key), None)
            if person is None:
                return _error("That person can't work tickets")
            ticket.assignee_key, ticket.assignee_name = person["key"], person["name"]
    # Agents can fill in or correct the equipment details on Service tickets.
    for field, limit in (("serial_number", 100), ("customer_site", 200)):
        if field in data:
            value = data[field]
            if value is not None and not isinstance(value, str):
                return _error(f"{field} must be text")
            value = (value or "").strip()
            if len(value) > limit:
                return _error(f"{field} is longer than {limit} characters")
            setattr(ticket, field, value or None)
    db.session.commit()
    return jsonify(ticket.to_dict())


def _text(data, limit, what):
    text = (data.get("text") or "").strip() if isinstance(data.get("text"), str) else ""
    if not text:
        return None, _error(f"Write the {what} first")
    if len(text) > limit:
        return None, _error(f"The {what} is longer than {limit} characters")
    return text, None


@bp.post("/<int:ticket_id>/reply")
@agent_required
def reply(ticket_id):
    """Answer the customer: the reply appears in their chat, signed with your name, and
    they're emailed if they have an account."""
    ticket = db.get_or_404(Ticket, ticket_id)
    conv = db.session.get(Conversation, ticket.conversation_id) if ticket.conversation_id else None
    if conv is None:
        return _error("This ticket's chat was deleted, so there's no one to reply to", 409)
    text, err = _text(request.get_json(silent=True) or {}, MAX_REPLY, "reply")
    if err:
        return err
    me = current_staff()
    msg = Message(conversation=conv, role="agent", content=text, author=me["name"])
    db.session.add(msg)
    now = utcnow()
    conv.updated_at = now
    if ticket.first_response_at is None:
        ticket.first_response_at = now
    if ticket.status == "open":
        ticket.status = "in_progress"
    if ticket.assignee_key is None:   # whoever answers first owns it
        ticket.assignee_key, ticket.assignee_name = me["key"], me["name"]
    db.session.commit()
    _email_customer(conv, ticket, me["name"], text)
    return jsonify({"message": msg.to_dict(), "ticket": ticket.to_dict()}), 201


def _email_customer(conv, ticket, agent_name, text):
    owner = db.session.get(User, conv.user_id) if conv.user_id else None
    if owner is None or not owner.email:
        return
    url = current_app.config.get("APP_URL") or ""
    body = (f"Hello {owner.name},\n\n{agent_name} from support replied to your request "
            f"\"{ticket.subject}\":\n\n{text}\n\n"
            + (f"Open the chat to reply: {url}\n" if url else
               "Open AI in Ideal and the chat to reply.\n"))
    try:
        mailer.send_email(owner.email, f"Reply to your request: {ticket.subject}"[:150], body)
    except Exception:   # the reply is saved and shown in the chat either way
        log.exception("couldn't email the reply for ticket %s", ticket.id)


@bp.post("/<int:ticket_id>/notes")
@agent_required
def add_note(ticket_id):
    """A private note: agents only, never shown to the customer or sent to the AI as theirs."""
    ticket = db.get_or_404(Ticket, ticket_id)
    text, err = _text(request.get_json(silent=True) or {}, MAX_NOTE, "note")
    if err:
        return err
    me = current_staff()
    note = TicketNote(ticket=ticket, author=me["name"], author_key=me["key"], body=text)
    db.session.add(note)
    db.session.commit()
    return jsonify(note.to_dict()), 201


@bp.delete("/<int:ticket_id>/notes/<int:note_id>")
@agent_required
def delete_note(ticket_id, note_id):
    note = db.get_or_404(TicketNote, note_id)
    me = current_staff()
    if note.ticket_id != ticket_id:
        return _error("Note not found", 404)
    if note.author_key != me["key"]:
        return _error("Only the person who wrote a note can delete it", 403)
    db.session.delete(note)
    db.session.commit()
    return "", 204


DRAFT_TASK = """Draft the reply a support agent will send to the customer in this ticket.
Write it as the agent, to the customer by name, in plain text, ready to send. Answer
their actual problem using the help articles and data you have, give clear next steps,
and don't promise anything (dates, refunds, visits) the conversation doesn't confirm. If
you need a detail from them, ask for it. Don't mention that you are an AI or that this
is a draft, and don't open a new ticket."""


@bp.post("/<int:ticket_id>/draft")
@agent_required
def draft(ticket_id):
    """An AI-written reply for the agent to check, edit and send. Nothing is sent."""
    ticket = db.get_or_404(Ticket, ticket_id)
    conv = db.session.get(Conversation, ticket.conversation_id) if ticket.conversation_id else None
    lines = []
    for m in (conv.messages if conv else [])[-20:]:
        who = {"user": "Customer", "assistant": "AI assistant"}.get(
            m.role, f"Support agent ({m.author or 'staff'})")
        files = f" [sent {len(m.attachments)} file(s)]" if m.attachments and m.role == "user" else ""
        lines.append(f"{who}: {m.content}{files}")
    transcript = "\n\n".join(lines)[-6000:] or (ticket.summary or "")
    notes = "\n".join(f"- {n.body}" for n in ticket.notes[-10:])
    details = [f"Ticket #{ticket.id}: {ticket.subject}",
               f"Customer: {conv.customer_name if conv else 'unknown'}"]
    if ticket.serial_number:
        details.append(f"Equipment serial: {ticket.serial_number}")
    if ticket.customer_site:
        details.append(f"Customer site: {ticket.customer_site}")
    prompt = (f"{DRAFT_TASK}\n\n" + "\n".join(details) + f"\n\nConversation so far:\n{transcript}"
              + (f"\n\nInternal notes from the team (use them, never quote them):\n{notes}"
                 if notes else ""))
    user = current_user()
    erp = (("full" if user.is_admin else "standard")
           if user is not None and erp_tools.user_may_use(user) else False)
    module = ticket.module if ticket.module in MODULES else "service"
    try:
        ai = ai_service.generate_reply([], prompt, mode=module, erp_lookups=erp)
    except Exception:
        log.exception("drafting a reply for ticket %s failed", ticket.id)
        return _error("The AI couldn't draft a reply right now. Please try again.", 503)
    offline = ai.source == "offline"
    return jsonify({"draft": ai.reply, "offline": offline,
                    "notice": ("The AI is offline, so this comes from the help articles. "
                               "Check it carefully.") if offline else ""})
