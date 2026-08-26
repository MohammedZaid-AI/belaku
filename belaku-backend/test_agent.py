"""Graph logic check with the LLM stubbed out. `python test_agent.py`"""

import os

os.environ.setdefault("GROQ_API_KEY", "test-key")
os.environ.setdefault("DATABASE_URL", "sqlite://")

import io
import json
import logging
from contextlib import contextmanager
from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from agent import graph as agent
from agent import prompts
from app.models import Appointment, Base, Lead, LeadSource, LeadStage, StaffAlert, StageAudit

REAL_JSON_CALL = agent._json_call  # other tests monkeypatch it away


@contextmanager
def stub_groq(fn):
    real = agent.client.chat.completions.create
    agent.client.chat.completions.create = fn
    try:
        yield
    finally:
        agent.client.chat.completions.create = real


@contextmanager
def _captured_logs():
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    agent.log.addHandler(handler)
    try:
        yield buf
    finally:
        agent.log.removeHandler(handler)


def _choice(content, finish_reason="stop"):
    msg = SimpleNamespace(content=content)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish_reason)], usage=None)

engine = create_engine("sqlite://")
Base.metadata.create_all(engine)


def fake_llm(*replies):
    """Queue of dicts returned by successive _json_call invocations."""
    queue = list(replies)
    agent._json_call = lambda *a, **k: queue.pop(0)


def test_groq_call_shape_and_json_parsing():
    """The only test that exercises the real _json_call against a stubbed Groq client."""
    seen = {}

    def fake_create(**kwargs):
        seen.update(kwargs)
        return _choice(json.dumps({"intent": "new_inquiry", "medical": False}))

    with stub_groq(fake_create):
        out = REAL_JSON_CALL("SYS", "USER", max_tokens=64, schema=agent.CLASSIFY_SCHEMA)

    assert out == {"intent": "new_inquiry", "medical": False}, out
    assert seen["model"] == agent.MODEL and seen["max_tokens"] == 64
    assert seen["reasoning_effort"] == "low"  # reasoning is billed out of max_tokens
    assert seen["response_format"] == {"type": "json_schema", "json_schema": agent.CLASSIFY_SCHEMA}
    assert seen["messages"] == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "USER"},
    ]
    assert str(agent.client.base_url).rstrip("/") == "https://api.groq.com/openai/v1"


def test_strict_schema_covers_both_call_sites():
    for schema in (agent.CLASSIFY_SCHEMA, agent.INTAKE_SCHEMA):
        body = schema["schema"]
        assert schema["strict"] is True
        assert body["additionalProperties"] is False
        # strict mode requires every property to be listed as required
        assert set(body["required"]) == set(body["properties"]), schema["name"]


def test_retry_once_with_simplified_prompt_then_gives_up():
    calls = []

    def garbage_then_json(**kwargs):
        calls.append(kwargs["messages"][0]["content"])
        return _choice("Sure! Here you go:" if len(calls) == 1 else '{"intent": "unclear", "medical": false}')

    with stub_groq(garbage_then_json):
        out = REAL_JSON_CALL("LONG SYSTEM PROMPT", "USER", schema=agent.CLASSIFY_SCHEMA)

    assert out == {"intent": "unclear", "medical": False}, out
    assert len(calls) == 2, calls
    assert calls[0] == "LONG SYSTEM PROMPT"
    assert "LONG SYSTEM PROMPT" not in calls[1]  # simplified
    assert prompts.GUARDRAIL in calls[1]  # ...but never without the guardrail

    calls.clear()
    with stub_groq(lambda **k: (calls.append(1), _choice("still not json"))[1]):
        assert REAL_JSON_CALL("SYS", "USER") == {}  # falls through to staff handoff
    assert len(calls) == 2


def test_empty_content_is_logged_with_finish_reason():
    """The original bug: reasoning ate max_tokens, content came back empty."""
    with stub_groq(lambda **k: _choice("", finish_reason="length")):
        with _captured_logs() as logs:
            assert REAL_JSON_CALL("SYS", "USER", schema=agent.CLASSIFY_SCHEMA) == {}
    assert "finish_reason=length" in logs.getvalue()
    assert "<empty>" in logs.getvalue()


def test_groq_400_logs_failed_generation():
    from openai import BadRequestError

    err = BadRequestError.__new__(BadRequestError)
    err.body = {"error": {"code": "json_validate_failed", "failed_generation": "<<raw model text>>"}}

    def boom(**kwargs):
        raise err

    with stub_groq(boom):
        with _captured_logs() as logs:
            assert REAL_JSON_CALL("SYS", "USER", schema=agent.CLASSIFY_SCHEMA) == {}
    assert "<<raw model text>>" in logs.getvalue()


def new_lead(session, phone="911"):
    lead = Lead(phone_number=phone, source=LeadSource.whatsapp_inbound, stage=LeadStage.new)
    session.add(lead)
    session.flush()
    return lead


