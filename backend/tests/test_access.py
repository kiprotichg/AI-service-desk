"""Super admins grant other people access to the Agent tools (Tickets, Analytics)."""
import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.models import User

PW = "Secret123"
BOSS = "boss@example.com"


class AccessConfig(TestConfig):
    REQUIRE_USER_LOGIN = True
    SUPER_ADMIN_EMAILS = BOSS


@pytest.fixture
def app():
    app = create_app(AccessConfig)
    yield app
    with app.app_context():
        db.drop_all()


@pytest.fixture
def client(app):
    with app.test_client() as c:
        yield c


def register(client, email):
    res = client.post("/api/users/register", json={"name": "X", "email": email, "password": PW})
    assert res.status_code == 201
    return {"X-User-Token": res.get_json()["token"]}


def me(client, headers):
    return client.get("/api/users/me", headers=headers).get_json()


def test_super_admin_flags(client):
    boss = me(client, register(client, BOSS))
    assert boss["is_super_admin"] and boss["is_admin"] and boss["agent_access"]
    other = me(client, register(client, "jane@example.com"))
    assert not other["is_super_admin"] and not other["is_admin"] and not other["agent_access"]


def test_grant_gives_agent_tools_but_not_admin(client):
    boss = register(client, BOSS)
    jane = register(client, "jane@example.com")
    res = client.post("/api/access", json={"email": " Jane@Example.com "}, headers=boss)
    assert res.status_code == 201
    assert res.get_json()["email"] == "jane@example.com" and res.get_json()["status"] == "ready"
    after = me(client, jane)
    assert after["agent_access"] and not after["is_admin"] and not after["is_super_admin"]

    assert client.delete("/api/access/jane@example.com", headers=boss).status_code == 204
    assert not me(client, jane)["agent_access"]


def test_grant_before_they_register(client):
    boss = register(client, BOSS)
    client.post("/api/access", json={"email": "later@example.com"}, headers=boss)
    assert client.get("/api/access", headers=boss).get_json()[0]["status"] == "no_account"
    assert me(client, register(client, "later@example.com"))["agent_access"]


def test_unconfirmed_email_waits(app, client):
    boss = register(client, BOSS)
    jane = register(client, "jane@example.com")
    app.config["REQUIRE_EMAIL_VERIFICATION"] = True
    with app.app_context():
        User.query.filter_by(email=BOSS).one().email_verified = True
        db.session.commit()
    client.post("/api/access", json={"email": "jane@example.com"}, headers=boss)
    assert client.get("/api/access", headers=boss).get_json()[0]["status"] == "unconfirmed"
    with app.app_context():
        assert not User.query.filter_by(email="jane@example.com").one().has_agent_access


def test_only_super_admins_manage_access(client):
    jane = register(client, "jane@example.com")
    assert client.get("/api/access").status_code == 401
    assert client.get("/api/access", headers=jane).status_code == 403
    assert client.post("/api/access", json={"email": "me@example.com"}, headers=jane).status_code == 403


def test_bad_email_and_unknown_revoke(client):
    boss = register(client, BOSS)
    assert client.post("/api/access", json={"email": "nope"}, headers=boss).status_code == 400
    assert client.delete("/api/access/ghost@example.com", headers=boss).status_code == 404


# ------------------------------------------- Agent tools with your own account
def test_access_opens_agent_tools_without_agent_login(client):
    boss = register(client, BOSS)
    jane = register(client, "jane@example.com")
    for path in ("/api/tickets", "/api/analytics", "/api/conversations"):
        assert client.get(path, headers=boss).status_code == 200, path
        # Signed in without access: refused, but not signed out (403, not 401).
        assert client.get(path, headers=jane).status_code == 403, path
        assert client.get(path).status_code == 401, path

    client.post("/api/access", json={"email": "jane@example.com"}, headers=boss)
    assert client.get("/api/tickets", headers=jane).status_code == 200
    assert client.get("/api/analytics", headers=jane).status_code == 200

    # Removing access cuts them off straight away, even mid-session.
    client.delete("/api/access/jane@example.com", headers=boss)
    assert client.get("/api/tickets", headers=jane).status_code == 403


def test_staff_can_open_any_chat(client):
    boss = register(client, BOSS)
    jane = register(client, "jane@example.com")
    conv = client.post("/api/conversations", json={"customer_name": "Jane"}, headers=jane).get_json()
    url = f"/api/conversations/{conv['id']}"
    assert client.get(url).status_code == 401
    assert client.get(url, headers=boss).status_code == 200
    other = register(client, "other@example.com")   # no access: still can't open it
    assert client.get(url, headers=other).status_code == 401
