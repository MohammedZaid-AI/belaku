"""Graph logic check with the LLM stubbed out. `python test_agent.py`"""

import os

os.environ.setdefault("GROQ_API_KEY", "test-key")
os.environ.setdefault("DATABASE_URL", "sqlite://")

import io
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from agent import graph as agent
from agent import prompts
from app.models import (
    Appointment,
    Base,
    Conversation,
    Doctor,
    Lead,
    LeadSource,
    LeadStage,
    MessageDirection,
    StaffAlert,
    StageAudit,
)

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

        # a slot pick, which would book if it ever reached handle_booking. Held by the
        # latch, and acknowledged rather than repeating the first line verbatim.
        fake_llm({"intent": "reschedule_request", "medical": False})
        assert agent.run(s, lead, "1") == prompts.STAFF_CALLBACK_REPEAT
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


def test_escalated_follow_ups_are_acknowledged_not_repeated():
    """The same canned line on every message reads as broken to a real patient."""
    assert prompts.STAFF_CALLBACK != prompts.STAFF_CALLBACK_REPEAT

    with Session(engine) as s:
        lead = new_lead(s, "9030")
        fake_llm({"intent": "new_inquiry", "medical": True})
        assert agent.run(s, lead, "I have a severe headache") == prompts.STAFF_CALLBACK

        # every later message is acknowledged, and still never answered
        for follow_up in ("Are there doctors available?", "Hey, I wanted an appointment", "1"):
            fake_llm({"intent": "reschedule_request", "medical": False})
            assert agent.run(s, lead, follow_up) == prompts.STAFF_CALLBACK_REPEAT, follow_up
        s.commit()

        # still one alert, still no booking: the latch itself is unchanged
        alerts = s.scalars(select(StaffAlert).where(StaffAlert.lead_id == lead.id)).all()
        assert len(alerts) == 1
        assert s.scalar(select(Appointment).where(Appointment.lead_id == lead.id)) is None
        assert lead.stage is LeadStage.new

        alerts[0].resolved = True  # staff handled it — normal intake resumes
        fake_llm(
            {"intent": "new_inquiry", "medical": False},
            {"reply": "Welcome back! May I have your name?", "name": None, "complete": False},
        )
        resumed = agent.run(s, lead, "so about that appointment")
        assert "your name" in resumed
        assert resumed not in (prompts.STAFF_CALLBACK, prompts.STAFF_CALLBACK_REPEAT)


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


def test_slot_is_stored_as_a_utc_instant_not_clinic_wall_clock():
    """8:00 PM at an Asia/Kolkata clinic is 14:30 UTC. The patient must read 8 PM and
    the column must hold the instant.

    Regression: slots were generated in UTC and then formatted with %I:%M %p as if they
    were local, so WhatsApp offered "Sat 29 Aug, 08:00 PM" for what the dashboard
    correctly showed as 01:30 AM the next day.
    """
    # formatting is where the bug actually lived — a UTC instant must print clinic-local
    assert agent._fmt_slot(datetime(2026, 8, 29, 14, 30, tzinfo=timezone.utc)) == "Sat 29 Aug, 08:00 PM"

    eight_pm_ist = datetime(2026, 8, 29, 20, 0, tzinfo=agent.CLINIC_TZ)
    with Session(engine) as s:
        lead = new_lead(s, "9008")
        lead.stage = LeadStage.qualified
        real_slots = agent.available_slots
        agent.available_slots = lambda *a, **k: [eight_pm_ist]
        try:
            fake_llm({"intent": "reschedule_request", "medical": False})
            reply = agent.run(s, lead, "1")
        finally:
            agent.available_slots = real_slots

        # Read the pending object, not a round trip: SQLite has no timestamptz, so it
        # stores the wall clock and drops the offset. What we can pin here is the value
        # the agent hands the ORM — aware, and the right instant. test_schema.py's
        # test_every_timestamp_is_timezone_aware covers the other half, that the real
        # column is timestamptz, and Postgres converts aware -> UTC by definition.
        appt = next(o for o in s.new if isinstance(o, Appointment))
        assert appt.slot_time.utcoffset() is not None, appt.slot_time
        assert appt.slot_time.astimezone(timezone.utc) == datetime(
            2026, 8, 29, 14, 30, tzinfo=timezone.utc
        ), appt.slot_time
        assert "Sat 29 Aug, 08:00 PM" in reply, reply


def test_offered_slots_are_listed_in_clinic_time():
    """The listing and the confirmation must agree; both go to the patient."""
    # Fri 17:00 IST -> the rest of Friday, then Saturday. Never a UTC wall clock.
    slots = agent.available_slots(datetime(2026, 8, 28, 11, 30, tzinfo=timezone.utc))
    assert all(s.utcoffset() == agent.CLINIC_TZ.utcoffset(s) for s in slots), slots
    assert [agent._fmt_slot(s) for s in slots] == [
        "Fri 28 Aug, 06:00 PM",
        "Sat 29 Aug, 10:00 AM",
        "Sat 29 Aug, 11:00 AM",
    ]

    with Session(engine) as s:
        lead = new_lead(s, "9010")
        lead.stage = LeadStage.qualified
        real_slots = agent.available_slots
        agent.available_slots = lambda *a, **k: slots  # pin it: real `now` moves mid-test
        try:
            fake_llm({"intent": "reschedule_request", "medical": False})
            reply = agent.run(s, lead, "what times do you have?")
        finally:
            agent.available_slots = real_slots

    for slot in slots:
        assert agent._fmt_slot(slot) in reply, (slot, reply)


