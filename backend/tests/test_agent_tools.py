"""Agent tools: ticket detail, assigning, replies, notes, search/export, SLA timers,
alerts, AI drafts, analytics trends, ratings and editing help articles."""
import io
from datetime import timedelta

from openpyxl import load_workbook

from app.extensions import db
from app.models import Ticket, utcnow
from app.services import ai_service, mailer, sla
from tests.test_api import _new_conv, _say, agent_headers, app, client  # noqa: F401 (fixtures)
from tests.test_documents import _ai


def _ticket(client, text="I want to talk to a human", name="Ada"):
    conv, h = _new_conv(client, name)
    body = _say(client, conv, h, text).get_json()
    return body["ticket"], conv, h


def test_detail_shows_the_customers_chat(client, agent_headers):
    t, conv, h = _ticket(client)
    body = client.get(f"/api/tickets/{t['id']}", headers=agent_headers).get_json()
    assert body["customer_name"] == "Ada"
    assert [m["role"] for m in body["conversation"]["messages"]] == ["user", "assistant"]
    assert body["conversation"]["messages"][0]["content"] == "I want to talk to a human"
    assert body["notes"] == []
    assert client.get(f"/api/tickets/{t['id']}").status_code == 401   # agents only


def test_assign_to_me_and_unassign(client, agent_headers):
    t, *_ = _ticket(client)
    staff = client.get("/api/tickets/staff", headers=agent_headers).get_json()
    assert staff["me"] == "agent:1" and staff["staff"][0]["name"] == "agent"

    body = client.patch(f"/api/tickets/{t['id']}", json={"assignee": "me"},
                        headers=agent_headers).get_json()
    assert body["assignee"] == {"key": "agent:1", "name": "agent"}
    mine = client.get("/api/tickets?assignee=me", headers=agent_headers).get_json()
    assert [x["id"] for x in mine] == [t["id"]]
    assert client.get("/api/tickets?assignee=unassigned", headers=agent_headers).get_json() == []

    bad = client.patch(f"/api/tickets/{t['id']}", json={"assignee": "user:999"},
                       headers=agent_headers)
    assert bad.status_code == 400
    body = client.patch(f"/api/tickets/{t['id']}", json={"assignee": None},
                        headers=agent_headers).get_json()
    assert body["assignee"] is None


def test_reply_reaches_the_customer_and_the_ai(app, client, agent_headers, monkeypatch):
    t, conv, h = _ticket(client)
    res = client.post(f"/api/tickets/{t['id']}/reply", json={"text": "A technician is coming at 2pm."},
                      headers=agent_headers)
    assert res.status_code == 201
    body = res.get_json()
    assert body["message"]["role"] == "agent" and body["message"]["author"] == "agent"
    assert body["ticket"]["status"] == "in_progress"
    assert body["ticket"]["first_response_at"]
    assert body["ticket"]["assignee"]["key"] == "agent:1"   # whoever answers owns it

    chat = client.get(f"/api/conversations/{conv['id']}", headers=h).get_json()
    assert chat["messages"][-1]["content"] == "A technician is coming at 2pm."

    # The AI sees the agent's reply as an earlier answer in the chat.
    fake = _ai(app, monkeypatch, reply="Yes, 2pm.")
    _say(client, conv, h, "What time again?")
    history = fake.calls[-1]["contents"]
    assert any("A technician is coming at 2pm." in str(c) and "support agent" in str(c)
               for c in history)

    empty = client.post(f"/api/tickets/{t['id']}/reply", json={"text": "  "}, headers=agent_headers)
    assert empty.status_code == 400


def test_editing_a_message_cant_erase_an_agents_reply(client, agent_headers):
    t, conv, h = _ticket(client)
    first = client.get(f"/api/conversations/{conv['id']}", headers=h).get_json()["messages"][0]
    client.post(f"/api/tickets/{t['id']}/reply", json={"text": "On it."}, headers=agent_headers)
    res = client.patch(f"/api/conversations/{conv['id']}/messages/{first['id']}",
                       json={"content": "never mind"}, headers=h)
    assert res.status_code == 409


