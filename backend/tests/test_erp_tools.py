"""ERP lookups in chat: who may use them, what they return, and the model's lookup loop."""
import datetime as dt
import decimal
import json
from types import SimpleNamespace

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.services import ai_service, erp, erp_tools

ERP = dict(ERP_DB_HOST="h", ERP_DB_PORT="1433", ERP_DB_NAME="IDEALDYNAMICS_TEST", ERP_DB_USER="u",
           ERP_DB_PASSWORD="p", ERP_COMPANY="IDEALDYNAMICS_PROP",
           ERP_ALLOWED_EMAIL_DOMAINS="IdealDynamics.co.ke, @partner.example")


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


@pytest.fixture
def fake_query(app, monkeypatch):
    """erp.query stand-in: records SQL and params, returns rows queued per call."""
    app.config.update(ERP)
    calls, queue = [], []

    def query(sql, params=None, limit=200):
        erp.check_read_only(sql)          # the real safety check still applies
        calls.append((sql, params or {}))
        return queue.pop(0) if queue else []
    monkeypatch.setattr(erp, "query", query)
    return SimpleNamespace(calls=calls, queue=queue)


# -------------------------------------------------------------------- access
@pytest.mark.parametrize("email,ok", [
    ("jane@idealdynamics.co.ke", True), ("JANE@IDEALDYNAMICS.CO.KE", True),
    ("bob@partner.example", True), ("eve@gmail.com", False),
    ("eve@notidealdynamics.co.ke", False), ("eve@idealdynamics.co.ke.evil.com", False),
])
def test_only_allowed_email_domains(app, email, ok):
    app.config.update(ERP)
    with app.app_context():
        assert erp_tools.user_may_use(SimpleNamespace(email=email)) is ok


def test_nobody_without_settings(app):
    with app.app_context():
        assert not erp_tools.user_may_use(SimpleNamespace(email="jane@idealdynamics.co.ke"))
        app.config.update(ERP, ERP_ALLOWED_EMAIL_DOMAINS="")
        assert not erp_tools.user_may_use(SimpleNamespace(email="jane@idealdynamics.co.ke"))
        assert not erp_tools.user_may_use(None)


# ------------------------------------------------------------------- lookups
def test_find_customers_labels_and_escapes(app, fake_query):
    fake_query.queue.append([{"number": "C00309", "name": "Kenya Bank ", "city": "Kisumu",
                              "salesperson": "JO", "payment_terms": "30D", "blocked": 3,
                              "responsibility_center": "", "service_items": 265}])
    with app.app_context():
        r = erp_tools.find_customers("50%_bank")
    sql, params = fake_query.calls[0]
    assert "[IDEALDYNAMICS_PROP$Customer]" in sql and "TOP 10" in sql
    assert params["like"] == "%50[%][_]BANK%"          # wildcards in the input can't widen the search
    assert r["customers"][0]["blocked"] == "blocked for everything"
    assert r["customers"][0]["name"] == "Kenya Bank"


def test_customer_services_dates_and_totals(app, fake_query):
    fake_query.queue += [
        [{"number": "SI01", "description": "Night Guard-Kisumu ATM", "group_code": "GDS",
          "group_name": "Regular Guards", "status": 2, "response_time_hours": decimal.Decimal("4"),
          "last_service_date": dt.datetime(1753, 1, 1), "installation_date": dt.datetime(2026, 3, 1),
          "warranty_ends": dt.datetime(1753, 1, 1)}],
        [{"group_code": "GDS", "group_name": "Regular Guards", "items": 264},
         {"group_code": "ALM", "group_name": "Alarms Services", "items": 1}],
    ]
    with app.app_context():
        r = erp_tools.customer_services("c00309")
    assert fake_query.calls[0][1]["cust"] == "C00309"
    item = r["items"][0]
    assert item["status"] == "installed" and item["response_time_hours"] == 4.0
    assert item["last_service_date"] is None and item["installation_date"] == "2026-03-01"
    assert r["total_items"] == 265 and "first 1 of 265" in r["note"]
    json.dumps(r)                                        # must be sendable to the model


def test_service_item_with_history(app, fake_query):
    fake_query.queue += [[{"number": "SI01", "description": "Alarm", "status": 2}],
                         [{"date": dt.datetime(2026, 11, 3), "event_no": 12, "new_value": "Installed"}]]
    with app.app_context():
        r = erp_tools.service_item("si01")
    assert r["recent_changes"][0]["date"] == "2026-11-03"
    assert "[IDEALDYNAMICS_PROP$Service Item Log]" in fake_query.calls[1][0]


def test_lookups_never_touch_hr_or_payroll_tables(app, fake_query):
    sql_by_lookup = {}
    with app.app_context():
        for name, (fn, _d, props, _r) in erp_tools.LOOKUPS.items():
            before = len(fake_query.calls)
            fn(**{k: "x" for k in props})
            sql_by_lookup[name] = " ".join(sql for sql, _ in fake_query.calls[before:])
    all_sql = " ".join(sql_by_lookup.values())
    for forbidden in ("$Employee", "$Payroll", "$Resource]", "Social Security", "National ID"):
        assert forbidden not in all_sql
    # The contract's own contact phone/email (asked for by the user) only in contract_details.
    for name, sql in sql_by_lookup.items():
        if name != "contract_details":
            assert "Phone" not in sql and "E-Mail" not in sql, name


def test_run_lookup_reports_problems(app, fake_query, monkeypatch):
    with app.app_context():
        assert "Unknown lookup" in erp_tools.run_lookup("drop_tables", {})["error"]
        monkeypatch.setitem(erp_tools.LOOKUPS, "find_customers",
                            (lambda query: 1 / 0,) + erp_tools.LOOKUPS["find_customers"][1:])
        assert "couldn't be reached" in erp_tools.run_lookup("find_customers", {"query": "a"})["error"]


# ------------------------------------------------------- the model's lookups
class LookupGemini:
    """Round 1: asks for find_customers. Round 2: writes the answer."""
    def __init__(self):
        self.calls = []
        self.models = SimpleNamespace(generate_content_stream=self._stream)

    def _stream(self, **kw):
        self.calls.append(kw)
        if len(self.calls) == 1:
            call = SimpleNamespace(name="find_customers", args={"query": "Kenya Bank"}, id="c1")
            part = SimpleNamespace(function_call=call, text=None, thought=False)
            return iter([SimpleNamespace(text=None, candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))])])
        text = SimpleNamespace(function_call=None, text="Kenya Bank (C00309) has 265 services, per the ERP.\n"
                               '<meta>{"intent": "service_request"}</meta>', thought=False)
        return iter([SimpleNamespace(text=text.text, candidates=[SimpleNamespace(content=SimpleNamespace(parts=[text]))])])


def _setup(app, monkeypatch, client, email):
    app.config.update(ERP, AI_ENABLED=True, AI_PROVIDER="gemini", GEMINI_MODEL="m",
                      GEMINI_FALLBACK_MODEL="", GEMINI_THINKING="")
    fake = LookupGemini()
    monkeypatch.setattr(ai_service, "_get_gemini_client", lambda: fake)
    looked_up = []
    monkeypatch.setattr(erp_tools, "run_lookup",
                        lambda name, args: looked_up.append((name, args)) or {
                            "customers": [{"number": "C00309", "services": 265}],
                            "amount_invoiced": 123456.78})
    token = client.post("/api/users/register", json={"name": "Jane", "email": email,
                                                     "password": "Secret123"}).get_json()["token"]
    conv = client.post("/api/conversations", json={"mode": "service"},
                       headers={"X-User-Token": token}).get_json()
    return fake, looked_up, conv


