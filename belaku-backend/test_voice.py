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


class _SarvamResp:
    """Minimal stand-in for the httpx.Response bits transcribe() reads."""

    def __init__(self, status=200, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload or {}, text
        self.headers = {"content-type": "application/json"}

    @property
    def is_error(self):
        return self.status_code >= 400

    def json(self):
        return self._payload


def test_content_type_parameters_are_stripped_before_sarvam():
    """The reported 400: Sarvam allowlists "audio/ogg" by exact match, and WhatsApp
    sends "audio/ogg; codecs=opus". Real transcribe(), httpx stubbed."""
    import app.stt as real_stt

    calls = []

    def fake_post(url, headers, files, data, timeout):
        calls.append(files["file"])
        return _SarvamResp(payload={"transcript": KANNADA})

    saved = real_stt.httpx.post
    real_stt.httpx.post = fake_post
    try:
        for sent, expected in (
            ("audio/ogg; codecs=opus", "audio/ogg"),  # what WhatsApp actually sends
            ("audio/ogg;codecs=opus", "audio/ogg"),  # no space after the semicolon
            ("audio/mpeg", "audio/mpeg"),  # already clean, left alone
            ("", "audio/ogg"),  # missing, falls back
        ):
            calls.clear()
            assert real_stt.transcribe(b"audio", sent) == KANNADA
            _, _, content_type = calls[0]
            assert content_type == expected, f"{sent!r} -> {content_type!r}"
            assert ";" not in content_type
    finally:
        real_stt.httpx.post = saved


def test_error_body_is_logged_not_swallowed():
    """Without this the 400 above was undiagnosable: raise_for_status() dropped the body."""
    import logging

    import app.stt as real_stt

    saved = real_stt.httpx.post
    real_stt.httpx.post = lambda url, **kw: _SarvamResp(
        status=400, text='{"error":{"message":"audio/ogg; codecs=opus is not allowed"}}'
    )
    records = []
    handler = logging.Handler()
    handler.emit = records.append
    real_stt.log.addHandler(handler)
    try:
        assert real_stt.transcribe(b"audio", "audio/ogg") is None, "a 400 must not raise"
    finally:
        real_stt.log.removeHandler(handler)
        real_stt.httpx.post = saved

    logged = " ".join(r.getMessage() for r in records)
    assert "is not allowed" in logged, logged  # the body itself
    assert "400" in logged and "saaras" in logged  # status and the model we sent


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