def test_reply_emails_a_customer_with_an_account(app, client, agent_headers, monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, body: sent.append((to, body)))
    with app.app_context():
        from app.models import User
        u = User(name="Bea", email="bea@example.test", email_verified=True)
        u.set_password("pw-123456789")
        db.session.add(u)
        db.session.commit()
        uid = u.id
    t, conv, h = _ticket(client)
    with app.app_context():
        from app.models import Conversation
        db.session.get(Conversation, conv["id"]).user_id = uid
        db.session.commit()
    client.post(f"/api/tickets/{t['id']}/reply", json={"text": "Fixed now."}, headers=agent_headers)
    assert sent and sent[0][0] == "bea@example.test" and "Fixed now." in sent[0][1]


def test_private_notes(client, agent_headers):
    t, conv, h = _ticket(client)
    note = client.post(f"/api/tickets/{t['id']}/notes", json={"text": "Called the site."},
                       headers=agent_headers).get_json()
    assert note["author"] == "agent"
    detail = client.get(f"/api/tickets/{t['id']}", headers=agent_headers).get_json()
    assert [n["body"] for n in detail["notes"]] == ["Called the site."]
    # The customer never sees it.
    chat = client.get(f"/api/conversations/{conv['id']}", headers=h).get_json()
    assert all("Called the site." not in m["content"] for m in chat["messages"])
    assert client.delete(f"/api/tickets/{t['id']}/notes/{note['id']}",
                         headers=agent_headers).status_code == 204


def test_search_filters_and_excel(client, agent_headers):
    a, *_ = _ticket(client, name="Ada")
    b, *_ = _ticket(client, "The printer is broken, this is unacceptable, get me a person", "Grace")
    found = client.get("/api/tickets?q=grace", headers=agent_headers).get_json()
    assert [t["id"] for t in found] == [b["id"]]
    assert [t["id"] for t in client.get(f"/api/tickets?q=%23{a['id']}",
                                        headers=agent_headers).get_json()] == [a["id"]]
    high = client.get("/api/tickets?priority=high", headers=agent_headers).get_json()
    assert all(t["priority"] == "high" for t in high)
    today = utcnow().date().isoformat()
    assert len(client.get(f"/api/tickets?from={today}&to={today}",
                          headers=agent_headers).get_json()) == 2
    assert client.get("/api/tickets?from=2000-01-01&to=2000-01-02",
                      headers=agent_headers).get_json() == []

    res = client.get("/api/tickets?format=xlsx", headers=agent_headers)
    assert res.status_code == 200
    ws = load_workbook(io.BytesIO(res.data)).active
    assert ws["A1"].value == "#" and ws.max_row == 3


def test_sla_timers(app, client, agent_headers):
    t, *_ = _ticket(client)
    assert t["sla"]["state"] == "ok" and t["sla"]["hours"] == 24   # medium priority
    with app.app_context():
        ticket = db.session.get(Ticket, t["id"])
        ticket.created_at = utcnow() - timedelta(hours=20)
        assert sla.status(ticket)["state"] == "soon"
        ticket.created_at = utcnow() - timedelta(hours=30)
        assert sla.status(ticket)["state"] == "late"
        db.session.commit()
    counts = client.get("/api/tickets/counts", headers=agent_headers).get_json()
    assert counts == {"open": 1, "unassigned": 1, "mine": 0, "late": 1}
    body = client.patch(f"/api/tickets/{t['id']}", json={"status": "resolved"},
                        headers=agent_headers).get_json()
    assert body["resolved_at"] and body["sla"]["state"] == "missed"
    body = client.patch(f"/api/tickets/{t['id']}", json={"status": "open"},
                        headers=agent_headers).get_json()
    assert body["resolved_at"] is None