def test_model_looks_up_erp_data_then_answers(app, client, monkeypatch):
    fake, looked_up, conv = _setup(app, monkeypatch, client, "jane@idealdynamics.co.ke")
    res = client.post(f"/api/conversations/{conv['id']}/messages?stream=1",
                      headers={"X-Conversation-Token": conv["token"]},
                      json={"content": "How many services does Kenya Bank have?", "mode": "service"})
    events = [json.loads(line) for line in res.get_data(as_text=True).splitlines()]
    assert looked_up == [("find_customers", {"query": "Kenya Bank"})]
    assert len(fake.calls) == 2
    second = fake.calls[1]["contents"]
    assert second[-1].parts[0].function_response.name == "find_customers"
    assert second[-1].parts[0].function_response.id == "c1"
    assert "Live ERP data" in fake.calls[0]["config"].system_instruction
    done = events[-1]
    assert done["reply"]["content"].startswith("Kenya Bank (C00309)")
    assert "IDEALDYNAMICS_PROP" in done["reply"]["erp_note"]


def test_other_domains_get_no_lookups(app, client, monkeypatch):
    fake, looked_up, conv = _setup(app, monkeypatch, client, "eve@gmail.com")
    client.post(f"/api/conversations/{conv['id']}/messages?stream=1",
                headers={"X-Conversation-Token": conv["token"]},
                json={"content": "How many services does Kenya Bank have?", "mode": "service"}
                ).get_data()   # a streamed answer only runs when it's read
    cfg = fake.calls[0]["config"]
    assert not cfg.tools and "Live ERP data" not in cfg.system_instruction
    assert looked_up == []          # even though the (fake) model asked for one


def test_general_mode_gets_no_lookups(app, client, monkeypatch):
    fake, _, conv = _setup(app, monkeypatch, client, "jane@idealdynamics.co.ke")
    conv = client.post("/api/conversations", json={"mode": "general"}).get_json()
    client.post(f"/api/conversations/{conv['id']}/messages?stream=1",
                headers={"X-Conversation-Token": conv["token"]},
                json={"content": "Why is the sky blue?", "mode": "general"}).get_data()
    assert not fake.calls[0]["config"].tools


@pytest.mark.parametrize("email,verified,ok", [
    ("Boss@Gmail.com", True, True),          # approved address (any case)
    ("boss@gmail.com", False, False),        # ...but only once confirmed
    ("other@gmail.com", True, False),        # same domain, not approved
    ("jane@idealdynamics.co.ke", True, True),  # company domain still works
])
def test_individually_approved_addresses(app, email, verified, ok):
    app.config.update(ERP, ERP_ALLOWED_EMAILS=" boss@gmail.com , x@y.com", REQUIRE_EMAIL_VERIFICATION=True)
    with app.app_context():
        assert erp_tools.user_may_use(SimpleNamespace(email=email, email_verified=verified)) is ok


def test_failed_lookup_gets_no_live_data_note(app, client, monkeypatch):
    fake, looked_up, conv = _setup(app, monkeypatch, client, "jane@idealdynamics.co.ke")
    monkeypatch.setattr(erp_tools, "run_lookup",
                        lambda name, args: {"error": "The ERP database couldn't be reached right now (OperationalError)."})
    res = client.post(f"/api/conversations/{conv['id']}/messages?stream=1",
                      headers={"X-Conversation-Token": conv["token"]},
                      json={"content": "How many services does Kenya Bank have?", "mode": "service"})
    done = [json.loads(line) for line in res.get_data(as_text=True).splitlines()][-1]
    # The model still got the error and answered; its "265" isn't in any data, so it was
    # asked once to rewrite the answer from the data.
    assert len(fake.calls) == 3
    assert ai_service.FIX_FIGURES.split(":")[0] in fake.calls[2]["contents"][-1].parts[0].text
    assert done["reply"]["erp_note"] == ""      # ...but without claiming live ERP data


class GreedyGemini(LookupGemini):
    """Keeps asking for lookups, even on the last round, until told to answer now."""
    def _stream(self, **kw):
        self.calls.append(kw)
        last = kw["contents"][-1].parts[0]
        if getattr(last, "text", None) == ai_service.ANSWER_NOW:
            text = SimpleNamespace(function_call=None, text="Both have contracts, per the ERP.", thought=False)
            return iter([SimpleNamespace(text=text.text, candidates=[SimpleNamespace(content=SimpleNamespace(parts=[text]))])])
        call = SimpleNamespace(name="find_contracts", args={"query": f"q{len(self.calls)}"}, id=f"c{len(self.calls)}")
        part = SimpleNamespace(function_call=call, text=None, thought=False)
        return iter([SimpleNamespace(text=None, candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))])])


def test_model_that_never_stops_looking_up_is_asked_to_answer(app, client, monkeypatch):
    _, looked_up, conv = _setup(app, monkeypatch, client, "jane@idealdynamics.co.ke")
    fake = GreedyGemini()
    monkeypatch.setattr(ai_service, "_get_gemini_client", lambda: fake)
    res = client.post(f"/api/conversations/{conv['id']}/messages?stream=1",
                      headers={"X-Conversation-Token": conv["token"]},
                      json={"content": "Do our top customers have contracts?", "mode": "service"})
    done = [json.loads(line) for line in res.get_data(as_text=True).splitlines()][-1]
    assert len(looked_up) == ai_service.MAX_LOOKUP_ROUNDS     # no lookups beyond the limit
    assert len(fake.calls) == ai_service.MAX_LOOKUP_ROUNDS + 2  # last round, then "answer now"
    assert done["reply"]["content"].startswith("Both have contracts")


def test_busy_model_gives_a_clear_message_not_a_canned_article(app, client, monkeypatch):
    fake, looked_up, conv = _setup(app, monkeypatch, client, "jane@idealdynamics.co.ke")

    def busy(**kw):
        raise RuntimeError("503 UNAVAILABLE: high demand")

    fake.models.generate_content_stream = busy
    res = client.post(f"/api/conversations/{conv['id']}/messages?stream=1",
                      headers={"X-Conversation-Token": conv["token"]},
                      json={"content": "Show details for contract SC90146", "mode": "service"})
    done = [json.loads(line) for line in res.get_data(as_text=True).splitlines()][-1]
    assert done["reply"]["content"] == ai_service.AI_BUSY and looked_up == []


@pytest.mark.parametrize("stored,shown", [
    ("1\x07", "1Y (1 year)"), ("2\x07", "2Y (2 years)"), ("3\x05", "3M (3 months)"),
    ("-1\x04", "-1W (-1 week)"), ("1\x01", "1C (current period)"), ("", None), ("odd", "odd"),
])
def test_nav_date_formulas_are_readable(stored, shown):
    assert erp_tools.nav_date_formula(stored) == shown


def test_contract_price_update_period_is_decoded(app, fake_query):
    fake_query.queue.append([{"contract_no": "SC00146", "type": 1, "status": 1,
                              "price_update_period": "1\x07"}])
    with app.app_context():
        c = erp_tools.find_contracts("SC00146")["contracts"][0]
    assert c["price_update_period"] == "1Y (1 year)" and c["status"] == "signed"


