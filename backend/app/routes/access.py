"""Super admins grant and remove other people's access to the Agent tools."""
from flask import Blueprint, jsonify, request

from ..auth import current_user, super_admin_required
from ..extensions import db
from ..models import AccessGrant, User
from .users import _clean_email, _email_problem

bp = Blueprint("access", __name__, url_prefix="/api/access")


def _entry(grant):
    """The grant, plus whether that person has an account and has confirmed its email."""
    user = User.query.filter_by(email=grant.email).first()
    status = ("suspended" if grant.suspended
              else "no_account" if user is None
              else "ready" if user.has_agent_access else "unconfirmed")
    return {**grant.to_dict(), "status": status}


@bp.get("")
@super_admin_required
def list_access():
    grants = AccessGrant.query.order_by(AccessGrant.email).all()
    return jsonify([_entry(g) for g in grants])


@bp.post("")
@super_admin_required
def grant_access():
    email = _clean_email((request.get_json(silent=True) or {}).get("email"))
    problem = _email_problem(email)
    if problem:
        return jsonify({"error": problem}), 400
    grant = AccessGrant.query.filter_by(email=email).first()
    if grant is None:
        grant = AccessGrant(email=email, granted_by=current_user().email)
        db.session.add(grant)
        db.session.commit()
    return jsonify(_entry(grant)), 201


@bp.patch("/<path:email>")
@super_admin_required
def update_access(email):
    """Suspend ({"suspended": true}) or restore ({"suspended": false}) someone's access."""
    grant = AccessGrant.query.filter_by(email=_clean_email(email)).first()
    if grant is None:
        return jsonify({"error": "That email doesn't have access"}), 404
    suspended = (request.get_json(silent=True) or {}).get("suspended")
    if not isinstance(suspended, bool):
        return jsonify({"error": "Send suspended: true or false"}), 400
    grant.suspended = suspended
    db.session.commit()
    return jsonify(_entry(grant))


@bp.delete("/<path:email>")
@super_admin_required
def revoke_access(email):
    grant = AccessGrant.query.filter_by(email=_clean_email(email)).first()
    if grant is None:
        return jsonify({"error": "That email doesn't have access"}), 404
    db.session.delete(grant)
    db.session.commit()
    return "", 204