def test_medical_message_never_answered():
    with Session(engine) as s:
        lead = new_lead(s, "9001")
        fake_llm({"intent": "new_inquiry", "medical": True})
        reply = agent.run(s, lead, "I have chest pain since morning, is it serious?")

        assert reply == prompts.STAFF_CALLBACK, reply
        assert s.scalar(select(StaffAlert).where(StaffAlert.lead_id == lead.id)) is not None
        assert lead.stage is LeadStage.new  # no stage change on a handoff


def test_medical_escalation_holds_until_staff_resolve():
    """The reported bug: the next message resumed intake/booking as if nothing happened."""
    with Session(engine) as s:
        lead = new_lead(s, "9007")
        fake_llm({"intent": "new_inquiry", "medical": True})
        assert agent.run(s, lead, "severe headache for three days") == prompts.STAFF_CALLBACK

        # a slot pick, which would book if it ever reached handle_booking
        fake_llm({"intent": "reschedule_request", "medical": False})
        assert agent.run(s, lead, "1") == prompts.STAFF_CALLBACK
        s.commit()

        assert s.scalar(select(Appointment).where(Appointment.lead_id == lead.id)) is None
        assert lead.stage is LeadStage.new
        alerts = s.scalars(select(StaffAlert).where(StaffAlert.lead_id == lead.id)).all()
        assert len(alerts) == 1, "must not raise a fresh alert on every message"
        # a string server_default stores "false" as text here and the latch silently opens
        assert alerts[0].resolved is False, alerts[0].resolved

        alerts[0].resolved = True  # staff handled it — the bot resumes
        fake_llm(
            {"intent": "new_inquiry", "medical": False},
            {"reply": "May I have your name?", "name": None, "complete": False},
        )
        assert "your name" in agent.run(s, lead, "still on for a cleaning?")


def test_bare_greeting_is_new_inquiry_not_unclear():
    """Brevity is not ambiguity: 'hey' goes to intake, never to the staff-alert path."""
    with Session(engine) as s:
        lead = new_lead(s, "9006")
        state = {"session": s, "lead_id": lead.id}  # same shape run() hands the graph
        for greeting in ("hey", "Hi!", "hello", "  Good morning ", "hiii"):
            out = agent.classify_intent({**state, "message_text": greeting})
            assert out["intent"] == "new_inquiry", greeting
        # anything past the greeting must still reach the model, or it skips the medical check
        assert not agent.GREETING.fullmatch("hi, my tooth hurts")

        # only the intake reply is queued — a greeting must not consume an LLM call
        fake_llm({"reply": "Hello! May I have your name?", "name": None, "complete": False})
        reply = agent.run(s, lead, "hey")

        assert "your name" in reply, reply
        assert s.scalar(select(StaffAlert).where(StaffAlert.lead_id == lead.id)) is None
        assert lead.stage is LeadStage.contacted


def test_intake_moves_to_contacted_and_audits():
    with Session(engine) as s:
        lead = new_lead(s, "9002")
        fake_llm(
            {"intent": "new_inquiry", "medical": False},
            {"reply": "Happy to help! May I have your name?", "name": None, "complete": False},
        )
        reply = agent.run(s, lead, "do you do implants?")

        assert "your name" in reply
        assert lead.stage is LeadStage.contacted
        audit = s.scalar(select(StageAudit).where(StageAudit.lead_id == lead.id))
        assert audit.from_stage is LeadStage.new and audit.to_stage is LeadStage.contacted


def test_complete_intake_qualifies_and_offers_slots():
    with Session(engine) as s:
        lead = new_lead(s, "9003")
        fake_llm(
            {"intent": "follow_up_reply", "medical": False},
            {"reply": "Thanks Anita, checking slots.", "name": "Anita", "complete": True},
        )
        reply = agent.run(s, lead, "Anita, cleaning, Friday works")

        assert lead.name == "Anita"
        assert lead.stage is LeadStage.qualified
        assert "Reply with 1, 2 or 3" in reply and "1." in reply


def test_slot_pick_books_appointment():
    with Session(engine) as s:
        lead = new_lead(s, "9004")
        lead.stage = LeadStage.qualified
        fake_llm({"intent": "reschedule_request", "medical": False})
        reply = agent.run(s, lead, "2")

        appt = s.scalar(select(Appointment).where(Appointment.lead_id == lead.id))
        expected = agent.available_slots()[1]
        # sqlite drops tzinfo; compare wall clock
        assert appt is not None and appt.slot_time.replace(tzinfo=None) == expected.replace(tzinfo=None)
        assert lead.stage is LeadStage.booked and "Booked" in reply
        audit = s.scalar(select(StageAudit).where(StageAudit.lead_id == lead.id))
        assert audit.to_stage is LeadStage.booked


def test_garbled_model_output_hands_off_to_staff():
    with Session(engine) as s:
        lead = new_lead(s, "9005")
        fake_llm({"intent": "new_inquiry", "medical": False}, {})  # model returned no reply
        reply = agent.run(s, lead, "hmm")

        assert reply == prompts.STAFF_CALLBACK
        assert s.scalar(select(StaffAlert).where(StaffAlert.lead_id == lead.id)) is not None


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok  {name}")