def test_contract_summary_counts_and_lists_active(app, fake_query):
    fake_query.queue += [
        [{"as_of": dt.date(2030, 1, 15), "all_records": 120, "contracts": 118, "quotes": 2,
          "active": 12, "signed": 13, "not_signed": 105, "cancelled": 2,
          "expiring_within_60_days": 1, "invoices_due_within_30_days": 3,
          "active_annual_amount": decimal.Decimal("1000.50"), "active_customers": 9}],
        [{"contract_no": "SC90001", "status": 1, "description": "GUARDING SERVICES",
          "expiration_date": dt.datetime(1753, 1, 1)}],
    ]
    with app.app_context():
        r = erp_tools.contract_summary()
    totals_sql, list_sql = fake_query.calls[0][0], fake_query.calls[1][0]
    # "Active" = signed contract, started, not expired.
    assert "h.[Status] = 1" in list_sql and "[Starting Date] <=" in list_sql and "[Expiration Date]" in list_sql
    assert "[IDEALDYNAMICS_PROP$Service Contract Header]" in totals_sql
    assert r["summary"]["active"] == 12 and r["summary"]["active_annual_amount"] == 1000.5
    assert r["contracts"][0]["status"] == "signed" and r["contracts"][0]["expiration_date"] is None
    json.dumps(r)


def test_contract_summary_other_lists_and_bad_input(app, fake_query):
    with app.app_context():
        assert erp_tools.contract_summary("not signed")["list"] == "not signed"
        assert "h.[Status] = 0" in fake_query.calls[-1][0]
        assert erp_tools.contract_summary("drop table")["list"] == "active"   # unknown -> active


def test_contract_summary_is_offered_to_the_model():
    names = [d.name for d in erp_tools.gemini_tool().function_declarations]
    assert "contract_summary" in names


def test_due_and_overdue_invoices_are_separate(app, fake_query):
    with app.app_context():
        erp_tools.contract_summary("invoice due")
        due_sql = fake_query.calls[-1][0]
        erp_tools.contract_summary("invoice overdue")
        overdue_sql = fake_query.calls[-1][0]
    assert "[Next Invoice Date] >= CAST(GETDATE() AS date)" in due_sql       # not in the past
    assert "[Next Invoice Date] < CAST(GETDATE() AS date)" in overdue_sql    # only the past
    assert "invoices_overdue" in fake_query.calls[0][0]


# ----------------------------------------------------- broader question types
def test_every_example_question_names_real_lookups():
    named = {n for _, names in erp_tools.EXAMPLE_QUESTIONS for n in names}
    assert named <= set(erp_tools.LOOKUPS)
    assert len(erp_tools.EXAMPLE_QUESTIONS) >= 20
    assert any(len(names) > 1 for _, names in erp_tools.EXAMPLE_QUESTIONS)   # combined questions too


def test_examples_and_guidance_reach_the_model(app):
    app.config.update(ERP)
    with app.app_context():
        text = erp_tools.instructions()
    assert "How many guards do we have in Kisumu? -> services_at_location" in text
    assert "rank_customers + find_contracts" in text and "several lookups" in text


def test_every_lookup_is_declared_to_the_model():
    declared = {d.name for d in erp_tools.gemini_tool().function_declarations}
    assert declared == set(erp_tools.LOOKUPS) and len(declared) == 21


def test_rank_customers_by_services_and_value(app, fake_query):
    fake_query.queue += [[{"number": "C90001", "name": "Test Ltd", "service_items": 7, "service_groups": 2}],
                         [{"number": "C90002", "name": "Other Ltd", "active_contracts": 2,
                           "active_annual_amount": decimal.Decimal("500.25")}]]
    with app.app_context():
        a = erp_tools.rank_customers(group="alarm", limit="3")
        b = erp_tools.rank_customers(by="contract value", limit="999")
    assert "TOP 3" in fake_query.calls[0][0] and fake_query.calls[0][1]["glike"] == "%ALARM%"
    assert "TOP 25" in fake_query.calls[1][0] and "h.[Status] = 1" in fake_query.calls[1][0]   # capped, active only
    assert a["customers"][0]["service_items"] == 7 and b["ranked_by"] == "contract_value"
    assert b["customers"][0]["active_annual_amount"] == 500.25


@pytest.mark.parametrize("asked,used", [("city", "city"), ("branch", "responsibility_center"),
                                        ("salesman", "salesperson"), ("nonsense", "city")])
def test_customer_breakdown_understands_synonyms(app, fake_query, asked, used):
    with app.app_context():
        r = erp_tools.customer_breakdown(by=asked)
    assert r["by"] == used


def test_customer_breakdown_labels(app, fake_query):
    fake_query.queue += [[{"value": "", "label": None, "customers": 5, "service_items": 9},
                          {"value": 3, "label": None, "customers": 1, "service_items": 0}],
                         [{"n": 40}]]
    with app.app_context():
        r = erp_tools.customer_breakdown(by="blocked", limit="2")
    assert r["breakdown"][1]["value"] == "blocked for everything"
    assert r["groups"] == 40 and "2 largest of 40" in r["note"]


def test_services_at_location(app, fake_query):
    fake_query.queue += [[{"service_items": 4, "customers": 2}],
                         [{"group_code": "", "group_name": None, "items": 4}], [], []]
    with app.app_context():
        r = erp_tools.services_at_location("kisumu")
        short = erp_tools.services_at_location("k")
    assert fake_query.calls[0][1]["like"] == "%KISUMU%"
    assert r["service_items"] == 4 and r["by_group"][0]["group_code"] == "(no group)"
    assert "error" in short


def test_recent_changes_window_is_limited(app, fake_query):
    with app.app_context():
        erp_tools.recent_service_changes(days="5000", customer_no="c90001")
    sql, params = fake_query.calls[0]
    assert params["neg"] == -90 and params["cust"] == "C90001" and "$Service Item Log]" in sql


def test_customers_without_active_contract(app, fake_query):
    fake_query.queue += [[{"number": "C90003", "name": "Gap Ltd", "service_items": 12}], [{"n": 30}]]
    with app.app_context():
        r = erp_tools.customers_without_active_contract(min_services="5", limit="1")
    assert "NOT EXISTS" in fake_query.calls[0][0] and fake_query.calls[0][1]["m"] == 5
    assert r["customers_without_active_contract"] == 30 and "top 1 of 30" in r["note"]


def test_contract_trend_months(app, fake_query):
    fake_query.queue.append([{"y": 2030, "mo": 3, "contracts_started": 4, "signed": 1,
                              "annual_amount": decimal.Decimal("10.5")}])
    with app.app_context():
        r = erp_tools.contract_trend(months="6")
    assert fake_query.calls[0][1]["neg"] == -6
    assert r["per_month"] == [{"month": "2030-03", "contracts_started": 4, "signed": 1, "annual_amount": 10.5}]


def test_data_quality_sections(app, fake_query):
    fake_query.queue += [[{"total": 10, "without_group": 3}], [{"total": 5, "without_city": 1}],
                         [{"total": 2, "not_signed": 1}]]
    with app.app_context():
        r = erp_tools.data_quality()
    assert r["service_items"]["without_group"] == 3 and r["contracts"]["not_signed"] == 1


