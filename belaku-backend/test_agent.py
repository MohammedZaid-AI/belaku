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

from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import Session

from agent import graph as agent
from agent import prompts
from app.models import (
    Appointment,
    AppointmentStatus,
    Base,
    Conversation,
    Doctor,
    Lead,
    LeadSource,
    LeadStage,
    ChangedBy,
    MessageDirection,
    StaffAlert,
    StageAudit,
    WORKDAY_COLUMNS,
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


def own_engine():
    """A private database. For tests that must commit — the shared one is kept clean by
    rollback, and a stray commit leaks doctors into every test that runs after it."""
    e = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(e)
    return e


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


def booked(session, lead):
    """The lead's appointments. Flushed by handle_booking's savepoint, so not in session.new."""
    return session.scalars(select(Appointment).where(Appointment.lead_id == lead.id)).all()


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
        fake_llm({"intent": "follow_up_reply", "medical": False})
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
            fake_llm({"intent": "follow_up_reply", "medical": False})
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
        fake_llm({"intent": "follow_up_reply", "medical": False})
        reply = agent.run(s, lead, "2")

        appt = s.scalar(select(Appointment).where(Appointment.lead_id == lead.id))
        expected = agent.available_slots(s)[1]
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
            fake_llm({"intent": "follow_up_reply", "medical": False})
            reply = agent.run(s, lead, "1")
        finally:
            agent.available_slots = real_slots

        # SQLite has no timestamptz: it stores the wall clock and drops the offset, and
        # the savepoint commit expires the object, so the read-back is naive here. Two
        # halves instead: the agent hands the ORM an *aware* value (below), and
        # test_schema.py::test_every_timestamp_is_timezone_aware pins the real column as
        # timestamptz — Postgres converts aware -> UTC by definition.
        assert all(sl.utcoffset() is not None for sl in agent.available_slots(s))
        (appt,) = booked(s, lead)
        assert agent._instant(appt.slot_time) == datetime(
            2026, 8, 29, 14, 30, tzinfo=timezone.utc
        ), appt.slot_time
        assert "Sat 29 Aug, 08:00 PM" in reply, reply


def test_offered_slots_are_listed_in_clinic_time():
    """The listing and the confirmation must agree; both go to the patient."""
    with Session(engine) as s:
        # Fri 17:00 IST -> the rest of Friday, then Saturday. Never a UTC wall clock.
        slots = agent.available_slots(s, now=datetime(2026, 8, 28, 11, 30, tzinfo=timezone.utc))
        assert all(sl.utcoffset() == agent.CLINIC_TZ.utcoffset(sl) for sl in slots), slots
        assert [agent._fmt_slot(sl) for sl in slots] == [
            "Fri 28 Aug, 06:00 PM",
            "Sat 29 Aug, 10:00 AM",
            "Sat 29 Aug, 11:00 AM",
        ]

        lead = new_lead(s, "9010")
        lead.stage = LeadStage.qualified
        real_slots = agent.available_slots
        agent.available_slots = lambda *a, **k: slots  # pin it: real `now` moves mid-test
        try:
            fake_llm({"intent": "follow_up_reply", "medical": False})
            reply = agent.run(s, lead, "what times do you have?")
        finally:
            agent.available_slots = real_slots

    for slot in slots:
        assert agent._fmt_slot(slot) in reply, (slot, reply)


def test_slots_fall_inside_clinic_hours_and_skip_sundays():
    """Mon-Sat 10:00-19:00 IST. The stub used to offer 1 AM appointments."""
    with Session(engine) as s:
        # Sat 29 Aug 2026, 16:40 IST: two slots left that day, then straight to Monday
        saturday_afternoon = datetime(2026, 8, 29, 11, 10, tzinfo=timezone.utc)
        assert [agent._fmt_slot(x) for x in agent.available_slots(s, now=saturday_afternoon)] == [
            "Sat 29 Aug, 05:00 PM",
            "Sat 29 Aug, 06:00 PM",  # 18:00 is the last start: a visit ends by 7 PM
            "Mon 31 Aug, 10:00 AM",  # Sunday skipped entirely
        ]

        # sweep a full week of start times: nothing may land outside opening hours
        start = datetime(2026, 8, 24, tzinfo=timezone.utc)
        for hours in range(0, 24 * 7, 3):
            for slot in agent.available_slots(s, now=start + timedelta(hours=hours), count=5):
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

        fake_llm({"intent": "follow_up_reply", "medical": False})
        reply = agent.run(s, lead, "what times are free?")
        assert prompts.DOCTOR_ASK not in reply, reply
        assert "Dr. Menon" in reply and "Reply with 1, 2 or 3" in reply

        said(s, lead, reply)
        fake_llm({"intent": "follow_up_reply", "medical": False})
        confirm = agent.run(s, lead, "2")

        (appt,) = booked(s, lead)
        assert appt.doctor_id == only.id and appt.doctor_name == "Dr. Menon"
        assert "Booked" in confirm
        s.rollback()


def test_multiple_doctors_are_offered_then_remembered():
    with Session(engine) as s:
        menon, rao = add_doctors(s, "Dr. Menon", "Dr. Rao")
        lead = new_lead(s, "9021")
        lead.stage = LeadStage.qualified

        fake_llm({"intent": "follow_up_reply", "medical": False})
        ask = agent.run(s, lead, "id like to book")
        assert prompts.DOCTOR_ASK in ask, ask
        assert "1. Dr. Menon" in ask and "2. Dr. Rao" in ask
        assert "Reply with 1, 2 or 3" not in ask, "slots must not be offered before a doctor"

        # "2" answers the doctor question, not a slot: slots come next, for Dr. Rao
        said(s, lead, ask)
        fake_llm({"intent": "follow_up_reply", "medical": False})
        slots_msg = agent.run(s, lead, "2")
        assert "Dr. Rao" in slots_msg and "Reply with 1, 2 or 3" in slots_msg
        assert booked(s, lead) == [], "picked a doctor, not a slot"

        # now the same bare number means a slot, and the doctor choice still stands
        said(s, lead, slots_msg)
        offered = agent.available_slots(s, doctor_id=rao.id)
        fake_llm({"intent": "follow_up_reply", "medical": False})
        confirm = agent.run(s, lead, "1")

        (appt,) = booked(s, lead)
        assert (appt.doctor_id, appt.doctor_name) == (rao.id, "Dr. Rao"), "must not revert to the first doctor"
        assert appt.doctor_id != menon.id
        # _instant, not ==: the savepoint commit expires the object and SQLite hands back
        # a naive value. Same instant either way; test_schema pins the column as timestamptz.
        assert agent._instant(appt.slot_time) == agent._instant(offered[0])
        assert "Dr. Rao" in confirm
        # ...and that hour is gone from Dr. Rao's list, but not from Dr. Menon's
        assert offered[0] not in agent.available_slots(s, doctor_id=rao.id)
        assert offered[0] in agent.available_slots(s, doctor_id=menon.id)
        s.rollback()


def test_inactive_doctors_are_not_offered():
    with Session(engine) as s:
        menon, retired = add_doctors(s, "Dr. Menon", "Dr. Gone")
        retired.active = False
        s.flush()
        lead = new_lead(s, "9022")
        lead.stage = LeadStage.qualified

        assert [d.id for d in agent.active_doctors(s)] == [menon.id]
        fake_llm({"intent": "follow_up_reply", "medical": False})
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
        assert agent.available_slots(s, doctor_id=menon.id, now=now) == agent.available_slots(
            s, doctor_id=rao.id, now=now
        )
        assert agent.available_slots(s, doctor_id=rao.id, now=now) == agent.available_slots(s, now=now)
        s.rollback()


def test_taken_slots_are_not_offered_again():
    """A booked hour disappears from that doctor's list, and only that doctor's."""
    with Session(engine) as s:
        menon, rao = add_doctors(s, "Dr. Menon", "Dr. Rao")
        now = datetime(2026, 8, 28, 11, 30, tzinfo=timezone.utc)
        first, second, third = agent.available_slots(s, doctor_id=menon.id, now=now)

        other = new_lead(s, "9040")
        s.add(
            Appointment(
                lead_id=other.id, doctor_id=menon.id, doctor_name="Dr. Menon", slot_time=second
            )
        )
        s.flush()

        got = agent.available_slots(s, doctor_id=menon.id, now=now)
        assert second not in got, got
        assert got[:2] == [first, third], "the list closes up, it does not leave a hole"
        assert second in agent.available_slots(s, doctor_id=rao.id, now=now), "other doctors unaffected"

        # a cancelled appointment frees the hour again
        appt = s.scalar(select(Appointment).where(Appointment.slot_time == second))
        appt.status = AppointmentStatus.cancelled
        s.flush()
        assert second in agent.available_slots(s, doctor_id=menon.id, now=now)
        s.rollback()


def test_concurrent_bookings_cannot_double_book():
    """Two patients offered the same hour; only one appointment may exist afterwards.

    Both sessions read availability before either writes, which is exactly the race the
    application-level filter cannot see — the partial unique index is what stops it.
    """
    engine2 = own_engine()  # this test commits; keep it out of the shared database
    with Session(engine2) as s:
        doctor = add_doctors(s, "Dr. Solo")[0]
        alice, bob = new_lead(s, "9041"), new_lead(s, "9042")
        for lead in (alice, bob):
            lead.stage = LeadStage.qualified
            said(s, lead, "Here are the next available slots with Dr. Solo:")
        s.commit()
        doctor_id, alice_id, bob_id = doctor.id, alice.id, bob.id

    # both see the same free slot before either commits
    with Session(engine2) as a, Session(engine2) as b:
        offered_a = agent.available_slots(a, doctor_id=doctor_id)
        offered_b = agent.available_slots(b, doctor_id=doctor_id)
        assert offered_a[0] == offered_b[0], "the premise: both were offered the same hour"

        fake_llm({"intent": "follow_up_reply", "medical": False})
        won = agent.run(a, a.get(Lead, alice_id), "1")
        a.commit()  # Alice gets there first

        # Bob confirms against the list he was already holding. Without this his booking
        # would just re-read availability and quietly get the next free hour — the race
        # only exists in the window between being offered a slot and confirming it.
        real, calls = agent.available_slots, []
        agent.available_slots = lambda *ar, **kw: (
            offered_b if not calls.append(1) or len(calls) == 1 else real(*ar, **kw)
        )
        try:
            fake_llm({"intent": "follow_up_reply", "medical": False})
            lost = agent.run(b, b.get(Lead, bob_id), "1")
        finally:
            agent.available_slots = real  # the re-offer must use live availability
        b.commit()

    assert "Booked" in won, won
    assert prompts.SLOT_TAKEN.format(slot=agent._fmt_slot(offered_b[0])) in lost, lost
    assert "Booked" not in lost
    assert "Reply with 1, 2 or 3" in lost, "must re-offer, not dead-end"

    with Session(engine2) as s:
        appts = s.scalars(
            select(Appointment).where(Appointment.doctor_id == doctor_id)
        ).all()
        assert len(appts) == 1, f"double booked: {[(a.lead_id, a.slot_time) for a in appts]}"
        assert appts[0].lead_id == alice_id
        assert s.get(Lead, bob_id).stage is not LeadStage.booked, "loser must not be marked booked"
        # the losing session stayed usable: Bob's re-offer excludes the hour he lost
        assert offered_b[0] not in agent.available_slots(s, doctor_id=doctor_id)

        # and the guarantee is the database's, not the agent's: a direct duplicate insert
        # is rejected even with no application logic in the way
        try:
            s.add(
                Appointment(
                    lead_id=bob_id,
                    doctor_id=doctor_id,
                    doctor_name="Dr. Solo",
                    slot_time=appts[0].slot_time,
                )
            )
            s.flush()
            raise AssertionError("appointments_doctor_slot_unique did not fire")
        except IntegrityError:
            s.rollback()


def book(session, lead, doctor, slot):
    """A lead who already has an appointment, without walking the whole flow."""
    lead.stage = LeadStage.booked
    appt = Appointment(
        lead_id=lead.id, doctor_id=doctor.id, doctor_name=doctor.name, slot_time=slot
    )
    session.add(appt)
    session.flush()
    return appt


def test_reschedule_frees_the_old_slot_and_re_offers_the_same_doctor():
    with Session(engine) as s:
        menon, rao = add_doctors(s, "Dr. Menon", "Dr. Rao")
        lead = new_lead(s, "9050")
        was = agent.available_slots(s, doctor_id=rao.id)[0]
        appt = book(s, lead, rao, was)
        assert was not in agent.available_slots(s, doctor_id=rao.id), "premise: the hour is taken"

        fake_llm({"intent": "reschedule_request", "medical": False})
        reply = agent.run(s, lead, "can I move it?")

        assert appt.status is AppointmentStatus.cancelled
        # the released hour is bookable again — that is what the partial index is for
        assert was in agent.available_slots(s, doctor_id=rao.id)
        assert "Dr. Rao" in reply and "Dr. Menon" not in reply, "same doctor, and no re-ask"
        assert prompts.DOCTOR_ASK not in reply
        assert agent._fmt_slot(was) in reply and "Reply with 1, 2 or 3" in reply

        # back to qualified with an audit row naming the reschedule
        assert lead.stage is LeadStage.qualified
        audit = s.scalars(select(StageAudit).where(StageAudit.lead_id == lead.id)).all()[-1]
        assert (audit.from_stage, audit.to_stage) == (LeadStage.booked, LeadStage.qualified)
        assert audit.reason == "reschedule_request" and audit.changed_by is ChangedBy.agent

        # ...and picking from the new list books normally
        said(s, lead, reply)
        fake_llm({"intent": "follow_up_reply", "medical": False})
        confirm = agent.run(s, lead, "2")
        live = [a for a in booked(s, lead) if a.status is not AppointmentStatus.cancelled]
        assert len(live) == 1 and live[0].doctor_id == rao.id
        assert "Booked" in confirm and lead.stage is LeadStage.booked
        s.rollback()


def test_cancel_marks_the_appointment_and_returns_the_lead_to_qualified():
    with Session(engine) as s:
        (menon,) = add_doctors(s, "Dr. Menon")
        lead = new_lead(s, "9051")
        slot = agent.available_slots(s, doctor_id=menon.id)[0]
        appt = book(s, lead, menon, slot)

        fake_llm({"intent": "cancel_request", "medical": False})
        reply = agent.run(s, lead, "I can't make it, cancel please")

        assert appt.status is AppointmentStatus.cancelled
        assert "Dr. Menon" in reply and agent._fmt_slot(slot) in reply
        assert "cancelled" in reply and "rebook" in reply
        assert slot in agent.available_slots(s, doctor_id=menon.id), "slot freed"

        # qualified, not lost — they have been through intake and may rebook
        assert lead.stage is LeadStage.qualified
        audit = s.scalars(select(StageAudit).where(StageAudit.lead_id == lead.id)).all()[-1]
        assert (audit.from_stage, audit.to_stage) == (LeadStage.booked, LeadStage.qualified)
        assert audit.reason == "cancel_request"
        s.rollback()


def test_reschedule_or_cancel_without_an_appointment_says_so():
    """No appointment must not fall through to booking logic that assumes one."""
    with Session(engine) as s:
        add_doctors(s, "Dr. Menon")
        for i, intent in enumerate(("reschedule_request", "cancel_request")):
            lead = new_lead(s, f"906{i}")
            lead.stage = LeadStage.contacted
            fake_llm({"intent": intent, "medical": False})
            reply = agent.run(s, lead, "cancel my appointment")

            assert reply == prompts.NO_APPOINTMENT, (intent, reply)
            assert booked(s, lead) == []
            assert lead.stage is LeadStage.contacted, "no stage change on a no-op"

        # a cancelled appointment does not count as active either
        lead = new_lead(s, "9062")

        doctor = agent.active_doctors(s)[0]
        appt = book(s, lead, doctor, agent.available_slots(s, doctor_id=doctor.id)[0])
        appt.status = AppointmentStatus.cancelled
        s.flush()
        fake_llm({"intent": "cancel_request", "medical": False})
        assert agent.run(s, lead, "cancel it") == prompts.NO_APPOINTMENT
        s.rollback()


def test_escalated_lead_cannot_reschedule_or_cancel_past_the_latch():
    with Session(engine) as s:
        (menon,) = add_doctors(s, "Dr. Menon")
        lead = new_lead(s, "9063")
        slot = agent.available_slots(s, doctor_id=menon.id)[0]
        appt = book(s, lead, menon, slot)

        fake_llm({"intent": "new_inquiry", "medical": True})
        assert agent.run(s, lead, "my jaw is swollen") == prompts.STAFF_CALLBACK

        for intent in ("reschedule_request", "cancel_request"):
            fake_llm({"intent": intent, "medical": False})
            assert agent.run(s, lead, "cancel my appointment") == prompts.STAFF_CALLBACK_REPEAT

        # the latch held: the appointment is untouched and the stage never moved
        assert appt.status is not AppointmentStatus.cancelled
        assert lead.stage is LeadStage.booked
        s.rollback()


def test_naming_a_doctor_skips_the_numbered_question():
    """"I want to see Dr Menon" already answered it — do not make them pick from a list."""
    with Session(engine) as s:
        menon, rao = add_doctors(s, "Dr. Menon", "Dr. Rao")
        lead = new_lead(s, "9090")
        lead.stage = LeadStage.qualified
        s.add(
            Conversation(
                lead_id=lead.id,
                direction=MessageDirection.inbound,
                message_text="Appointment with Dr Menon please, chipped tooth",
            )
        )
        s.flush()

        fake_llm({"intent": "follow_up_reply", "medical": False})
        reply = agent.run(s, lead, "yes please")

        assert prompts.DOCTOR_ASK not in reply, reply
        assert "Dr. Menon" in reply and "Dr. Rao" not in reply
        assert "Reply with 1, 2 or 3" in reply, "straight to picking a time"
        s.rollback()


def test_no_doctor_mentioned_still_asks_the_question():
    with Session(engine) as s:
        add_doctors(s, "Dr. Menon", "Dr. Rao")
        lead = new_lead(s, "9091")
        lead.stage = LeadStage.qualified
        s.add(
            Conversation(
                lead_id=lead.id,
                direction=MessageDirection.inbound,
                message_text="my tooth has been hurting for a week",
            )
        )
        s.flush()

        fake_llm({"intent": "follow_up_reply", "medical": False})
        reply = agent.run(s, lead, "can I come in")

        assert prompts.DOCTOR_ASK in reply, reply
        assert "1. Dr. Menon" in reply and "2. Dr. Rao" in reply
        s.rollback()


def test_ambiguous_or_misspelled_mentions_ask_rather_than_guess():
    """Guessing the wrong doctor is worse than one extra question."""
    with Session(engine) as s:
        add_doctors(s, "Dr. Anita Rao", "Dr. Priya Rao", "Dr. Menon")
        doctors = agent.active_doctors(s)
        lead = new_lead(s, "9092")

        # "Rao" matches two of them; "Menonn"/"Mennon" match none
        for said in ("I want to see Dr Rao", "book me with Dr. Menonn", "Dr Mennon please"):
            assert agent.mentioned_doctor(s, lead.id, said, doctors) is None, said

        # ...but a full name that is unique still resolves
        anita = agent.mentioned_doctor(s, lead.id, "Dr Anita Rao please", doctors)
        assert anita is not None and anita.name == "Dr. Anita Rao"
        assert agent.mentioned_doctor(s, lead.id, "see dr menon", doctors).name == "Dr. Menon"

        # and the ambiguous case really does fall through to the numbered list
        lead.stage = LeadStage.qualified
        s.add(
            Conversation(
                lead_id=lead.id, direction=MessageDirection.inbound, message_text="Dr Rao please"
            )
        )
        s.flush()
        fake_llm({"intent": "follow_up_reply", "medical": False})
        reply = agent.run(s, lead, "hello?")

        assert prompts.DOCTOR_ASK in reply and "3. Dr. Menon" in reply
        s.rollback()


def test_doctor_question_comes_before_any_time_question():
    """The reported ordering bug: we asked when they wanted to come in before knowing
    whose calendar we were checking."""
    with Session(engine) as s:
        add_doctors(s, "Dr. Menon", "Dr. Rao")
        lead = new_lead(s, "9093")

        # intake completes on name + reason alone — no day/time asked here any more
        fake_llm(
            {"intent": "new_inquiry", "medical": False},
            {"reply": "Thanks Zaid, checking who's available.", "name": "Zaid",
             "reason": "cleaning", "complete": True},
        )
        first = agent.run(s, lead, "hi, I'd like a cleaning, I'm Zaid")

        assert prompts.DOCTOR_ASK in first, first
        assert "Reply with 1, 2 or 3 to confirm" not in first, "no slots before a doctor"
        for word in ("what day", "what time", "when would"):
            assert word not in first.lower(), first
        assert lead.stage is LeadStage.qualified

        # only after the doctor is chosen do real times appear
        said(s, lead, first)
        fake_llm({"intent": "follow_up_reply", "medical": False})
        second = agent.run(s, lead, "2")

        assert prompts.DOCTOR_ASK not in second
        assert "Dr. Rao" in second and "Reply with 1, 2 or 3 to confirm" in second
        s.rollback()


def test_slots_follow_each_doctors_own_hours_and_days():
    with Session(engine) as s:
        early, late = add_doctors(s, "Dr. Early", "Dr. Late")
        early.open_hour, early.close_hour = 8, 11  # 08:00, 09:00, 10:00
        late.open_hour, late.close_hour = 16, 18  # 16:00, 17:00
        s.flush()

        # Thu 27 Aug 2026, 06:00 IST — before either doctor opens
        now = datetime(2026, 8, 27, 0, 30, tzinfo=timezone.utc)
        assert [agent._fmt_slot(x) for x in agent.available_slots(s, early.id, now)] == [
            "Thu 27 Aug, 08:00 AM", "Thu 27 Aug, 09:00 AM", "Thu 27 Aug, 10:00 AM",
        ]
        assert [agent._fmt_slot(x) for x in agent.available_slots(s, late.id, now)] == [
            "Thu 27 Aug, 04:00 PM", "Thu 27 Aug, 05:00 PM", "Fri 28 Aug, 04:00 PM",
        ]
        # the global constants no longer gate a configured doctor: Dr. Early is offered
        # an hour the old CLOSE/OPEN window would never have produced
        early_hours = {x.hour for x in agent.available_slots(s, early.id, now)}
        late_hours = {x.hour for x in agent.available_slots(s, late.id, now)}
        assert min(early_hours) < agent.OPEN_HOUR, early_hours
        assert max(late_hours) < agent.CLOSE_HOUR and early_hours.isdisjoint(late_hours)
        s.rollback()


def test_slots_skip_a_doctors_days_off():
    with Session(engine) as s:
        (weekender,) = add_doctors(s, "Dr. Weekend")
        # works Sunday and Monday only — the inverse of the global CLOSED_WEEKDAY rule
        for col, on in zip(WORKDAY_COLUMNS, [True, False, False, False, False, False, True]):
            setattr(weekender, col, on)
        weekender.open_hour, weekender.close_hour = 10, 12
        s.flush()

        assert agent.doctor_hours(weekender) == (10, 12, {0, 6})
        # Thu 27 Aug 2026 -> next working day is Sun 30 Aug
        now = datetime(2026, 8, 27, 0, 30, tzinfo=timezone.utc)
        assert [agent._fmt_slot(x) for x in agent.available_slots(s, weekender.id, now)] == [
            "Sun 30 Aug, 10:00 AM", "Sun 30 Aug, 11:00 AM", "Mon 31 Aug, 10:00 AM",
        ]

        # a doctor who works no days at all is offered nothing, rather than looping
        for col in WORKDAY_COLUMNS:
            setattr(weekender, col, False)
        s.flush()
        assert agent.available_slots(s, weekender.id, now) == []
        s.rollback()


def test_doctor_without_custom_hours_falls_back_to_the_globals():
    with Session(engine) as s:
        (doc,) = add_doctors(s, "Dr. Default")
        doc.open_hour = doc.close_hour = None
        for col in WORKDAY_COLUMNS:
            setattr(doc, col, None)  # a row predating the hours migration
        s.flush()

        assert agent.doctor_hours(doc) == (agent.OPEN_HOUR, agent.CLOSE_HOUR, agent.DEFAULT_WORKDAYS)
        now = datetime(2026, 8, 27, 0, 30, tzinfo=timezone.utc)
        assert agent.available_slots(s, doc.id, now) == agent.available_slots(s, None, now)
        assert [agent._fmt_slot(x) for x in agent.available_slots(s, doc.id, now)] == [
            "Thu 27 Aug, 10:00 AM", "Thu 27 Aug, 11:00 AM", "Thu 27 Aug, 12:00 PM",
        ]

        # each column falls back on its own, not all-or-nothing
        doc.open_hour = 15
        s.flush()
        o, c, days = agent.doctor_hours(doc)
        assert (o, c, days) == (15, agent.CLOSE_HOUR, agent.DEFAULT_WORKDAYS)
        s.rollback()


def test_booked_slots_still_respect_custom_hours():
    """Per-doctor hours and the conflict filter have to work together, not fight."""
    with Session(engine) as s:
        (doc,) = add_doctors(s, "Dr. Narrow")
        doc.open_hour, doc.close_hour = 10, 13
        s.flush()
        now = datetime(2026, 8, 27, 0, 30, tzinfo=timezone.utc)

        lead = new_lead(s, "9080")
        book(s, lead, doc, agent.available_slots(s, doc.id, now)[0])  # takes 10:00
        s.flush()

        assert [agent._fmt_slot(x) for x in agent.available_slots(s, doc.id, now)] == [
            "Thu 27 Aug, 11:00 AM", "Thu 27 Aug, 12:00 PM", "Fri 28 Aug, 10:00 AM",
        ]
        s.rollback()


def test_bye_closes_the_conversation_with_an_audit_row():
    with Session(engine) as s:
        lead = new_lead(s, "9070")
        lead.stage = LeadStage.contacted
        s.flush()

        # no LLM call: closing is matched deterministically, like a greeting
        agent._json_call = lambda *a, **k: (_ for _ in ()).throw(AssertionError("no LLM for a sign-off"))
        reply = agent.run(s, lead, "ok thanks, bye!")

        assert reply == prompts.SIGN_OFF
        assert lead.stage is LeadStage.closed
        audit = s.scalars(select(StageAudit).where(StageAudit.lead_id == lead.id)).all()[-1]
        assert (audit.from_stage, audit.to_stage) == (LeadStage.contacted, LeadStage.closed)
        assert audit.changed_by is ChangedBy.agent
        assert audit.reason == "conversation_closed", audit.reason
        s.rollback()


def test_closing_matches_sign_offs_only():
    close = ["bye", "Bye!", "goodbye", "thanks bye", "ok thanks bye", "that's all",
             "see you", "nothing else", "good night", "byee"]
    keep = ["bye the way can I book", "goodbye is my name", "thanks, what time?",
            "ok", "thank you", "hi", "cancel my appointment", "1"]
    for m in close:
        assert agent.CLOSING.fullmatch(m), m
    for m in keep:
        assert not agent.CLOSING.fullmatch(m), m


def test_message_after_closing_resumes_the_same_lead():
    """Same row, same history in the CRM — a resumed patient is not a new patient."""
    with Session(engine) as s:
        (menon,) = add_doctors(s, "Dr. Menon")
        lead = new_lead(s, "9071")
        lead.name = "Anita"
        lead.stage = LeadStage.qualified
        appt = book(s, lead, menon, agent.available_slots(s, doctor_id=menon.id)[0])
        s.add(Conversation(lead_id=lead.id, direction=MessageDirection.inbound, message_text="old talk"))
        s.flush()
        lead_id, before = lead.id, s.scalar(select(func.count()).select_from(Lead))

        agent._json_call = lambda *a, **k: {}  # unreachable: deterministic close
        assert agent.run(s, lead, "bye") == prompts.SIGN_OFF
        s.flush()
        assert lead.stage is LeadStage.closed

        # the resumed turn gets intake, and is told nothing about the old name
        seen = {}

        # "hey" is short-circuited by GREETING, so intake is the only LLM call
        def capture(system, user, **k):
            seen["system"], seen["user"] = system, user
            return {"reply": "Hello! May I have your name?", "name": None, "complete": False}

        agent._json_call = capture
        reply = agent.run(s, lead, "hey")

        assert "your name" in reply
        assert "Anita" not in seen["system"], "stale name must not be handed to intake"
        assert "old talk" not in seen["user"], "history is cut at the goodbye"
        assert lead.stage is LeadStage.contacted, "known lead, not a brand-new one"

        # critically: same lead row, nothing fragmented
        assert lead.id == lead_id
        assert s.scalar(select(func.count()).select_from(Lead)) == before
        assert s.scalar(select(Lead).where(Lead.phone_number == "9071")).id == lead_id
        assert [a.id for a in booked(s, lead)] == [appt.id], "appointment history intact"
        assert s.scalar(
            select(func.count()).select_from(Conversation).where(Conversation.lead_id == lead_id)
        ) >= 1, "conversation history intact"
        s.rollback()


def test_escalated_lead_cannot_say_goodbye_past_the_latch():
    """A human still needs to see the medical message; 'bye' must not close it out."""
    with Session(engine) as s:
        lead = new_lead(s, "9072")
        lead.stage = LeadStage.contacted
        fake_llm({"intent": "new_inquiry", "medical": True})
        assert agent.run(s, lead, "my gums are bleeding") == prompts.STAFF_CALLBACK

        agent._json_call = lambda *a, **k: (_ for _ in ()).throw(AssertionError("latch runs first"))
        assert agent.run(s, lead, "ok thanks bye") == prompts.STAFF_CALLBACK_REPEAT

        assert lead.stage is not LeadStage.closed
        assert lead.stage is LeadStage.contacted
        assert not s.scalars(
            select(StageAudit).where(
                StageAudit.lead_id == lead.id, StageAudit.to_stage == LeadStage.closed
            )
        ).all()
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
