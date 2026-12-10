"""Plugins: the app's tools, each of which a user can switch off for their account.

Each plugin says whether it's available here (set up on the server, allowed for this
user) and why not, so the Plugins page can explain instead of showing a dead switch.
A user's switched-off plugins are kept in User.disabled_plugins; everything is on
by default.
"""
from flask import current_app

from . import erp, erp_tools

PLUGINS = [
    {"id": "web_search", "name": "Web search",
     "description": "Search the web for up-to-date answers. Turn it on for a message from "
                    "the + menu."},
    {"id": "erp", "name": "ERP data",
     "description": "Live figures from the company's Dynamics NAV ERP in chat: customers, "
                    "service requests, sales and stock."},
    {"id": "documents", "name": "Documents",
     "description": "Download answers as PDF, Word or Excel, ask the assistant for a file, "
                    "and convert uploaded files."},
    {"id": "helpdesk", "name": "WhatsApp help desk",
     "description": "Message the ICT help desk team on WhatsApp from the chat."},
]
PLUGIN_IDS = {p["id"] for p in PLUGINS}

# Shown as "not available yet", with the reason. Google only allows its sign-in on a
# secure https:// address with a domain name.
LATER = [
    {"id": "gmail", "name": "Gmail", "description": "Read and draft emails."},
    {"id": "google_drive", "name": "Google Drive", "description": "Find and read Docs, Sheets "
                                                                  "and Slides."},
    {"id": "google_calendar", "name": "Google Calendar", "description": "See and plan events."},
]
LATER_REASON = ("Needs the site on a secure https:// address with a domain name, and "
                "Google sign-in keys. Ask your administrator.")


def availability(plugin_id, user):
    """(available, reason) for this plugin on this server, for this user."""
    cfg = current_app.config
    if plugin_id == "web_search" and not cfg.get("AI_ENABLED"):
        return False, "The AI is offline on this server, so it can't search the web."
    if plugin_id == "erp":
        if not erp.erp_enabled():
            return False, "The ERP connection isn't set up on this server."
        if not erp_tools.user_may_use(user):
            return False, "Your account isn't approved for ERP data. Ask your administrator."
    if plugin_id == "helpdesk" and not cfg.get("HELPDESK_WHATSAPP_NUMBER"):
        return False, "No help desk WhatsApp number is set up yet."
    return True, ""


def is_on(user, plugin_id):
    """Whether this user has the plugin switched on (no user: everything is on)."""
    return user is None or plugin_id not in user.disabled_plugin_ids


def listing(user):
    out = []
    for p in PLUGINS:
        available, reason = availability(p["id"], user)
        out.append({**p, "available": available, "reason": reason,
                    "enabled": available and is_on(user, p["id"])})
    out += [{**p, "available": False, "reason": LATER_REASON, "enabled": False, "later": True}
            for p in LATER]
    return out
