"""Scheduled tasks: when they run, the API, and that the runner runs each one once."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.models import Message, ScheduledTask
from app.services import scheduler

PW = "Secret123"
UTC = timezone.utc


@pytest.fixture
def app(tmp_path):
    app = create_app(TestConfig)
    app.config["UPLOAD_FOLDER"] = str(tmp_path / "uploads")
    yield app
    with app.app_context():
        db.drop_all()


@pytest.fixture
def client(app):
    with app.test_client() as c:
        yield c


def register(client, email="jane@example.com"):
    res = client.post("/api/users/register", json={"name": "Jane", "email": email, "password": PW})
    return {"X-User-Token": res.get_json()["token"]}


def task(**kw):
    base = dict(frequency="daily", time_of_day="08:00", weekday=None, day_of_month=None,
                run_on=None, timezone="Africa/Nairobi")
    return SimpleNamespace(**{**base, **kw})


# ------------------------------------------------------------------ timing
def test_next_run_in_the_tasks_time_zone():
    # 10 Dec 2026 (a Thursday) 06:00 UTC = 09:00 in Nairobi: today's 08:00 has passed.
    at = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)
    assert scheduler.next_run(task(), at) == datetime(2026, 12, 11, 5, 0, tzinfo=UTC)
    assert scheduler.next_run(task(time_of_day="10:00"), at) == datetime(2026, 12, 10, 7, 0, tzinfo=UTC)
    # Weekdays skip the weekend: Friday, then Monday.
    fri = datetime(2026, 12, 11, 6, 0, tzinfo=UTC)
    assert scheduler.next_run(task(frequency="weekdays"), fri).day == 14
    assert scheduler.next_run(task(frequency="weekly", weekday=0), at).day == 14   # Monday
    # Monthly on the 31st runs on the last day of short months.
    feb = datetime(2027, 2, 1, tzinfo=UTC)
    assert scheduler.next_run(task(frequency="monthly", day_of_month=31), feb).day == 28
    # One-off: once in the future, then never.
    once = task(frequency="once", run_on="2026-12-24")
    assert scheduler.next_run(once, at) == datetime(2026, 12, 24, 5, 0, tzinfo=UTC)
    assert scheduler.next_run(once, datetime(2026, 12, 25, tzinfo=UTC)) is None


def test_bad_tasks_are_refused():
    good = {"title": "Open requests", "prompt": "List open service requests", "frequency": "daily",
            "time": "08:00", "timezone": "Africa/Nairobi"}
    assert scheduler.clean(good)["time_of_day"] == "08:00"
    for change, message in [({"title": " "}, "name"), ({"prompt": ""}, "should do"),
                            ({"time": "25:00"}, "time"), ({"frequency": "hourly"}, "how often"),
                            ({"frequency": "weekly"}, "day of the week"),
                            ({"frequency": "monthly", "day_of_month": 0}, "day of the month"),
                            ({"frequency": "once"}, "date"), ({"mode": "x"}, "mode")]:
        with pytest.raises(ValueError, match=message):
            scheduler.clean({**good, **change})
    assert scheduler.clean({**good, "timezone": "Not/AZone"})["timezone"] == "UTC"


# --------------------------------------------------------------------- API
NEW = {"title": "Morning summary", "prompt": "Summarise open service requests",
       "mode": "service", "frequency": "weekdays", "time": "08:00", "timezone": "Africa/Nairobi"}


def test_create_list_pause_edit_delete(client):
    jane, bob = register(client), register(client, "bob@example.com")
    res = client.post("/api/scheduled", json=NEW, headers=jane)
    assert res.status_code == 201
    t = res.get_json()
    assert t["enabled"] and t["next_run_at"] and t["chat"] is None
    assert [x["id"] for x in client.get("/api/scheduled", headers=jane).get_json()] == [t["id"]]
    assert client.get("/api/scheduled", headers=bob).get_json() == []
    assert client.patch(f"/api/scheduled/{t['id']}", json={"enabled": False},
                        headers=bob).status_code == 404

    paused = client.patch(f"/api/scheduled/{t['id']}", json={"enabled": False}, headers=jane).get_json()
    assert not paused["enabled"] and paused["next_run_at"] is None
    moved = client.patch(f"/api/scheduled/{t['id']}", json={"enabled": True, "frequency": "weekly",
                                                             "weekday": 2}, headers=jane).get_json()
    assert moved["frequency"] == "weekly" and moved["weekday"] == 2 and moved["next_run_at"]
    assert client.patch(f"/api/scheduled/{t['id']}", json={"time": "9am"}, headers=jane).status_code == 400

    past = {**NEW, "frequency": "once", "run_on": "2020-01-01"}
    assert client.post("/api/scheduled", json=past, headers=jane).status_code == 400
    assert client.delete(f"/api/scheduled/{t['id']}", headers=bob).status_code == 404
    assert client.delete(f"/api/scheduled/{t['id']}", headers=jane).status_code == 200
    assert client.get("/api/scheduled", headers=jane).get_json() == []
    assert client.get("/api/scheduled").status_code == 401


def test_task_limit(client, app):
    app.config["MAX_SCHEDULED_TASKS"] = 2
    jane = register(client)
    for _ in range(2):
        assert client.post("/api/scheduled", json=NEW, headers=jane).status_code == 201
    assert client.post("/api/scheduled", json=NEW, headers=jane).status_code == 409


def test_run_now_answers_in_the_tasks_chat(client):
    jane = register(client)
    t = client.post("/api/scheduled", json=NEW, headers=jane).get_json()
    first = client.post(f"/api/scheduled/{t['id']}/run", headers=jane).get_json()
    assert first["last_status"] == "ok" and first["chat"]["title"] == "Morning summary"
    second = client.post(f"/api/scheduled/{t['id']}/run", headers=jane).get_json()
    assert second["chat"]["id"] == first["chat"]["id"]           # same chat every time
    chats = client.get("/api/users/me/conversations", headers=jane).get_json()
    assert [c["id"] for c in chats] == [first["chat"]["id"]]     # shows in the sidebar
    chat = client.get(f"/api/conversations/{first['chat']['id']}",
                      headers={"X-Conversation-Token": first["chat"]["token"]}).get_json()
    roles = [m["role"] for m in chat["messages"]]
    assert roles == ["user", "assistant", "user", "assistant"]
    assert chat["messages"][0]["content"] == NEW["prompt"]


# ------------------------------------------------------------------ runner
def test_runner_runs_due_tasks_once_and_moves_them_on(client, app):
    jane = register(client)
    daily = client.post("/api/scheduled", json=NEW, headers=jane).get_json()
    once = client.post("/api/scheduled", json={**NEW, "title": "Once", "frequency": "once",
                                               "run_on": "2099-01-01"}, headers=jane).get_json()
    with app.app_context():
        due = datetime(2100, 1, 1, tzinfo=UTC)
        assert scheduler.run_due(due) == 2
        assert scheduler.run_due(due) == 0                       # nothing due twice
        d = db.session.get(ScheduledTask, daily["id"])
        o = db.session.get(ScheduledTask, once["id"])
        assert scheduler._utc(d.next_run_at) > due and d.last_status == "ok"
        assert o.next_run_at is None and not o.enabled           # a one-off is done
        assert Message.query.filter_by(role="assistant").count() == 2


def test_a_claimed_task_is_not_run_by_a_second_process(client, app, monkeypatch):
    jane = register(client)
    t = client.post("/api/scheduled", json=NEW, headers=jane).get_json()
    with app.app_context():
        due = datetime(2100, 1, 1, tzinfo=UTC)
        seen = scheduler.due_tasks(due)                 # this process reads the due task...
        assert [x.id for x in seen] == [t["id"]]
        db.session.expunge(seen[0])                     # (its own copy, as in another process)
        assert scheduler.run_due(due) == 1              # ...but another process runs it first
        monkeypatch.setattr(scheduler, "due_tasks", lambda at: seen)
        monkeypatch.setattr(scheduler, "run_task", lambda task: pytest.fail("ran twice"))
        assert scheduler.run_due(due) == 0              # the claim fails, so it's skipped


def test_a_failing_task_is_recorded(client, app, monkeypatch):
    jane = register(client)
    t = client.post("/api/scheduled", json=NEW, headers=jane).get_json()
    from app.routes import chat as chat_routes

    def boom(*a, **k):
        raise RuntimeError("AI is down")
    monkeypatch.setattr(chat_routes, "_answer", boom)
    res = client.post(f"/api/scheduled/{t['id']}/run", headers=jane)
    assert res.status_code == 502 and "AI is down" in res.get_json()["error"]
    again = client.get("/api/scheduled", headers=jane).get_json()[0]
    assert again["last_status"] == "failed" and again["enabled"]
