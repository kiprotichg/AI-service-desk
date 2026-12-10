import hashlib
import hmac
import logging
import re
import secrets
from datetime import timedelta, timezone

from flask import Blueprint, current_app, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

from ..auth import current_agent, issue_agent_token, super_admin_required, unauthorized
from ..extensions import db
from ..models import Agent, AgentReset, utcnow
from ..services.mailer import send_email
from .users import password_problem

log = logging.getLogger(__name__)

bp = Blueprint("auth", __name__, url_prefix="/api/auth")

_DUMMY_HASH = generate_password_hash("not-a-real-password")


@bp.post("/login")
def login():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    agent = Agent.query.filter_by(username=username).first() if username else None
    # Same message and similar timing for unknown user vs wrong password,
    # so usernames can't be probed.
    if agent is None:
        check_password_hash(_DUMMY_HASH, password)
        return unauthorized("Invalid username or password")
    if not agent.is_active or not agent.check_password(password):
        return unauthorized("Invalid username or password")
    return jsonify({"token": issue_agent_token(agent), "agent": agent.to_dict()})


@bp.get("/me")
def me():
    """The shared agent login itself (not a user with Agent tools access)."""
    agent = current_agent()
    if agent is None:
        return unauthorized()
    return jsonify(agent.to_dict())


# ------------------------------------------------------------ password reset
# Only a signed-in super admin can reset the agent password: the code goes to the
# agent's email (AGENT_EMAIL), and the super admin changes it from Settings.
AGENT_RESET_REPLY = ("If that agent account has an email address on file, a reset code is on "
                     "its way. It expires in {minutes} minutes. Check your spam folder if it "
                     "doesn't arrive.")
WRONG_CODE = "That code is wrong or has expired. Request a new one."


def _as_utc(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)   # SQLite drops it


def _code_hash(agent_id, code):
    key = current_app.config["SECRET_KEY"].encode()
    return hmac.new(key, f"agent:{agent_id}:{code}".encode(), hashlib.sha256).hexdigest()


def _agent_username(data):
    """The username asked for, else the agent from AGENT_USERNAME."""
    return ((data.get("username") or current_app.config.get("AGENT_USERNAME") or "")
            .strip())


@bp.post("/forgot-password")
@super_admin_required
def forgot_password():
    """Email a 6-digit code to the agent's address. Answers the same for any username."""
    cfg = current_app.config
    username = _agent_username(request.get_json(silent=True) or {})
    if not username:
        return jsonify({"error": "Enter the agent username"}), 400
    reply = {"message": AGENT_RESET_REPLY.format(minutes=cfg["RESET_CODE_MINUTES"])}

    agent = Agent.query.filter_by(username=username, is_active=True).first()
    if agent is None or not agent.email:
        # The page can't say why (that would reveal usernames); the backend log can.
        log.warning("Agent password reset asked for %r, which %s: no email sent.", username,
                    "doesn't exist" if agent is None else "has no email address (set AGENT_EMAIL)")
        return jsonify(reply)
    latest = AgentReset.query.filter_by(agent_id=agent.id).order_by(AgentReset.id.desc()).first()
    if latest and (utcnow() - _as_utc(latest.created_at)).total_seconds() < \
            cfg["RESET_CODE_RESEND_SECONDS"]:
        return jsonify(reply)   # a code was just sent; don't flood the inbox
    AgentReset.query.filter_by(agent_id=agent.id, used=False).update({"used": True})
    code = f"{secrets.randbelow(1_000_000):06d}"
    db.session.add(AgentReset(agent_id=agent.id, code_hash=_code_hash(agent.id, code),
                              expires_at=utcnow() + timedelta(minutes=cfg["RESET_CODE_MINUTES"])))
    db.session.commit()
    send_email(
        agent.email, "Your AI in Ideal agent password reset code",
        f"Hello {agent.username},\n\n"
        f"Your agent password reset code is: {code}\n\n"
        f"It expires in {cfg['RESET_CODE_MINUTES']} minutes. If you didn't ask to reset the "
        f"agent password, you can ignore this email; the password won't change.\n\nAI in Ideal")
    return jsonify(reply)


@bp.post("/reset-password")
@super_admin_required
def reset_password():
    """Set a new agent password with the emailed code; signs the agent in."""
    cfg = current_app.config
    data = request.get_json(silent=True) or {}
    username = _agent_username(data)
    code = re.sub(r"\s", "", str(data.get("code") or ""))
    password = data.get("password") or ""

    agent = Agent.query.filter_by(username=username, is_active=True).first() if username else None
    entry = (AgentReset.query.filter_by(agent_id=agent.id, used=False)
             .order_by(AgentReset.id.desc()).first()) if agent else None
    if entry is None or _as_utc(entry.expires_at) < utcnow() or not re.fullmatch(r"\d{6}", code):
        return jsonify({"error": WRONG_CODE}), 400
    problem = password_problem(password)   # before counting a try
    if problem:
        return jsonify({"error": problem}), 400
    entry.attempts += 1
    if entry.attempts > cfg["RESET_CODE_MAX_ATTEMPTS"]:
        entry.used = True
        db.session.commit()
        return jsonify({"error": "Too many wrong tries. Request a new code."}), 400
    if not hmac.compare_digest(entry.code_hash, _code_hash(agent.id, code)):
        db.session.commit()   # keep the try count
        return jsonify({"error": WRONG_CODE}), 400
    agent.set_password(password)   # also ends other agent sessions (token fingerprint)
    entry.used = True
    db.session.commit()
    return jsonify({"token": issue_agent_token(agent), "agent": agent.to_dict()})
