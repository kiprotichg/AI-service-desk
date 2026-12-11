"""Email the team when a high-priority ticket opens."""
import logging

from flask import current_app

from . import mailer

log = logging.getLogger(__name__)


def recipients():
    cfg = current_app.config
    raw = cfg.get("TICKET_ALERT_EMAILS") or ",".join(
        filter(None, (cfg.get("ADMIN_EMAILS"), cfg.get("SUPER_ADMIN_EMAILS"))))
    seen, out = set(), []
    for e in raw.split(","):
        e = e.strip().lower()
        if "@" in e and e not in seen:
            seen.add(e)
            out.append(e)
    return out


def new_ticket(ticket, conv):
    """High priority only, so the team isn't flooded. Never stops the chat answering."""
    if ticket.priority != "high":
        return
    to = recipients()
    if not to:
        return
    url = current_app.config.get("APP_URL") or ""
    module = "Sales" if ticket.module == "sales" else "Service"
    body = (f"A high-priority {module} ticket was opened.\n\n"
            f"Ticket #{ticket.id}: {ticket.subject}\n"
            f"Customer: {conv.customer_name or 'Guest'}\n\n"
            f"What they said:\n{(ticket.summary or '')[:1500]}\n\n"
            + (f"Open Tickets: {url}\n" if url else "Open AI in Ideal, then Tickets.\n"))
    try:
        mailer.send_email(", ".join(to), f"High-priority ticket #{ticket.id}: {ticket.subject}"[:150],
                          body)
    except Exception:
        log.exception("couldn't send the alert for ticket %s", ticket.id)