def test_high_priority_ticket_emails_the_team(app, client, monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, body: sent.append((to, subject)))
    app.config["TICKET_ALERT_EMAILS"] = "lead@example.test"
    _ticket(client, "I want a human")                                     # medium: no email
    assert sent == []
    _ticket(client, "The technician never showed up, this is unacceptable")   # high
    assert sent and sent[0][0] == "lead@example.test" and "High-priority ticket" in sent[0][1]


def test_ai_drafts_a_reply(app, client, agent_headers, monkeypatch):
    t, *_ = _ticket(client)
    offline = client.post(f"/api/tickets/{t['id']}/draft", headers=agent_headers).get_json()
    assert offline["offline"] is True and offline["notice"]
    fake = _ai(app, monkeypatch, reply="Hello Ada, a technician will call you today.")
    body = client.post(f"/api/tickets/{t['id']}/draft", headers=agent_headers).get_json()
    assert body == {"draft": "Hello Ada, a technician will call you today.", "offline": False,
                    "notice": ""}
    asked = str(fake.calls[-1]["contents"])
    assert "Draft the reply a support agent will send" in asked and "talk to a human" in asked
    # Nothing was sent to the customer.
    detail = client.get(f"/api/tickets/{t['id']}", headers=agent_headers).get_json()
    assert all(m["role"] != "agent" for m in detail["conversation"]["messages"])


def test_ratings_and_analytics(client, agent_headers):
    t, conv, h = _ticket(client)
    msgs = client.get(f"/api/conversations/{conv['id']}", headers=h).get_json()["messages"]
    ai_msg = msgs[-1]
    url = f"/api/conversations/{conv['id']}/messages/{ai_msg['id']}/rating"
    assert client.put(url, json={"rating": "down"}, headers=h).get_json()["rating"] == "down"
    assert client.put(url, json={"rating": "meh"}, headers=h).status_code == 400
    assert client.put(f"/api/conversations/{conv['id']}/messages/{msgs[0]['id']}/rating",
                      json={"rating": "up"}, headers=h).status_code == 404   # not your own
    reply = client.post(f"/api/tickets/{t['id']}/reply", json={"text": "Sorted."},
                        headers=agent_headers).get_json()["message"]
    client.put(f"/api/conversations/{conv['id']}/messages/{reply['id']}/rating",
               json={"rating": "up"}, headers=h)
    client.patch(f"/api/tickets/{t['id']}", json={"status": "resolved"}, headers=agent_headers)

    data = client.get("/api/analytics", headers=agent_headers).get_json()
    assert sum(data["tickets_per_day"].values()) == 1 and len(data["tickets_per_day"]) == 30
    assert data["sla_met_rate"] == 1.0
    assert data["avg_resolve_hours"] is not None and data["avg_first_reply_hours"] is not None
    assert data["ratings"] == {"up": 1, "down": 1, "rate": 0.5, "ai_rate": 0.0, "agent_rate": 1.0}
    # The question opened the ticket and its answer was rated down: listed once.
    assert [(i["why"], i["ticket_id"]) for i in data["unanswered"]] == [("ticket", t["id"])]


def test_agents_edit_help_articles(client, agent_headers):
    faq = client.post("/api/faqs", json={"question": "How do I pair the barcode scanner?",
                                         "answer": "Hold the button.", "module": "service"},
                      headers=agent_headers).get_json()
    body = client.patch(f"/api/faqs/{faq['id']}", json={"answer": "Hold the pair button for 5 seconds.",
                                                        "keywords": "barcode, scanner, pair"},
                        headers=agent_headers).get_json()
    assert body["answer"] == "Hold the pair button for 5 seconds." and body["keywords"] == "barcode, scanner, pair"
    assert client.patch(f"/api/faqs/{faq['id']}", json={"question": ""},
                        headers=agent_headers).status_code == 400
    assert client.patch(f"/api/faqs/{faq['id']}", json={"answer": "x"}).status_code == 401
    # The AI's article search uses the new text straight away.
    conv, h = _new_conv(client)
    reply = _say(client, conv, h, "how do I pair my barcode scanner").get_json()["reply"]["content"]
    assert "Hold the pair button for 5 seconds." in reply