def test_contract_extra_fields(app, fake_query):
    fake_query.queue.append([{"contract_no": "SC90001", "type": 1, "status": 1, "service_period": "2\x07",
                              "invoice_period": 2, "payment_terms": "30 DAYS", "salesperson_code": "S1",
                              "salesperson_name": "Test Person"}])
    with app.app_context():
        c = erp_tools.find_contracts("SC90001")["contracts"][0]
    sql = fake_query.calls[0][0]
    assert "$Salesperson_Purchaser]" in sql and "$Responsibility Center]" in sql
    assert c["service_period"] == "2Y (2 years)" and c["invoice_period"] == "quarterly"


def test_contract_details_header_and_lines(app, fake_query):
    fake_query.queue += [
        [{"contract_no": "SC90001", "type": 1, "status": 1, "change_status": 1, "invoice_period": 0,
          "prepaid": 1, "invoice_after_service": 0, "combine_invoices": 0, "contract_lines_on_invoice": 1,
          "automatic_credit_memos": 0, "service_period": "1\x07", "contract_period": "",
          "price_update_period": "1\x07", "phone": "", "email": None, "customer_name": "Test Ltd"}],
        [{"line_no": 10000, "service_item_no": "SI1", "line_amount": decimal.Decimal("100.50"),
          "service_period": "1\x05", "credited": 0, "serial_no": ""},
         {"line_no": 20000, "service_item_no": "SI2", "line_amount": decimal.Decimal("50"), "credited": 1}],
    ]
    with app.app_context():
        r = erp_tools.contract_details("sc90001")
    head_sql, line_sql = fake_query.calls[0][0], fake_query.calls[1][0]
    assert fake_query.calls[0][1]["key"] == "SC90001" and "[Phone No_]" in head_sql
    assert "$Service Contract Line]" in line_sql
    c = r["contract"]
    assert c["change_status"] == "locked" and c["prepaid"] is True and c["invoice_period"] == "monthly"
    assert c["service_period"] == "1Y (1 year)" and "phone" not in c and "email" not in c   # empties dropped
    assert r["line_count"] == 2 and r["lines_total_amount"] == 150.5
    assert r["lines"][0]["service_period"] == "1M (1 month)" and "serial_no" not in r["lines"][0]
    json.dumps(r)


def test_contract_details_not_found(app, fake_query):
    with app.app_context():
        assert erp_tools.contract_details("NOPE")["found"] is False


def test_several_lookups_run_together_and_keep_their_order(app, monkeypatch):
    import threading
    import time as _time
    threads = set()

    def slow(name, args):
        threads.add(threading.get_ident())
        _time.sleep(0.3)
        return {"name": name}

    monkeypatch.setattr(erp_tools, "run_lookup", slow)
    names = ["find_customers", "blocked_customers", "rank_customers"]
    calls = [SimpleNamespace(name=n, args={}, id=n) for n in names]
    used = []
    with app.app_context():
        start = _time.monotonic()
        parts = ai_service._lookup_responses(calls, used)
        took = _time.monotonic() - start
    assert [p.function_response.name for p in parts] == names and used == names
    assert len(threads) == 3 and took < 0.8   # together, not one after another (0.9 s)


def test_timeout_counts_as_overloaded():
    assert ai_service._is_overloaded(TimeoutError("The read operation timed out"))


def test_backup_models_then_a_second_pass_when_all_are_busy(app, client, monkeypatch):
    fake, looked_up, conv = _setup(app, monkeypatch, client, "jane@idealdynamics.co.ke")
    app.config.update(GEMINI_FALLBACK_MODEL=" b1 , b2,m", GEMINI_BUSY_PAUSE_SECONDS=0)
    with app.app_context():
        assert ai_service._gemini_models() == ["m", "b1", "b2"]
    real, tried = fake._stream, []

    def busy_first_pass(**kw):
        tried.append(kw["model"])
        if len(tried) <= 3:
            raise RuntimeError("503 UNAVAILABLE: high demand")
        return real(**kw)

    fake.models.generate_content_stream = busy_first_pass
    res = client.post(f"/api/conversations/{conv['id']}/messages?stream=1",
                      headers={"X-Conversation-Token": conv["token"]},
                      json={"content": "How many services does Kenya Bank have?", "mode": "service"})
    done = [json.loads(line) for line in res.get_data(as_text=True).splitlines()][-1]
    assert tried[:4] == ["m", "b1", "b2", "m"]          # all three, then the main one again
    assert done["reply"]["content"].startswith("Kenya Bank (C00309)")


# ------------------------------------------------------------- roles per mode
def test_each_mode_gets_only_its_own_lookups():
    service = {d.name for d in erp_tools.gemini_tool(mode="service").function_declarations}
    sales = {d.name for d in erp_tools.gemini_tool(mode="sales").function_declarations}
    assert service == set(erp_tools.LOOKUPS)
    assert sales == erp_tools.SALES_LOOKUPS | erp_tools.GENERAL_TOOLS and sales < service
    assert not sales & {"customer_services", "service_item", "find_contracts", "contract_summary"}
    assert erp_tools.lookups_for("general") == set()


def test_sales_instructions_cover_customers_only(app):
    app.config.update(ERP)
    with app.app_context():
        sales = erp_tools.instructions(mode="sales")
        service = erp_tools.instructions(mode="service")
    assert "no quotations, sales orders or sales invoices" in sales
    assert "choose Service at the top of the chat" in sales
    assert "services_at_location" not in sales and "services_at_location" in service


def test_a_lookup_from_another_mode_is_refused(app, monkeypatch):
    ran = []
    monkeypatch.setattr(erp_tools, "run_lookup", lambda name, args: ran.append(name) or {"ok": 1})
    calls = [SimpleNamespace(name="customer_services", args={"customer": "C1"}, id="1")]
    used = []
    with app.app_context():
        parts = ai_service._lookup_responses(calls, used, "sales")
    assert ran == [] and used == []
    assert "Service" in parts[0].function_response.response["error"]


def test_the_same_lookup_runs_once(app, monkeypatch):
    ran = []
    monkeypatch.setattr(erp_tools, "run_lookup", lambda name, args: ran.append(name) or {"n": 3})
    call = lambda i: SimpleNamespace(name="blocked_customers", args={"limit": 5}, id=str(i))
    used, cache = [], {}
    with app.app_context():
        first = ai_service._lookup_responses([call(1), call(2)], used, "sales", cache)
        again = ai_service._lookup_responses([call(3)], used, "sales", cache)   # next round
    assert ran == ["blocked_customers"] and used == ["blocked_customers"]
    assert len(first) == 2 and again[0].function_response.response == {"n": 3}


def test_prompts_give_each_mode_its_role():
    p = ai_service.PROMPTS
    assert "Service assistant of AI in Ideal" in p["service"]
    assert "Sales assistant of AI in Ideal" in p["sales"]
    assert "General assistant of AI in Ideal" in p["general"]
    assert "That's a Sales question: choose Sales" in p["service"]
    assert "That's a Service question" in p["sales"]
    assert "choose General at the top of the chat" in p["service"]
    assert "choose Service at the top of the chat" in p["general"]
    assert "switch modes at the top of the chat" not in " ".join(p.values())


# ------------------------------------------------- busy Gemini, instant replies
def test_greetings_are_answered_without_the_ai(app, monkeypatch):
    def no_ai(*a, **kw):
        raise AssertionError("Gemini should not be called for a greeting")
    monkeypatch.setattr(ai_service, "_get_gemini_client", no_ai)
    app.config.update(AI_ENABLED=True, AI_PROVIDER="gemini")
    with app.app_context():
        for mode, who in (("service", "Service"), ("sales", "Sales"), ("general", "General")):
            events = list(ai_service.stream_reply([], "Hello!", mode=mode, erp_lookups=True))
            reply = events[-1][1]
            assert reply.reply.startswith("Hello! I'm the " + who + " assistant")
            assert len(reply.suggestions) == 3 and reply.source == "quick"
        assert ai_service.generate_reply([], "thank you", mode="sales").reply.startswith("You're welcome")
        assert ai_service.quick_reply("What can you do?", "service")


def test_real_questions_still_go_to_the_ai():
    for text in ("hello, how many customers are blocked?", "How do I log a service request?",
                 "thanks but that is wrong", "hi C00309"):
        assert ai_service.quick_reply(text, "service") is None
    assert ai_service.quick_reply("hello", "service", attachments=["photo"]) is None


def test_a_short_rate_limit_is_waited_out(app):
    exc = RuntimeError("429 RESOURCE_EXHAUSTED. Please retry in 12.5s. {'retryDelay': '12s'}")
    assert ai_service._retry_delay(exc) == 12.5
    assert ai_service._retry_delay(RuntimeError("503 UNAVAILABLE")) == 0
    app.config.update(GEMINI_BUSY_PAUSE_SECONDS=3, GEMINI_MAX_RETRY_WAIT_SECONDS=20)
    with app.app_context():
        assert ai_service._busy_pause(12.5) == 13.0
        assert ai_service._busy_pause(0) == 3
        assert ai_service._busy_pause(3600) == 3   # daily quota: waiting won't help


def test_busy_message_does_not_blame_the_erp():
    assert "ERP" not in ai_service.AI_BUSY and "again in a minute" in ai_service.AI_BUSY


# ------------------------------------------------- contract billing and roster
def test_contract_billing_for_one_contract(app, fake_query):
    import datetime as _dt
    fake_query.queue += [
        [{"invoice_count": 2, "amount_invoiced": 1500.5, "contracts": 1, "customers": 1,
          "first_invoice": _dt.datetime(2026, 1, 31), "last_invoice": _dt.datetime(2026, 2, 28)}],
        [{"y": 2026, "mo": 2, "invoices": 1, "amount_invoiced": 750.25},
         {"y": 2026, "mo": 1, "invoices": 1, "amount_invoiced": 750.25}],
        [{"date": _dt.datetime(2026, 2, 28), "invoice_no": "INV-2", "contract_no": "SC90001",
          "amount": 750.25, "invoice_period": "Month"}]]
    with app.app_context():
        r = erp_tools.contract_billing(contract_no=" sc90001 ", date_from="2026-01", date_to="2026-02")
    sql, params = fake_query.calls[0]
    assert "[IDEALDYNAMICS_PROP$Service Ledger Entry]" in sql and "[Entry Type] = 1" in sql
    assert "-SUM(s.[Amount (LCY)])" in sql                       # sales are stored negative
    assert params["c"] == "SC90001" and str(params["df"]) == "2026-01-01" and str(params["dt"]) == "2026-02-28"
    assert [m["month"] for m in r["per_month"]] == ["2026-01", "2026-02"]   # oldest first
    assert r["invoice_count"] == 2 and r["invoices"][0]["date"] == "2026-02-28"
    assert "top_contracts" not in r and "note" not in r
    json.dumps(r)


def test_contract_billing_for_everyone_lists_top_contracts(app, fake_query):
    fake_query.queue += [[{"invoice_count": 0, "amount_invoiced": None, "contracts": 0, "customers": 0,
                           "first_invoice": None, "last_invoice": None}], [], [], []]
    with app.app_context():
        r = erp_tools.contract_billing(date_from="not a date")
    assert len(fake_query.calls) == 4 and "invoices" not in r
    assert "contracts_by_amount" in r and "customers_by_amount" in r and r["period"] == "all time"
    assert "GROUP BY s.[Customer No_]" in fake_query.calls[3][0]
    assert "Customer]" in fake_query.calls[2][0] and r["note"].startswith("No posted contract invoices")
    assert str(fake_query.calls[0][1]["df"]) == "1753-01-02"      # bad date -> no lower limit


def test_date_arguments():
    assert str(erp_tools._date_arg("2026-02", end=True)) == "2026-02-28"
    assert str(erp_tools._date_arg("2026-12", end=True)) == "2026-12-31"
    assert str(erp_tools._date_arg("2026-03-15")) == "2026-03-15"
    assert erp_tools._date_arg("2026-13") is None and erp_tools._date_arg("next week") is None


def test_staff_roster_counts_without_names(app, fake_query):
    fake_query.queue += [[{"staff": 3, "shifts": 6, "hours": 72}],
                         [{"resource_group": "GRP_A", "staff": 3, "hours": 72}], [], [{"first_day": None,
                                                                                       "last_day": None}]]
    with app.app_context():
        r = erp_tools.staff_roster("2026-12-07", "2026-12-01", "grp_a")
    sql, params = fake_query.calls[0]
    assert "[IDEALDYNAMICS_PROP$Time Sheet Detail]" in sql and params["g"] == "GRP_A"
    assert str(params["df"]) == "2026-12-01" and str(params["dt"]) == "2026-12-07"   # swapped back
    assert not any("Name" in s for s, _ in fake_query.calls)    # never reads staff names
    assert r["staff"] == 3 and "can't be counted per site" in r["note"]


def test_billing_and_roster_are_service_only(app):
    assert {"contract_billing", "staff_roster"} <= erp_tools.lookups_for("service")
    assert not {"contract_billing", "staff_roster"} & erp_tools.lookups_for("sales")
    app.config.update(ERP)
    with app.app_context():
        text = erp_tools.instructions(mode="service")
    assert "contract_billing" in text and "contract_profitability" in text
    assert "time sheets don't record the" not in text and "isn't a decline" in text
    assert "profit_available is false" in text
    assert "Today is 20" in text


def test_answer_rules_for_partial_and_revenue_questions(app):
    app.config.update(ERP)
    with app.app_context():
        text = erp_tools.instructions(mode="service")
    assert "Answer what you can, straight away" in text and "don't ask \"would you like" in text
    assert "means what was invoiced (contract_billing)" in text
    assert "Never present the period the user asked about as a contract's dates" in text



class MadeUpGemini(LookupGemini):
    """First answers with invented "ERP" figures; once told to look up first, does so."""
    def _stream(self, **kw):
        self.calls.append(kw)
        last = kw["contents"][-1].parts[0]
        def say(text):
            part = SimpleNamespace(function_call=None, text=text, thought=False)
            return iter([SimpleNamespace(text=text, candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))])])
        if len(self.calls) == 1:
            return say("According to the ERP, we invoiced 16,845,210.00 across 322 invoices.")
        if getattr(last, "text", None) == ai_service.LOOKUP_FIRST:
            call = SimpleNamespace(name="contract_billing", args={"date_from": "2026-06"}, id="c1")
            part = SimpleNamespace(function_call=call, text=None, thought=False)
            return iter([SimpleNamespace(text=None, candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))])])
        return say("Per the ERP, 123,456.78 was invoiced across 6 invoices.")


