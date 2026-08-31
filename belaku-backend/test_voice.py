"""Kannada voice notes in, text out, Sarvam mocked. `python test_voice.py`"""

import os

os.environ.setdefault("GROQ_API_KEY", "test-key")
os.environ.setdefault("DATABASE_URL", "sqlite://")

import base64

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from agent import prompts
from app import main, stt
from app.db import get_session
from app.models import Base, Conversation, Lead, MessageDirection, MessageType

# StaticPool: `sqlite://` is per-connection and FastAPI runs sync endpoints in a
# threadpool worker, so the handler would otherwise get an empty database.
engine = create_engine(
    "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
)
Base.metadata.create_all(engine)
session = Session(engine)

sent = []
seen_agent = []


class _Resp:
    status_code = 200

    def json(self):
        return {"ok": True}


main.app.dependency_overrides[get_session] = lambda: session
main.httpx.post = lambda url, json, timeout: (sent.append(json), _Resp())[1]
main.agent.run = lambda s, lead, text: (seen_agent.append(text), f"agent saw: {text}")[1]
client = TestClient(main.app)

KANNADA = "ನನಗೆ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಬೇಕು"  # "I need an appointment"


def stub_sarvam(transcript, expect=None):
    calls = []

    def fake(audio, mimetype="audio/ogg"):
        calls.append((audio, mimetype))
        return transcript

    stt.transcribe = fake
    return calls


def voice_post(phone, audio=b"\x00fake-opus", seconds=8.0, **kw):
    sent.clear()
    seen_agent.clear()
    body = {
        "phone_number": phone,
        "jid": f"{phone}@lid",
        "message_text": "",
        "voice": {"seconds": seconds, "mimetype": "audio/ogg; codecs=opus", "ptt": True},
        "audio_base64": base64.b64encode(audio).decode() if audio is not None else None,
    }
    body.update(kw)
    return client.post("/webhook/inbound", json=body)


def rows(phone):
    lead = session.scalar(select(Lead).where(Lead.phone_number == phone))
    return session.scalars(
        select(Conversation).where(Conversation.lead_id == lead.id).order_by(Conversation.id)
    ).all()


def test_transcript_flows_through_the_normal_graph():
    calls = stub_sarvam(KANNADA)
    r = voice_post("9200")

    assert r.status_code == 200, r.text
    assert calls and calls[0][0] == b"\x00fake-opus", "raw audio bytes reach Sarvam"

    # the agent is handed plain text and knows nothing about voice
    assert seen_agent == [KANNADA]
    assert sent[0]["text"] == f"agent saw: {KANNADA}"
    assert sent[0]["to"] == "9200@lid"  # still routed by JID

    logged = rows("9200")
    assert logged[0].message_text == KANNADA
    assert logged[0].message_type is MessageType.voice_transcript, "staff can see it was spoken"
    assert logged[0].direction is MessageDirection.inbound
    assert logged[1].message_type is MessageType.text, "our reply is text, not a transcript"


def test_failed_or_empty_transcription_asks_for_text():
    for label, result in (("empty", ""), ("failed", None)):
        stub_sarvam(result)
        r = voice_post("9201")

        assert r.status_code == 200, f"{label}: {r.text}"
        assert seen_agent == [], f"{label}: the agent must not run on a non-transcript"
        assert sent[0]["text"] == prompts.VOICE_UNCLEAR, label

        logged = rows("9201")
        assert logged[-2].message_type is MessageType.voice_transcript
        assert "voice note" in logged[-2].message_text, label


def test_oversized_audio_is_rejected_before_calling_sarvam():
    for label, kw in (
        ("too long", {"seconds": stt.MAX_SECONDS + 1}),
        ("too many bytes", {"audio": b"x" * (stt.MAX_BYTES + 1)}),
    ):
        calls = stub_sarvam(KANNADA)
        r = voice_post("9202", **kw)

        assert r.status_code == 200, f"{label}: {r.text}"
        assert calls == [], f"{label}: must not spend an API call"
        assert seen_agent == [], label
        assert sent[0]["text"] == prompts.VOICE_TOO_LONG.format(seconds=stt.MAX_SECONDS), label
        assert str(stt.MAX_SECONDS) in sent[0]["text"], "tell them the actual limit"


def test_gateway_could_not_download_the_audio():
    calls = stub_sarvam(KANNADA)
    r = voice_post("9203", audio=None)

    assert r.status_code == 200, r.text
    assert calls == [] and seen_agent == []
    assert sent[0]["text"] == prompts.VOICE_UNCLEAR


def test_text_messages_are_untouched():
    """Voice support is additive: a plain text payload behaves exactly as before."""
    calls = stub_sarvam(KANNADA)
    sent.clear()
    seen_agent.clear()
    r = client.post(
        "/webhook/inbound",
        json={"phone_number": "9204", "jid": "9204@s.whatsapp.net", "message_text": "hi there"},
    )

    assert r.status_code == 200, r.text
    assert calls == [], "no transcription for a typed message"
    assert seen_agent == ["hi there"]
    assert rows("9204")[0].message_type is MessageType.text


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
