"""Scheduled tasks: the signed-in user's questions the assistant answers on a schedule."""
from flask import Blueprint, jsonify, request

from ..auth import current_user, issue_conversation_token, user_required
from ..extensions import db
from ..models import Conversation, ScheduledTask
from ..services import scheduler

bp = Blueprint("scheduled", __name__, url_prefix="/api/scheduled")


def _error(message, status=400):
    return jsonify({"error": message}), status


def _mine(task_id):
    task = db.session.get(ScheduledTask, task_id)
    return task if task is not None and task.user_id == current_user().id else None


def _out(task):
    """The task, plus its chat (with a token) once it has run."""
    body = task.to_dict()
    conv = db.session.get(Conversation, task.conversation_id) if task.conversation_id else None
    body["chat"] = ({**conv.to_dict(), "token": issue_conversation_token(conv)}
                    if conv is not None and conv.user_id == task.user_id else None)
    return body


@bp.get("")
@user_required
def list_tasks():
    tasks = (ScheduledTask.query.filter_by(user_id=current_user().id)
             .order_by(ScheduledTask.created_at.desc(), ScheduledTask.id.desc()).all())
    return jsonify([_out(t) for t in tasks])


@bp.post("")
@user_required
def create_task():
    user = current_user()
    if ScheduledTask.query.filter_by(user_id=user.id).count() >= scheduler.max_tasks():
        return _error(f"You can have up to {scheduler.max_tasks()} scheduled tasks. "
                      "Delete one to add another.", 409)
    try:
        fields = scheduler.clean(request.get_json(silent=True) or {})
    except ValueError as exc:
        return _error(str(exc))
    task = ScheduledTask(user_id=user.id, enabled=True, **fields)
    scheduler.reschedule(task)
    if task.next_run_at is None:
        return _error("That time has already passed. Choose a later date or time.")
    db.session.add(task)
    db.session.commit()
    return jsonify(_out(task)), 201


@bp.patch("/<int:task_id>")
@user_required
def update_task(task_id):
    task = _mine(task_id)
    if task is None:
        return _error("Scheduled task not found", 404)
    try:
        fields = scheduler.clean(request.get_json(silent=True) or {}, partial=True, existing=task)
    except ValueError as exc:
        return _error(str(exc))
    for key, value in fields.items():
        setattr(task, key, value)
    scheduler.reschedule(task)
    if task.enabled and task.next_run_at is None:
        db.session.rollback()
        return _error("That time has already passed. Choose a later date or time.")
    db.session.commit()
    return jsonify(_out(task))


@bp.delete("/<int:task_id>")
@user_required
def delete_task(task_id):
    """Delete the task. Its chat (earlier answers) stays."""
    task = _mine(task_id)
    if task is None:
        return _error("Scheduled task not found", 404)
    db.session.delete(task)
    db.session.commit()
    return jsonify({"deleted": task_id})


@bp.post("/<int:task_id>/run")
@user_required
def run_now(task_id):
    """Run the task straight away (its schedule stays as it is)."""
    task = _mine(task_id)
    if task is None:
        return _error("Scheduled task not found", 404)
    scheduler.run_task(task)
    task = db.session.get(ScheduledTask, task_id)
    if task.last_status == "failed":
        return _error(f"The task failed: {task.last_error}", 502)
    return jsonify(_out(task))
