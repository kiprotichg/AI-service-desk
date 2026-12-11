"""Precise answers: the precision rules every mode gets, and the "Think harder" switch."""
import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.services import ai_service
from tests.test_documents import _ai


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


def test_every_mode_is_told_to_be_precise():
    for mode, prompt in ai_service.PROMPTS.items():
        assert "never round, estimate" in prompt, mode
        assert "ask one short question instead of guessing" in prompt, mode


def test_think_harder_picks_the_stronger_model_and_more_thinking(app):
    app.config.update(GEMINI_MODEL="lite", GEMINI_FALLBACK_MODEL="backup",
                      GEMINI_THINK_HARDER_MODEL="strong", GEMINI_THINK_HARDER_LEVEL="high",
                      GEMINI_THINKING="minimal")
    with app.app_context():
        assert ai_service._gemini_models() == ["lite", "backup"]
        assert ai_service._gemini_models(think=True) == ["strong", "lite", "backup"]
        level = lambda think: ai_service._gemini_config("sys", False, think=think).thinking_config.thinking_level
        assert str(level(False)).lower().endswith("minimal")
        assert str(level(True)).lower().endswith("high")


def _send(client, think_harder):
    conv = client.post("/api/conversations", json={"mode": "general"}).get_json()
    return client.post(f"/api/conversations/{conv['id']}/messages",
                       json={"content": "What is the boiling point of water at sea level?",
                             "mode": "general", "think_harder": think_harder},
                       headers={"X-Conversation-Token": conv["token"]}).get_json()


def test_the_switch_reaches_the_model(client, app, monkeypatch):
    fake = _ai(app, monkeypatch, reply="100 degrees Celsius.")
    app.config.update(GEMINI_MODEL="lite", GEMINI_FALLBACK_MODEL="",
                      GEMINI_THINK_HARDER_MODEL="strong", GEMINI_THINK_HARDER_LEVEL="high")

    normal = _send(client, False)
    assert fake.calls[-1]["model"] == "lite"
    assert normal["reply"]["thought_harder"] is False

    harder = _send(client, True)
    call = fake.calls[-1]
    assert call["model"] == "strong"
    assert str(call["config"].thinking_config.thinking_level).lower().endswith("high")
    assert harder["reply"]["thought_harder"] is True


def test_offline_answers_dont_claim_to_have_thought_harder(client):
    body = _send(client, True)      # the AI is offline in tests
    assert body["reply"]["thought_harder"] is False
