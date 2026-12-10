"""Agent password reset: a 6-digit code emailed to the agent's address. Only a
signed-in super admin can ask for one or use it (Settings > Agent login password)."""
import re

import pytest
from sqlalchemy import text

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.models import Agent


class AgentConfig(TestConfig):
    AGENT_USERNAME = "admin"
    AGENT_PASSWORD = "Original123"
    AGENT_EMAIL = "Helpdesk@Example.com"
    SUPER_ADMIN_EMAILS = "boss@example.com"


@pytest.fixture
def app():
    app = create_app(AgentConfig)
    yield app
    with app.app_context():
        db.drop_all()


def _user_token(client, email):
    res = client.post("/api/users/register",
                      json={"name": "X", "email": email, "password": "Secret123"})
    return res.get_json()["token"]


@pytest.fixture
def client(app):
    """Signed in as the super admin for every request."""
    with app.test_client() as c:
        c.environ_base["HTTP_X_USER_TOKEN"] = _user_token(c, "boss@example.com")
        yield c


def test_only_a_super_admin_can_reset(app, outbox):
    with app.test_client() as c:
        for path in ("/api/auth/forgot-password", "/api/auth/reset-password"):
            assert c.post(path, json={"username": "admin"}).status_code == 401
        jane = {"X-User-Token": _user_token(c, "jane@example.com")}
        for path in ("/api/auth/forgot-password", "/api/auth/reset-password"):
            assert c.post(path, json={"username": "admin"}, headers=jane).status_code == 403
    assert outbox == []


def test_username_defaults_to_the_configured_agent(client, outbox):
    assert client.post("/api/auth/forgot-password", json={}).status_code == 200
    done = client.post("/api/auth/reset-password", json={"code": _code(outbox[0]), "password": "Brandnew456"})
    assert done.status_code == 200 and _login(client, "Brandnew456").status_code == 200


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr("app.routes.auth.send_email",
                        lambda to, subject, body: sent.append({"to": to, "subject": subject, "body": body}))
    return sent


def _code(mail):
    return re.search(r"\b(\d{6})\b", mail["body"]).group(1)


def _login(client, password):
    return client.post("/api/auth/login", json={"username": "admin", "password": password})


def test_agent_email_comes_from_settings(app):
    with app.app_context():
        assert Agent.query.filter_by(username="admin").one().email == "helpdesk@example.com"


def test_forgot_and_reset_signs_in_with_the_new_password(client, outbox):
    old_token = _login(client, "Original123").get_json()["token"]
    res = client.post("/api/auth/forgot-password", json={"username": "admin"})
    assert res.status_code == 200 and "reset code" in res.get_json()["message"]
    assert outbox[0]["to"] == "helpdesk@example.com" and "agent" in outbox[0]["subject"].lower()

    done = client.post("/api/auth/reset-password",
                       json={"username": "admin", "code": _code(outbox[0]), "password": "Brandnew456"})
    assert done.status_code == 200 and done.get_json()["token"]
    assert _login(client, "Brandnew456").status_code == 200
    assert _login(client, "Original123").status_code == 401
    # The old agent session ends after the reset.
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_token}"}).status_code == 401
    new_token = done.get_json()["token"]
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {new_token}"}).status_code == 200


def test_unknown_username_looks_the_same_and_sends_nothing(client, outbox, caplog):
    known = client.post("/api/auth/forgot-password", json={"username": "admin"}).get_json()
    unknown = client.post("/api/auth/forgot-password", json={"username": "nobody"}).get_json()
    assert known == unknown and len(outbox) == 1
    assert "'nobody', which doesn't exist" in caplog.text


def test_agent_without_email_gets_no_code(app, client, outbox, caplog):
    with app.app_context():
        Agent.query.filter_by(username="admin").one().email = None
        db.session.commit()
    client.post("/api/auth/forgot-password", json={"username": "admin"})
    assert outbox == [] and "has no email address (set AGENT_EMAIL)" in caplog.text


def test_wrong_code_weak_password_and_too_many_tries(client, outbox):
    client.post("/api/auth/forgot-password", json={"username": "admin"})
    real = _code(outbox[0])
    wrong = "000000" if real != "000000" else "111111"
    weak = client.post("/api/auth/reset-password", json={"username": "admin", "code": real, "password": "short"})
    assert weak.status_code == 400 and "8 characters" in weak.get_json()["error"]   # no try used
    for _ in range(5):
        r = client.post("/api/auth/reset-password", json={"username": "admin", "code": wrong, "password": "Brandnew456"})
        assert r.status_code == 400 and "wrong" in r.get_json()["error"]
    r = client.post("/api/auth/reset-password", json={"username": "admin", "code": real, "password": "Brandnew456"})
    assert "Too many" in r.get_json()["error"]
    assert _login(client, "Original123").status_code == 200   # unchanged


def test_a_code_works_once_and_resends_are_spaced(app, client, outbox):
    client.post("/api/auth/forgot-password", json={"username": "admin"})
    client.post("/api/auth/forgot-password", json={"username": "admin"})
    assert len(outbox) == 1                                     # within a minute: no second email
    code = _code(outbox[0])
    ok = client.post("/api/auth/reset-password", json={"username": "admin", "code": code, "password": "Brandnew456"})
    assert ok.status_code == 200
    again = client.post("/api/auth/reset-password", json={"username": "admin", "code": code, "password": "Other7890"})
    assert again.status_code == 400


def test_reset_password_survives_a_restart(app, client, outbox):
    client.post("/api/auth/forgot-password", json={"username": "admin"})
    client.post("/api/auth/reset-password", json={"username": "admin", "code": _code(outbox[0]), "password": "Brandnew456"})
    with app.app_context():
        from app.seed import seed_agent
        seed_agent("admin", "Original123", "helpdesk@example.com")   # what every startup does
        agent = Agent.query.filter_by(username="admin").one()
        assert agent.check_password("Brandnew456") and not agent.check_password("Original123")


def test_existing_database_gets_the_email_column(app):
    from sqlalchemy import inspect
    from app import _add_missing_columns
    with app.app_context():
        with db.engine.begin() as conn:
            conn.execute(text('ALTER TABLE "agent" DROP COLUMN "email"'))
        _add_missing_columns()
        assert "email" in {c["name"] for c in inspect(db.engine).get_columns("agent")}