def test_slots_fall_inside_clinic_hours_and_skip_sundays():
    """Mon-Sat 10:00-19:00 IST. The stub used to offer 1 AM appointments."""
    # Sat 29 Aug 2026, 16:40 IST: two slots left that day, then straight to Monday
    saturday_afternoon = datetime(2026, 8, 29, 11, 10, tzinfo=timezone.utc)
    assert [agent._fmt_slot(s) for s in agent.available_slots(saturday_afternoon)] == [
        "Sat 29 Aug, 05:00 PM",
        "Sat 29 Aug, 06:00 PM",  # 18:00 is the last start: a visit ends by 7 PM
        "Mon 31 Aug, 10:00 AM",  # Sunday skipped entirely
    ]

    # sweep a full week of start times: nothing may land outside opening hours
    start = datetime(2026, 8, 24, tzinfo=timezone.utc)
    for hours in range(0, 24 * 7, 3):
        for slot in agent.available_slots(start + timedelta(hours=hours), count=5):
            local = slot.astimezone(agent.CLINIC_TZ)
            assert local.weekday() != 6, local
            assert agent.OPEN_HOUR <= local.hour < agent.CLOSE_HOUR, local
            assert (local.minute, local.second) == (0, 0), local


def add_doctors(session, *names):
    docs = [Doctor(name=n, specialty="Dentistry") for n in names]
    session.add_all(docs)
    session.flush()
    return docs


def said(session, lead, text):
    """Record what the bot last asked — handle_booking reads it back off the transcript."""
    session.add(
        Conversation(lead_id=lead.id, direction=MessageDirection.outbound, message_text=text)
    )
    session.flush()


def test_one_active_doctor_is_never_asked_about():
    """Single-doctor clinics must not get an extra round trip."""
    with Session(engine) as s:
        only = add_doctors(s, "Dr. Menon")[0]
        lead = new_lead(s, "9020")
        lead.stage = LeadStage.qualified

        fake_llm({"intent": "reschedule_request", "medical": False})
        reply = agent.run(s, lead, "what times are free?")
        assert prompts.DOCTOR_ASK not in reply, reply
        assert "Dr. Menon" in reply and "Reply with 1, 2 or 3" in reply

        said(s, lead, reply)
        fake_llm({"intent": "reschedule_request", "medical": False})
        confirm = agent.run(s, lead, "2")

        appt = next(o for o in s.new if isinstance(o, Appointment))
        assert appt.doctor_id == only.id and appt.doctor_name == "Dr. Menon"
        assert "Booked" in confirm
        s.rollback()


def test_multiple_doctors_are_offered_then_remembered():
    with Session(engine) as s:
        menon, rao = add_doctors(s, "Dr. Menon", "Dr. Rao")
        lead = new_lead(s, "9021")
        lead.stage = LeadStage.qualified

        fake_llm({"intent": "reschedule_request", "medical": False})
        ask = agent.run(s, lead, "id like to book")
        assert prompts.DOCTOR_ASK in ask, ask
        assert "1. Dr. Menon" in ask and "2. Dr. Rao" in ask
        assert "Reply with 1, 2 or 3" not in ask, "slots must not be offered before a doctor"

        # "2" answers the doctor question, not a slot: slots come next, for Dr. Rao
        said(s, lead, ask)
        fake_llm({"intent": "reschedule_request", "medical": False})
        slots_msg = agent.run(s, lead, "2")
        assert "Dr. Rao" in slots_msg and "Reply with 1, 2 or 3" in slots_msg
        assert not any(isinstance(o, Appointment) for o in s.new), "picked a doctor, not a slot"

        # now the same bare number means a slot, and the doctor choice still stands
        said(s, lead, slots_msg)
        fake_llm({"intent": "reschedule_request", "medical": False})
        confirm = agent.run(s, lead, "1")

        appt = next(o for o in s.new if isinstance(o, Appointment))
        assert (appt.doctor_id, appt.doctor_name) == (rao.id, "Dr. Rao"), "must not revert to the first doctor"
        assert appt.doctor_id != menon.id
        assert appt.slot_time == agent.available_slots(doctor_id=rao.id)[0]
        assert "Dr. Rao" in confirm
        s.rollback()


def test_inactive_doctors_are_not_offered():
    with Session(engine) as s:
        menon, retired = add_doctors(s, "Dr. Menon", "Dr. Gone")
        retired.active = False
        s.flush()
        lead = new_lead(s, "9022")
        lead.stage = LeadStage.qualified

        assert [d.id for d in agent.active_doctors(s)] == [menon.id]
        fake_llm({"intent": "reschedule_request", "medical": False})
        reply = agent.run(s, lead, "book me in")

        # one *active* doctor, so no question and no mention of the inactive one
        assert prompts.DOCTOR_ASK not in reply and "Dr. Gone" not in reply, reply
        s.rollback()


def test_available_slots_scopes_to_the_given_doctor():
    with Session(engine) as s:
        menon, rao = add_doctors(s, "Dr. Menon", "Dr. Rao")
        now = datetime(2026, 8, 28, 11, 30, tzinfo=timezone.utc)
        # ponytail-documented: identical hours per doctor until per-doctor calendars land,
        # so this pins the contract (accepts and honours doctor_id) rather than a difference
        assert agent.available_slots(now, doctor_id=menon.id) == agent.available_slots(
            now, doctor_id=rao.id
        )
        assert agent.available_slots(now, doctor_id=rao.id) == agent.available_slots(now)
        s.rollback()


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