def test_made_up_erp_figures_are_replaced_by_looked_up_ones(app, client, monkeypatch):
    _, looked_up, conv = _setup(app, monkeypatch, client, "jane@idealdynamics.co.ke")
    fake = MadeUpGemini()
    monkeypatch.setattr(ai_service, "_get_gemini_client", lambda: fake)
    res = client.post(f"/api/conversations/{conv['id']}/messages?stream=1",
                      headers={"X-Conversation-Token": conv["token"]},
                      json={"content": "Compare June and July billing", "mode": "service"})
    events = [json.loads(line) for line in res.get_data(as_text=True).splitlines()]
    kinds = [e["type"] for e in events]
    assert kinds.count("reset") == 1 and looked_up == [("contract_billing", {"date_from": "2026-06"})]
    assert events[-1]["reply"]["content"].startswith("Per the ERP, 123,456.78")
    assert "16,845,210" not in events[-1]["reply"]["content"]


def test_what_counts_as_an_unsupported_erp_claim():
    assert ai_service._unsupported_erp_claim("According to the ERP, 322 invoices were posted.")
    assert not ai_service._unsupported_erp_claim("Profit can't be worked out from the ERP.")
    assert not ai_service._unsupported_erp_claim("Step 1: open the Service module.")
    made_up = "Customers by town:\n1. Nairobi: 84\n2. Mombasa: 42\n3. Kisumu: 35"
    assert ai_service._unsupported_erp_claim(made_up)
    assert ai_service._unsupported_erp_claim("Kenya Bank has 265 services.")
    assert ai_service._unsupported_erp_claim("The balance is 1,250,000.00.")
    how_to = ("To create a service order:\n1. Open the Service module.\n2. Choose New.\n"
              "3. Pick the customer and save. It takes about 2 minutes.")
    assert not ai_service._unsupported_erp_claim(how_to)
    assert not ai_service._unsupported_erp_claim("Choose a period: 1 to 12 months, or Step 3: save.")



# ------------------------------------------------------- read any table
@pytest.fixture
def tables(app, fake_query, monkeypatch):
    erp_tools._tables_cache.update(at=0.0, company=None, tables=[])
    monkeypatch.setattr(erp, "company_tables", lambda with_rows_only=False: [
        {"table": "Customer", "row_count": 5}, {"table": "Service Item", "row_count": 9},
        {"table": "Payroll Transaction Ledger", "row_count": 7}, {"table": "Employee", "row_count": 3},
        {"table": "Empty Table", "row_count": 0}])
    monkeypatch.setattr(erp, "table_columns", lambda t, company=None: [
        {"column_name": "timestamp", "type": "timestamp"}, {"column_name": "No_", "type": "nvarchar"},
        {"column_name": "Name", "type": "nvarchar"}, {"column_name": "Social Security No_", "type": "nvarchar"}])
    return fake_query


def test_list_tables_hides_private_ones_unless_admin(app, tables):
    with app.app_context():
        r = erp_tools.list_tables()
        assert [t["table"] for t in r["tables"]] == ["Customer", "Service Item"]
        assert "2 private" in r["note"]
        token = erp_tools.FULL_ACCESS.set(True)
        try:
            assert len(erp_tools.list_tables()["tables"]) == 4
        finally:
            erp_tools.FULL_ACCESS.reset(token)
        assert erp_tools.list_tables("service")["tables"] == [{"table": "Service Item", "rows": 9}]


def test_describe_table_leaves_out_private_columns(app, tables):
    with app.app_context():
        r = erp_tools.describe_table("customer")
        assert [c["column"] for c in r["columns"]] == ["No_", "Name"]
        assert "private" in erp_tools.describe_table("Employee")["error"]
        assert "list_tables" in erp_tools.describe_table("Nope")["error"]


def test_run_query_expands_company_tables(app, tables):
    tables.queue.append([{"No_": "C1", "Name": "Test Ltd", "Social Security No_": "x", "timestamp": b"\x00"}])
    with app.app_context():
        r = erp_tools.run_query("SELECT TOP 5 c.* FROM {Customer} c ORDER BY c.[Name];")
    sql = tables.calls[-1][0]
    assert "FROM [IDEALDYNAMICS_PROP$Customer] c" in sql and not sql.endswith(";")
    assert r["rows"] == [{"No_": "C1", "Name": "Test Ltd"}] and "Social Security No_" in r["note"]


@pytest.mark.parametrize("sql", [
    "SELECT * FROM [IDEALDYNAMICS_PROP$Customer]",            # raw company table
    "SELECT * FROM {Customer} c JOIN dbo.Users u ON 1=1",      # another table
    "SELECT name FROM sys.tables",                              # system tables
    "SELECT * FROM OtherDb..Customer",                          # another database
    "SELECT * FROM OPENROWSET('SQLNCLI', 'x', 'y')",            # external data
    "SELECT * FROM {Customer}; DROP TABLE x",                   # second statement
    "SELECT @@VERSION FROM {Customer}",
    "SELECT [Social Security No_] AS x FROM {Customer}",        # private column, renamed
    "SELECT * FROM {Payroll Transaction Ledger}",               # private table
    "SELECT * FROM {No Such Table}",
    "SELECT 1",
])
def test_run_query_refuses_anything_outside_the_company(app, tables, sql):
    with app.app_context():
        r = erp_tools.run_query(sql)
    assert "error" in r and not tables.calls


def test_admin_can_read_payroll(app, tables):
    tables.queue.append([{"total": 1}])
    with app.app_context():
        token = erp_tools.FULL_ACCESS.set(True)
        try:
            r = erp_tools.run_query("SELECT SUM([Amount]) AS total FROM {Payroll Transaction Ledger}")
        finally:
            erp_tools.FULL_ACCESS.reset(token)
    assert r["rows"] == [{"total": 1}] and "[IDEALDYNAMICS_PROP$Payroll Transaction Ledger]" in tables.calls[-1][0]


def test_common_table_expressions_are_allowed(app, tables):
    tables.queue.append([{"n": 2}])
    with app.app_context():
        r = erp_tools.run_query("WITH x AS (SELECT [No_] FROM {Customer}) SELECT COUNT(*) AS n FROM x")
    assert r["rows"] == [{"n": 2}]


def test_query_mistakes_come_back_to_the_model(app, tables, monkeypatch):
    def broken(sql, params=None, limit=200):
        raise RuntimeError("[Microsoft][ODBC Driver 17 for SQL Server][SQL Server]Invalid column name 'Nme'. (207) (SQLExecDirectW)")
    monkeypatch.setattr(erp, "query", broken)
    with app.app_context():
        r = erp_tools.run_query("SELECT [Nme] FROM {Customer}")
    assert r["error"].startswith("The query failed: Invalid column name 'Nme'.")


def test_admins_get_full_erp_access(app, client, monkeypatch):
    from app.routes import chat
    from app.models import User
    app.config.update(ERP, ADMIN_EMAILS="boss@idealdynamics.co.ke", REQUIRE_EMAIL_VERIFICATION=False)
    with app.app_context():
        from app.extensions import db
        for email in ("boss@idealdynamics.co.ke", "staff@idealdynamics.co.ke", "x@gmail.com"):
            db.session.add(User(name="U", email=email, password_hash="x", email_verified=True))
        db.session.commit()
        ids = {u.email: u.id for u in User.query.all()}
        conv = lambda email: SimpleNamespace(user_id=ids[email])
        assert chat._erp_allowed(conv("boss@idealdynamics.co.ke")) == "full"
        assert chat._erp_allowed(conv("staff@idealdynamics.co.ke")) == "standard"
        assert chat._erp_allowed(conv("x@gmail.com")) is False


def test_lookups_run_with_the_users_access_level(app, monkeypatch):
    seen = []
    monkeypatch.setattr(erp_tools, "run_lookup", lambda n, a: seen.append(erp_tools.FULL_ACCESS.get()) or {})
    calls = [SimpleNamespace(name="list_tables", args={}, id="1")]
    with app.app_context():
        ai_service._lookup_responses(calls, [], "service", None, True)
        ai_service._lookup_responses(calls, [], "service", None, False)
    assert seen == [True, False] and erp_tools.FULL_ACCESS.get() is False


def test_instructions_know_whether_the_user_is_an_admin(app):
    app.config.update(ERP)
    with app.app_context():
        admin = erp_tools.instructions(mode="service", full_access=True)
        staff = erp_tools.instructions(mode="service")
    assert "talking to is an admin" in admin and " {Payroll Transaction Ledger}," in admin
    assert "talking to isn't an admin" in staff and "only admins can see that data" in staff
    assert "never send it to General" in staff and "never\nwith a $" in staff


def test_data_quality_finds_active_contracts_never_invoiced(app, fake_query):
    fake_query.queue += [[{"total": 1}], [{"total": 2}], [{"total": 3}], [{"n": 1}],
                         [{"contract_no": "SC90001", "customer_no": "C1", "customer_name": "Test",
                           "starting_date": None, "annual_amount": 10}]]
    with app.app_context():
        r = erp_tools.data_quality()
    assert "NOT EXISTS" in fake_query.calls[3][0] and "[Entry Type] = 1" in fake_query.calls[3][0]
    assert r["contracts"]["active_never_invoiced"] == 1
    assert r["active_contracts_never_invoiced"][0]["contract_no"] == "SC90001"


# ------------------------------------------------------------ profitability
def _profit_rows():
    import datetime as _dt
    revenue = [{"contract_no": "SC00132", "rev_0": decimal.Decimal("668345.49"), "rev_1": 0},
               {"contract_no": "SC00500", "rev_0": 100, "rev_1": 100}]
    costs = [{"contract_no": "SC00132", "cost_0": 40000, "staff_0": 4, "nopay_0": 0,
              "cost_1": 45000, "staff_1": 4, "nopay_1": 1},
             {"contract_no": "SC00500", "cost_0": 30, "staff_0": 1, "nopay_0": 0,
              "cost_1": 20, "staff_1": 1, "nopay_1": 0}]
    headers = [{"contract_no": "SC00132", "customer_no": "C1", "customer_name": "ANIL D. DERONDRA",
                "invoice_period": 2, "annual_amount": 1200000, "status": 1,
                "starting_date": _dt.datetime(2025, 1, 1), "expiration_date": _dt.datetime(1753, 1, 1),
                "next_invoice_date": _dt.datetime(2026, 9, 1)},
               {"contract_no": "SC00500", "customer_no": "C2", "customer_name": "Monthly Ltd",
                "invoice_period": 0, "annual_amount": 1200, "status": 1,
                "starting_date": _dt.datetime(2025, 1, 1), "expiration_date": _dt.datetime(1753, 1, 1),
                "next_invoice_date": _dt.datetime(2026, 8, 1)},
               {"contract_no": "SC00999", "customer_no": "C3", "customer_name": "Idle Ltd",
                "invoice_period": 4, "annual_amount": 0, "status": 1,
                "starting_date": _dt.datetime(2025, 1, 1), "expiration_date": _dt.datetime(1753, 1, 1),
                "next_invoice_date": None}]
    coverage = [{"lines": 900, "with_contract": 120, "contracts": 2}]
    on_sheets = [{"contract_no": "SC00132", "lines": 100}, {"contract_no": "SC00500", "lines": 20}]
    return [revenue, costs, headers, coverage, on_sheets]


def test_profitability_is_admins_only(app, fake_query):
    with app.app_context():
        r = erp_tools.contract_profitability(date_from="2026-06", date_to="2026-07")
    assert "only admins" in r["error"] and fake_query.calls == []


def test_profitability_compares_months_and_flags_declines(app, fake_query):
    fake_query.queue += _profit_rows()
    token = erp_tools.FULL_ACCESS.set(True)
    try:
        with app.app_context():
            r = erp_tools.contract_profitability(date_from="2026-06", date_to="2026-07")
    finally:
        erp_tools.FULL_ACCESS.reset(token)
    assert r["months"] == ["2026-06", "2026-07"] and r["period"] == "2026-06-01 to 2026-07-31"
    rev_sql, cost_sql, head_sql, cov_sql, _ = (c[0] for c in fake_query.calls)
    assert "[Contract Invoice Period]" in rev_sql and "with_contract" in cov_sql
    assert r["profit_available"] is True and r["time_sheets"]["lines_with_a_contract_number"] == 120
    assert "YEAR(s.[Posting Date]) = 2026 AND MONTH(s.[Posting Date]) = 6" in rev_sql
    assert "$Payroll Transaction Ledger]" in cost_sql and "$Time Sheet Detail]" in cost_sql
    assert "x.y = 2026 AND x.m = 7" in cost_sql and "$Service Contract Header]" in head_sql

    by_no = {c["contract_no"]: c for c in r["contracts"]}
    assert "SC00999" not in by_no            # nothing earned or spent: left out
    q = by_no["SC00132"]                     # billed quarterly: monthly value, not the invoice
    assert q["billed"] == "quarterly" and q["revenue_basis"] == "monthly contract value"
    assert [m["revenue"] for m in q["months"]] == [100000.0, 100000.0]
    assert [m["invoiced"] for m in q["months"]] == [668345.49, 0.0]
    assert [m["profit"] for m in q["months"]] == [60000.0, 55000.0]
    assert q["trend"] == "declined" and q["profit_change"] == -5000.0 and "understated" in q["note"]
    mth = by_no["SC00500"]                   # monthly-billed: what was invoiced
    assert mth["revenue_basis"] == "invoiced" and [m["profit"] for m in mth["months"]] == [70.0, 80.0]
    assert mth["trend"] == "improved"
    assert r["declined"] == ["SC00132"] and r["contracts"][0]["contract_no"] == "SC00132"
    assert r["totals_per_month"][0] == {"month": "2026-06", "revenue": 100100.0, "staff_cost": 40030.0,
                                        "profit": 60070.0, "margin_percent": 60.0}
    assert any("without payroll" in n for n in r["notes"])
    json.dumps(r)


def test_profitability_needs_admin_in_lookup_runner(app, fake_query):
    with app.app_context():
        r = erp_tools.run_lookup("contract_profitability", {"date_from": "2026-06"})
    assert "only admins" in r["error"]


def test_billing_comparison_carries_billing_cycles(app, fake_query):
    import datetime as _dt
    fake_query.queue += [
        [{"invoice_count": 3, "amount_invoiced": 900, "contracts": 2, "customers": 2,
          "first_invoice": _dt.datetime(2026, 6, 30), "last_invoice": _dt.datetime(2026, 7, 31)}],
        [{"y": 2026, "mo": 7, "invoices": 1, "amount_invoiced": 100},
         {"y": 2026, "mo": 6, "invoices": 2, "amount_invoiced": 800}],
        [{"contract_no": "SC00132", "customer_no": "C1", "customer_name": "A", "invoices": 1,
          "amount_invoiced": 700, "last_invoice": _dt.datetime(2026, 6, 30)}],
        [],
        [{"contract_no": "SC00132", "y": 2026, "mo": 6, "amount_invoiced": 700}],
        [{"contract_no": "SC00132", "invoice_period": 2, "next_invoice_date": _dt.datetime(2026, 9, 30)}]]
    with app.app_context():
        r = erp_tools.contract_billing(date_from="2026-06", date_to="2026-07")
    assert r["contracts_by_amount"][0]["billed"] == "quarterly"
    assert r["contracts_by_amount"][0]["next_invoice_date"] == "2026-09-30"
    assert r["billing_cycles"] == {"SC00132": "quarterly"} and "isn't a drop" in r["billing_note"]


def test_profitability_without_linked_costs_says_so_and_flags_no_declines(app, fake_query):
    """What happened on the live data: no time-sheet costs, invoices in June only."""
    import datetime as _dt
    revenue = [{"contract_no": "SC00132", "rev_0": decimal.Decimal("668345.49"), "rev_1": 0,
                "covers_first": "01/06/26..31/08/26", "covers_last": "01/06/26..31/08/26"},
               {"contract_no": "SC00083", "rev_0": decimal.Decimal("7916.67"), "rev_1": decimal.Decimal("7916.67"),
                "covers_first": None, "covers_last": None}]
    headers = [{"contract_no": n, "customer_no": "C", "customer_name": "X", "invoice_period": 0,
                "annual_amount": 0, "status": 1, "starting_date": _dt.datetime(2025, 1, 1),
                "expiration_date": _dt.datetime(1753, 1, 1), "next_invoice_date": None}
               for n in ("SC00132", "SC00083")]
    fake_query.queue += [revenue, [], headers, [{"lines": 5000, "with_contract": 0, "contracts": 0}], []]
    token = erp_tools.FULL_ACCESS.set(True)
    try:
        with app.app_context():
            r = erp_tools.contract_profitability(date_from="2026-06", date_to="2026-07")
    finally:
        erp_tools.FULL_ACCESS.reset(token)
    assert r["profit_available"] is False and r["declined"] == []
    assert r["notes"][0].startswith("PROFIT CAN'T BE WORKED OUT") and "Of 5000 time-sheet lines" in r["notes"][0]
    assert "0 carry a contract number" in r["notes"][0]
    by_no = {c["contract_no"]: c for c in r["contracts"]}
    assert by_no["SC00132"]["trend"].startswith("not comparable")
    assert by_no["SC00132"]["months_without_invoice"] == ["2026-07"]
    assert by_no["SC00132"]["invoices_cover"] == ["01/06/26..31/08/26"]
    assert by_no["SC00083"]["trend"] == "no change" and r["not_comparable"] == ["SC00132"]
    json.dumps(r)


def test_invoice_due_but_not_posted_is_a_real_drop(app, fake_query):
    """The live case: billed monthly, invoiced in June, next invoice date still 31 July."""
    import datetime as _dt
    revenue = [{"contract_no": "SC00132", "rev_0": decimal.Decimal("668345.49"), "rev_1": 0,
                "covers_first": None, "covers_last": None},
               {"contract_no": "SC00172", "rev_0": 0, "rev_1": decimal.Decimal("53062.50"),
                "covers_first": None, "covers_last": None}]
    head = lambda no, due: {"contract_no": no, "customer_no": "C", "customer_name": "X", "invoice_period": 0,
                            "annual_amount": 0, "status": 1, "starting_date": _dt.datetime(2025, 1, 1),
                            "expiration_date": _dt.datetime(1753, 1, 1), "next_invoice_date": due}
    headers = [head("SC00132", _dt.datetime(2026, 7, 31)), head("SC00172", _dt.datetime(2026, 8, 1))]
    fake_query.queue += [revenue, [], headers, [{"lines": 0, "with_contract": 0, "contracts": 0}], []]
    token = erp_tools.FULL_ACCESS.set(True)
    try:
        with app.app_context():
            r = erp_tools.contract_profitability(date_from="2026-06", date_to="2026-07")
    finally:
        erp_tools.FULL_ACCESS.reset(token)
    by_no = {c["contract_no"]: c for c in r["contracts"]}
    missed = by_no["SC00132"]
    assert missed["invoice_due_but_not_posted"] == ["2026-07"]
    assert missed["trend"].startswith("declined: an invoice that was due")
    assert missed["invoicing_overdue_since"] == "2026-07-31"
    later = by_no["SC00172"]   # nothing invoiced in June, but its next invoice is 1 August
    assert "invoice_due_but_not_posted" not in later and later["trend"].startswith("not comparable")
    assert r["invoices_due_but_not_posted"] == ["SC00132"]


def test_billing_flags_overdue_invoicing(app, fake_query):
    import datetime as _dt
    fake_query.queue += [
        [{"invoice_count": 1, "amount_invoiced": 700, "contracts": 1, "customers": 1,
          "first_invoice": _dt.datetime(2026, 6, 30), "last_invoice": _dt.datetime(2026, 6, 30)}],
        [{"y": 2026, "mo": 6, "invoices": 1, "amount_invoiced": 700}],
        [{"contract_no": "SC00132", "customer_no": "C1", "customer_name": "A", "invoices": 1,
          "amount_invoiced": 700, "last_invoice": _dt.datetime(2026, 6, 30)}],
        [],
        [{"contract_no": "SC00132", "invoice_period": 0, "next_invoice_date": _dt.datetime(2026, 7, 31)}]]
    with app.app_context():
        r = erp_tools.contract_billing(date_from="2026-06", date_to="2026-07")
    row = r["contracts_by_amount"][0]
    assert row["invoicing_overdue_since"] == "2026-07-31" and row["billed"] == "monthly"


class WrongFigureGemini(LookupGemini):
    """Looks up a contract, gives a made-up total, then corrects it when told."""
    def _stream(self, **kw):
        self.calls.append(kw)
        def say(text):
            part = SimpleNamespace(function_call=None, text=text, thought=False)
            return iter([SimpleNamespace(text=text, candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))])])
        if len(self.calls) == 1:
            call = SimpleNamespace(name="contract_details", args={"contract_no": "SC90011"}, id="c1")
            part = SimpleNamespace(function_call=call, text=None, thought=False)
            return iter([SimpleNamespace(text=None, candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))])])
        if len(self.calls) == 2:
            return say("SI9001 is 48,500 and SI9003 is 3,500: 52,000 in total.")
        return say("SI9001 is 45,000 and SI9003 is 3,500: 48,500 in total.")


def test_answer_with_figures_not_in_the_data_is_rewritten(app, client, monkeypatch):
    _, looked_up, conv = _setup(app, monkeypatch, client, "jane@idealdynamics.co.ke")
    fake = WrongFigureGemini()
    monkeypatch.setattr(ai_service, "_get_gemini_client", lambda: fake)
    monkeypatch.setattr(erp_tools, "run_lookup", lambda name, args: {
        "lines": [{"service_item_no": "SI9001", "line_amount": 45000},
                  {"service_item_no": "SI9003", "line_amount": 3500}], "lines_total_amount": 48500})
    res = client.post(f"/api/conversations/{conv['id']}/messages?stream=1",
                      headers={"X-Conversation-Token": conv["token"]},
                      json={"content": "Prices on contract SC90011?", "mode": "service"})
    events = [json.loads(line) for line in res.get_data(as_text=True).splitlines()]
    assert [e["type"] for e in events].count("reset") == 1 and len(fake.calls) == 3
    assert "52,000" in fake.calls[2]["contents"][-1].parts[0].text      # told what was wrong
    assert events[-1]["reply"]["content"] == "SI9001 is 45,000 and SI9003 is 3,500: 48,500 in total."
