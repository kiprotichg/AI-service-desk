"""Search your chats, the Library of every file in them, and your Plugins."""
from flask import Blueprint, jsonify, request
from sqlalchemy import func, or_

from ..auth import current_user, user_required
from ..extensions import db
from ..models import Attachment, Conversation, Message
from ..services import plugins

bp = Blueprint("library", __name__, url_prefix="/api")

SEARCH_LIMIT = 30
SNIPPET = 140


def _my_chats():
    """The signed-in user's saved chats (temporary chats are left out)."""
    return Conversation.query.filter(
        Conversation.user_id == current_user().id,
        or_(Conversation.temporary.is_(None), Conversation.temporary.is_(False)))


def _snippet(text, query):
    """About SNIPPET characters of text around the first match."""
    text = " ".join((text or "").split())
    at = text.lower().find(query.lower())
    if at < 0 or len(text) <= SNIPPET:
        return text[:SNIPPET]
    start = max(0, at - 40)
    return ("…" if start else "") + text[start:start + SNIPPET].strip() + "…"


# ------------------------------------------------------------------- search
@bp.get("/users/me/search")
@user_required
def search():
    """Chats whose title or messages contain ?q=, newest first, with where it matched."""
    query = (request.args.get("q") or "").strip()[:100]
    if len(query) < 2:
        return jsonify([])
    like = f"%{query.lower()}%"
    chats = _my_chats().subquery()
    hits = (db.session.query(Message.conversation_id, Message.content)
            .join(chats, chats.c.id == Message.conversation_id)
            .filter(func.lower(Message.content).like(like))
            .order_by(Message.id.desc()).limit(500).all())
    first_hit = {}
    for conv_id, content in hits:
        first_hit.setdefault(conv_id, content)
    titled = {c.id for c in _my_chats().filter(func.lower(Conversation.title).like(like))}
    ids = set(first_hit) | titled
    if not ids:
        return jsonify([])
    convs = (_my_chats().filter(Conversation.id.in_(ids))
             .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
             .limit(SEARCH_LIMIT).all())
    return jsonify([{"id": c.id, "title": c.title or "New chat",
                     "updated_at": c.updated_at.isoformat() if c.updated_at else None,
                     "snippet": _snippet(first_hit.get(c.id, ""), query)}
                    for c in convs])


# ------------------------------------------------------------------ library
_DOCUMENT_TYPES = ("application/", "text/")


@bp.get("/users/me/files")
@user_required
def my_files():
    """Every file in the user's chats, newest first: their uploads and files the assistant
    made. ?kind=images | documents | created, and ?q= to filter by name."""
    kind = request.args.get("kind", "all")
    query = (request.args.get("q") or "").strip().lower()[:100]
    chats = _my_chats().subquery()
    rows = (db.session.query(Attachment, Message.role, chats.c.id, chats.c.title)
            .join(Message, Message.id == Attachment.message_id)
            .join(chats, chats.c.id == Message.conversation_id))
    if kind == "images":
        rows = rows.filter(Attachment.mime_type.like("image/%"))
    elif kind == "documents":
        rows = rows.filter(or_(*[Attachment.mime_type.like(f"{t}%") for t in _DOCUMENT_TYPES]))
    elif kind == "created":
        rows = rows.filter(Message.role == "assistant")
    if query:
        rows = rows.filter(func.lower(Attachment.filename).like(f"%{query}%"))
    rows = rows.order_by(Attachment.id.desc()).limit(500).all()
    return jsonify([{**att.to_dict(),
                     "created_at": att.created_at.isoformat() if att.created_at else None,
                     "source": "created" if role == "assistant" else "uploaded",
                     "conversation_id": conv_id, "conversation_title": title or "New chat"}
                    for att, role, conv_id, title in rows])


# ------------------------------------------------------------------ plugins
@bp.get("/plugins")
@user_required
def list_plugins():
    return jsonify(plugins.listing(current_user()))


@bp.patch("/plugins/<plugin_id>")
@user_required
def switch_plugin(plugin_id):
    """Switch a plugin on or off for your account: {"enabled": true | false}."""
    if plugin_id not in plugins.PLUGIN_IDS:
        return jsonify({"error": "There's no such plugin"}), 404
    enabled = (request.get_json(silent=True) or {}).get("enabled")
    if not isinstance(enabled, bool):
        return jsonify({"error": "Send enabled: true or false"}), 400
    user = current_user()
    available, reason = plugins.availability(plugin_id, user)
    if enabled and not available:
        return jsonify({"error": reason}), 409
    user.set_plugin(plugin_id, enabled)
    db.session.commit()
    return jsonify({"plugins": plugins.listing(user), "user": user.to_dict()})
