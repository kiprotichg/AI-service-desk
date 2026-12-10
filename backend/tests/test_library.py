"""Search your chats, the Library of files in them, and Plugins you can switch off."""
import io

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from tests.test_documents import _ai, _png

PW = "Secret123"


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


def register(client, email):
    res = client.post("/api/users/register", json={"name": "X", "email": email, "password": PW})
    assert res.status_code == 201
    return {"X-User-Token": res.get_json()["token"]}


def chat(client, user, content, files=()):
    """A chat owned by user with one message sent (and the assistant's reply)."""
    conv = client.post("/api/conversations", json={}, headers=user).get_json()
    h = {**user, "X-Conversation-Token": conv["token"]}
    if files:
        data = {"content": content, "files": [(io.BytesIO(b), n) for n, b in files]}
        res = client.post(f"/api/conversations/{conv['id']}/messages", data=data, headers=h,
                          content_type="multipart/form-data")
    else:
        res = client.post(f"/api/conversations/{conv['id']}/messages",
                          json={"content": content}, headers=h)
    assert res.status_code in (200, 201), res.get_json()
    return conv


# ------------------------------------------------------------------- search
def test_search_finds_words_inside_your_chats_only(client):
    jane, bob = register(client, "jane@example.com"), register(client, "bob@example.com")
    found = chat(client, jane, "The pump at Westlands keeps tripping")
    chat(client, jane, "Who is on leave?")
    chat(client, bob, "Westlands pump order")

    res = client.get("/api/users/me/search?q=westlands", headers=jane).get_json()
    assert [r["id"] for r in res] == [found["id"]]
    assert "Westlands" in res[0]["snippet"]
    assert client.get("/api/users/me/search?q=w", headers=jane).get_json() == []   # too short
    assert client.get("/api/users/me/search?q=westlands").status_code == 401


# ------------------------------------------------------------------ library
def test_library_lists_your_files_by_kind(client, app, monkeypatch):
    jane, bob = register(client, "jane@example.com"), register(client, "bob@example.com")
    chat(client, jane, "photo of the fault", files=[("fault.png", _png())])
    chat(client, jane, "price list", files=[("prices.csv", b"Item,Price\nFilter,450\n")])
    chat(client, bob, "bob's file", files=[("bob.csv", b"a,b\n1,2\n")])
    _ai(app, monkeypatch)
    chat(client, jane, "Make a PDF report of open requests")

    files = client.get("/api/users/me/files", headers=jane).get_json()
    names = [f["filename"] for f in files]
    assert names == ["Open-requests.pdf", "prices.csv", "fault.png"]   # newest first, mine only
    assert files[0]["source"] == "created" and files[1]["source"] == "uploaded"
    assert files[1]["conversation_title"]

    kind = lambda k: [f["filename"] for f in client.get(f"/api/users/me/files?kind={k}",
                                                        headers=jane).get_json()]
    assert kind("images") == ["fault.png"]
    assert kind("documents") == ["Open-requests.pdf", "prices.csv"]
    assert kind("created") == ["Open-requests.pdf"]
    assert [f["filename"] for f in client.get("/api/users/me/files?q=PRICE",
                                              headers=jane).get_json()] == ["prices.csv"]

    # The owner opens and converts files from the Library with just their account.
    csv = files[1]
    res = client.get(f"/api/attachments/{csv['id']}", headers=jane)
    assert res.status_code == 200 and res.data.startswith(b"Item,Price")
    assert client.get(f"/api/attachments/{csv['id']}/convert?format=xlsx",
                      headers=jane).status_code == 200
    # Nobody else can.
    assert client.get(f"/api/attachments/{csv['id']}", headers=bob).status_code == 401
    assert client.get(f"/api/attachments/{csv['id']}").status_code == 401


# ------------------------------------------------------------------ plugins
def test_plugins_list_and_switch(client, app):
    app.config.update(AI_ENABLED=True, HELPDESK_WHATSAPP_NUMBER="254700000000")
    jane = register(client, "jane@example.com")
    plugins = {p["id"]: p for p in client.get("/api/plugins", headers=jane).get_json()}
    assert plugins["web_search"]["enabled"] and plugins["documents"]["enabled"]
    assert not plugins["erp"]["available"] and plugins["erp"]["reason"]   # no ERP set up
    assert plugins["gmail"]["later"] and not plugins["gmail"]["enabled"]

    res = client.patch("/api/plugins/documents", json={"enabled": False}, headers=jane)
    assert res.status_code == 200
    assert res.get_json()["user"]["plugins"]["documents"] is False
    me = client.get("/api/users/me", headers=jane).get_json()
    assert me["plugins"] == {"web_search": True, "erp": False, "documents": False, "helpdesk": True}

    assert client.patch("/api/plugins/erp", json={"enabled": True},
                        headers=jane).status_code == 409   # not available here
    assert client.patch("/api/plugins/gmail", json={"enabled": True},
                        headers=jane).status_code == 404
    assert client.patch("/api/plugins/documents", json={"enabled": "yes"},
                        headers=jane).status_code == 400
    assert client.get("/api/plugins").status_code == 401


def test_documents_plugin_off_means_no_file(client, app, monkeypatch):
    jane = register(client, "jane@example.com")
    client.patch("/api/plugins/documents", json={"enabled": False}, headers=jane)
    fake = _ai(app, monkeypatch)
    conv = chat(client, jane, "Make a PDF report of open requests")
    assert "never say you can't create files" not in str(fake.calls[-1]).lower()
    assert client.get("/api/users/me/files", headers=jane).get_json() == []

    client.patch("/api/plugins/documents", json={"enabled": True}, headers=jane)
    chat(client, jane, "Make a PDF report of open requests")
    assert len(client.get("/api/users/me/files", headers=jane).get_json()) == 1
    assert conv["id"]


def test_web_search_plugin_off_turns_the_search_off(client, monkeypatch):
    from app.routes import chat as chat_routes
    seen = []
    real = chat_routes.ai_service.generate_reply

    def spy(*args, **kw):
        seen.append(kw.get("web_search"))
        return real(*args, **kw)
    monkeypatch.setattr(chat_routes.ai_service, "generate_reply", spy)
    jane = register(client, "jane@example.com")

    def ask():
        conv = client.post("/api/conversations", json={}, headers=jane).get_json()
        h = {**jane, "X-Conversation-Token": conv["token"]}
        client.post(f"/api/conversations/{conv['id']}/messages",
                    json={"content": "news?", "web_search": True}, headers=h)
    ask()
    client.patch("/api/plugins/web_search", json={"enabled": False}, headers=jane)
    ask()
    assert seen == [True, False]
