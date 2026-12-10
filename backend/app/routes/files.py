import os

import io

from flask import Blueprint, jsonify, request, send_file

from ..auth import has_conversation_access, has_staff_access, owns_conversation, unauthorized
from ..extensions import db
from ..models import Attachment
from ..services import attachments, documents

bp = Blueprint("files", __name__, url_prefix="/api/attachments")


def _may_open(att):
    """The chat's token, its signed-in owner (from the Library), or an agent."""
    conv_id = att.message.conversation_id
    return (has_conversation_access(conv_id) or owns_conversation(att.message.conversation)
            or has_staff_access())


@bp.get("/<int:attachment_id>")
def download(attachment_id):
    """Serve an uploaded file to the chat's customer or to an agent."""
    att = db.get_or_404(Attachment, attachment_id)
    if not _may_open(att):
        return unauthorized()
    path = attachments.path_of(att)
    if not os.path.exists(path):
        return {"error": "File is no longer available"}, 404
    resp = send_file(path, mimetype=att.mime_type, download_name=att.filename,
                     as_attachment=att.kind != "image", max_age=0)
    # Never let the browser reinterpret an upload as HTML or script.
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@bp.get("/<int:attachment_id>/convert")
def convert(attachment_id):
    """Download an uploaded file in another format: ?format=pdf, docx, xlsx, md or txt."""
    att = db.get_or_404(Attachment, attachment_id)
    if not _may_open(att):
        return unauthorized()
    path = attachments.path_of(att)
    if not os.path.exists(path):
        return {"error": "File is no longer available"}, 404
    with open(path, "rb") as fh:
        data = fh.read()
    try:
        doc = documents.convert_upload(att.filename, att.mime_type, data,
                                       request.args.get("format", ""))
    except documents.DocumentError as exc:
        return jsonify({"error": str(exc)}), 400
    resp = send_file(io.BytesIO(doc.data), mimetype=doc.mime_type, as_attachment=True,
                     download_name=doc.filename, max_age=0)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp
