"""Documents: download an answer as PDF/Word/Excel/text, files the AI makes on request,
converting uploads, and Word/Excel uploads."""
import io
import json
from types import SimpleNamespace

import pytest
from docx import Document as Word
from openpyxl import Workbook, load_workbook
from pypdf import PdfReader

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.services import ai_service, documents

REPORT = """# Open requests

Requests still open on **10 Dec**.

| Technician | Open | Value (KES) |
|---|---|---|
| Jane | 4 | 12,500.50 |
| Peter | 2 | 3,000 |

- Check SLA dates
- Call the customer
"""


def _png():
    from PIL import Image   # installed with fpdf2
    out = io.BytesIO()
    Image.new("RGB", (40, 30), "navy").save(out, "PNG")
    return out.getvalue()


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


class FakeGemini:
    def __init__(self, reply):
        self.calls = []
        self.reply = reply
        self.models = SimpleNamespace(generate_content=self._gen)

    def _gen(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(text=json.dumps({
            "reply": self.reply, "intent": "question", "sentiment": "neutral",
            "escalate": False, "ticket_subject": ""}))


def _ai(app, monkeypatch, reply=REPORT):
    app.config.update(AI_ENABLED=True, AI_PROVIDER="gemini")
    fake = FakeGemini(reply)
    monkeypatch.setattr(ai_service, "_get_gemini_client", lambda: fake)
    return fake


def _chat(client):
    conv = client.post("/api/conversations", json={}).get_json()
    return conv, {"X-Conversation-Token": conv["token"]}


def _send(client, conv, h, content="", files=()):
    if files:
        data = {"content": content, "files": [(io.BytesIO(b), n) for n, b in files]}
        return client.post(f"/api/conversations/{conv['id']}/messages", data=data, headers=h,
                           content_type="multipart/form-data")
    return client.post(f"/api/conversations/{conv['id']}/messages", json={"content": content},
                       headers=h)


def _pdf_text(data):
    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(data)).pages)


# ------------------------------------------------------------------ parsing
def test_blocks_and_requested_formats():
    kinds = [k for k, _ in documents.parse_blocks(REPORT)]
    assert kinds == ["heading", "para", "table", "bullets"]
    assert documents.has_table(REPORT) and not documents.has_table("just text")
    asks = {"Can you make this a PDF?": "pdf", "export it to Excel please": "xlsx",
            "send it as a word document": "docx", "give me a text file": "txt",
            "what is a pdf": None, "hello": None, "how do I log a request?": None}
    for message, fmt in asks.items():
        assert documents.requested_format(message) == fmt, message


def test_file_names_come_from_the_question():
    names = {"Make a PDF of how to log a new service request": "How to log a new service request",
             "export the open requests to excel": "Open requests",
             "send me a word document about warranty claims please": "Warranty claims",
             "Can you make this a PDF?": "", "give it to me as a text file": ""}
    for question, title in names.items():
        assert documents.title_from_question(question) == title, question
    # Nothing usable in the question: the answer's heading names the file.
    assert documents.export_text(REPORT, "pdf", question="as a PDF").filename == "Open-requests.pdf"


def test_every_format_renders():
    for fmt in documents.FORMATS:
        doc = documents.export_text(REPORT, fmt)
        assert doc.filename == f"Open-requests{documents.FORMATS[fmt][1]}" and doc.data
    assert "Jane" in _pdf_text(documents.export_text(REPORT, "pdf").data)
    word = Word(io.BytesIO(documents.export_text(REPORT, "docx").data))
    assert word.tables[0].cell(1, 0).text == "Jane"
    sheet = load_workbook(io.BytesIO(documents.export_text(REPORT, "xlsx").data)).active
    assert list(sheet.values)[1] == ("Jane", 4, 12500.5)   # numbers stay numbers
    txt = documents.export_text(REPORT, "txt").data.decode()
    assert "**" not in txt and "Open requests" in txt


# ------------------------------------------------------- download an answer
def test_download_an_answer(app, client, monkeypatch):
    _ai(app, monkeypatch)
    conv, h = _chat(client)
    reply = _send(client, conv, h, "which requests are open?").get_json()["reply"]
    url = f"/api/conversations/{conv['id']}/messages/{reply['id']}/export"

    res = client.get(f"{url}?format=pdf", headers=h)
    assert res.status_code == 200 and res.mimetype == "application/pdf"
    # Named after the question it answers.
    assert "Which-requests-are-open.pdf" in res.headers["Content-Disposition"]
    assert "Peter" in _pdf_text(res.data)
    assert client.get(f"{url}?format=docx", headers=h).status_code == 200
    assert client.get(f"{url}?format=exe", headers=h).status_code == 400
    # Only that chat's owner (or an agent) can download it.
    assert client.get(f"{url}?format=pdf").status_code == 401
    _, other = _chat(client)
    assert client.get(f"{url}?format=pdf", headers=other).status_code == 401


# --------------------------------------------------- the AI makes the file
def test_asking_for_a_pdf_attaches_one_to_the_answer(app, client, monkeypatch):
    fake = _ai(app, monkeypatch)
    conv, h = _chat(client)
    body = _send(client, conv, h, "Make a PDF report of open requests").get_json()
    # The AI was told the app makes the file, so it writes the document itself.
    asked = fake.calls[0]["contents"][-1].parts[-1].text
    assert "PDF file" in asked and "never say you can't create files" in asked
    files = body["reply"]["attachments"]
    assert len(files) == 1 and files[0]["filename"] == "Open-requests.pdf"
    pdf = client.get(f"/api/attachments/{files[0]['id']}", headers=h)
    assert pdf.status_code == 200 and "Jane" in _pdf_text(pdf.data)

    # The next question doesn't send that PDF back to the AI.
    _send(client, conv, h, "thanks, who has the most?")
    earlier = fake.calls[1]["contents"]
    assert all(not getattr(p, "inline_data", None) for c in earlier for p in c.parts)


def test_asking_for_excel_while_streaming(client):
    # Offline (no AI key): the help-article answer still comes as the file asked for.
    conv, h = _chat(client)
    res = client.post(f"/api/conversations/{conv['id']}/messages?stream=1",
                      json={"content": "export how to log a service request to excel"}, headers=h)
    done = [json.loads(line) for line in res.data.decode().splitlines()][-1]
    assert done["type"] == "done"
    att = done["reply"]["attachments"][0]
    assert att["filename"].endswith(".xlsx")
    data = client.get(f"/api/attachments/{att['id']}", headers=h).data
    assert load_workbook(io.BytesIO(data)).active.max_row >= 1


def test_a_normal_question_gets_no_file(app, client, monkeypatch):
    _ai(app, monkeypatch, reply="Open the Service module.")
    conv, h = _chat(client)
    assert _send(client, conv, h, "how do I log a request?").get_json()["reply"]["attachments"] == []


# --------------------------------------------------------- convert uploads
def _docx_bytes():
    doc = Word()
    doc.add_heading("Site visit", 1)
    doc.add_paragraph("Replaced the pump.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Part", "Qty"
    table.cell(1, 0).text, table.cell(1, 1).text = "Pump", "1"
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _xlsx_bytes():
    wb = Workbook()
    wb.active.append(["Item", "Price"])
    wb.active.append(["Filter", 450])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_convert_uploaded_files(app, client):
    conv, h = _chat(client)
    sent = _send(client, conv, h, "convert these", files=[
        ("visit.docx", _docx_bytes()), ("prices.csv", b"Item,Price\nFilter,450\n"),
        ("photo.png", _png())]).get_json()
    atts = {a["filename"]: a for a in sent["user_message"]["attachments"]}
    assert atts["visit.docx"]["convert_to"] == ["pdf", "txt", "md"]
    assert atts["prices.csv"]["convert_to"] == ["xlsx", "pdf", "docx"]
    assert atts["photo.png"]["convert_to"] == ["pdf", "docx"]

    def convert(name, fmt):
        return client.get(f"/api/attachments/{atts[name]['id']}/convert?format={fmt}", headers=h)

    pdf = convert("visit.docx", "pdf")
    assert pdf.status_code == 200 and "visit.pdf" in pdf.headers["Content-Disposition"]
    assert "Replaced the pump" in _pdf_text(pdf.data) and "Pump" in _pdf_text(pdf.data)
    sheet = load_workbook(io.BytesIO(convert("prices.csv", "xlsx").data)).active
    assert list(sheet.values) == [("Item", "Price"), ("Filter", 450)]
    assert convert("photo.png", "pdf").data.startswith(b"%PDF")
    assert convert("photo.png", "xlsx").status_code == 400     # not offered for images
    assert client.get(f"/api/attachments/{atts['visit.docx']['id']}/convert?format=pdf"
                      ).status_code == 401


def test_word_and_excel_uploads_reach_the_ai_as_text(app, client, monkeypatch):
    fake = _ai(app, monkeypatch, reply="Got it.")
    conv, h = _chat(client)
    res = _send(client, conv, h, "summarise", files=[("visit.docx", _docx_bytes()),
                                                     ("prices.xlsx", _xlsx_bytes())])
    assert res.status_code == 201
    parts = fake.calls[0]["contents"][-1].parts
    assert "Replaced the pump" in parts[0].text and "| Pump | 1 |" in parts[0].text
    assert "| Filter | 450 |" in parts[1].text


def test_fake_office_files_are_rejected(client):
    conv, h = _chat(client)
    res = _send(client, conv, h, files=[("report.docx", b"not really a zip")])
    assert res.status_code == 400 and "isn't a valid docx file" in res.get_json()["error"]


def test_excel_from_an_answer_without_tables():
    import io as _io
    from openpyxl import load_workbook
    from app.services.documents import to_xlsx
    text = ("Here is the revenue comparison.\n\n### Contract SC00132 (ANIL D. DERONDRA)\n"
            "- 2026-06 revenue: 668,345.49\n- 2026-07 revenue: 0\n- Trend: **not comparable**\n\n"
            "### Totals\n- Margin: 40%\nSee https://example.test/x for more.")
    ws = load_workbook(_io.BytesIO(to_xlsx(text, "Revenue"))).active
    rows = [[c for c in r if c is not None] for r in ws.iter_rows(values_only=True)]
    assert ws.title == "Answer"
    assert rows[0] == ["Here is the revenue comparison."]
    assert rows[1] == [] and rows[2] == ["Contract SC00132 (ANIL D. DERONDRA)"]
    assert ws["A3"].font.bold
    assert rows[3] == ["2026-06 revenue", 668345.49] and rows[4] == ["2026-07 revenue", 0]
    assert rows[5] == ["Trend", "not comparable"]
    assert ["Margin", 0.4] in rows and ["See https://example.test/x for more."] in rows
