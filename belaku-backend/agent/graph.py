"""Clinic lead-intake graph. No clinical content ever leaves here — see prompts.GUARDRAIL."""

import json
import logging
import os
import re
from datetime import datetime, time, timedelta, timezone
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from langgraph.graph import END, StateGraph
from openai import BadRequestError, NotFoundError, OpenAI
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agent import prompts
from app.models import (
    Appointment,
    AppointmentStatus,
    ChangedBy,
    Conversation,
    Doctor,
    Lead,
    LeadStage,
    MessageDirection,
    StaffAlert,
    StageAudit,
)

load_dotenv()  # graph.py is imported before app.db, so load .env here too
log = logging.getLogger("belaku.agent")

MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
FALLBACK_MODEL = "openai/gpt-oss-20b"
CLINIC_NAME = os.environ.get("CLINIC_NAME", "the clinic")
DOCTOR = os.environ.get("DEFAULT_DOCTOR", "Dr. Menon")
# Every patient-facing time is in this zone; the DB stores UTC. Storage and display
# are different jobs — keep the conversion at the edge, never in the column.
CLINIC_TZ = ZoneInfo(os.environ.get("CLINIC_TZ", "Asia/Kolkata"))

# Groq speaks the OpenAI wire format.
client = OpenAI(
    base_url=os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
    api_key=os.environ.get("GROQ_API_KEY"),
)


class AgentState(TypedDict, total=False):
    session: Session  # ponytail: state carries the Session; fine while checkpointer is None
    lead_id: int
    message_text: str
    history: str
    language: str
    known_name: str | None
    intent: str
    medical: bool
    escalated: bool  # already waiting on staff; do not alert again, do not resume intake
    alert_reason: str | None
    reply: str
    new_stage: LeadStage | None
    audit_reason: str | None  # overrides intent as the stage_audit reason
    resumed: bool  # first message after a 'closed' conversation


# Fallback hours for a doctor with nothing recorded: Mon-Sat, 10:00-19:00 clinic-local.
# Per-doctor values on the doctors table win; see doctor_hours().
OPEN_HOUR, CLOSE_HOUR = 10, 19  # last appointment starts at CLOSE_HOUR - 1
CLOSED_WEEKDAY = 6  # Sunday
DEFAULT_WORKDAYS = frozenset(range(7)) - {CLOSED_WEEKDAY}


def active_doctors(session: Session) -> list[Doctor]:
    """Bookable doctors, oldest first so the numbering a patient sees is stable."""
    return list(session.scalars(select(Doctor).where(Doctor.active.is_(True)).order_by(Doctor.id)))


def _instant(ts: datetime) -> datetime:
    """One comparable instant, whatever the driver hands back.

    Postgres returns aware UTC. SQLite has no timestamptz and returns the clinic-local
    wall clock we wrote, tzinfo stripped — so a naive value is clinic-local here. (This
    is the opposite of followup._aware, which reads naive created_at values as UTC
    because that is what those columns were written from.)
    """
    return (ts if ts.tzinfo else ts.replace(tzinfo=CLINIC_TZ)).astimezone(timezone.utc)


def doctor_hours(doctor: Doctor | None) -> tuple[int, int, set[int]]:
    """(open_hour, close_hour, weekdays worked) for a doctor, falling back per field.

    Each column falls back on its own: a row that has hours but no day flags keeps its
    hours and gets the default week, rather than an all-or-nothing default.
    """
    if doctor is None:
        return OPEN_HOUR, CLOSE_HOUR, DEFAULT_WORKDAYS

    days = doctor.working_days()
    return (
        OPEN_HOUR if doctor.open_hour is None else doctor.open_hour,
        CLOSE_HOUR if doctor.close_hour is None else doctor.close_hour,
        DEFAULT_WORKDAYS if days is None else days,
    )


def _open_hours(now: datetime | None, limit: int, doctor: Doctor | None = None) -> list[datetime]:
    """Working-hours candidates, clinic-local and aware. Says nothing about bookings."""
    open_hour, close_hour, workdays = doctor_hours(doctor)
    if not workdays or open_hour >= close_hour:
        return []  # a doctor configured with no working time has nothing to offer

    local = (now or datetime.now(timezone.utc)).astimezone(CLINIC_TZ)
    after = local.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

    out: list[datetime] = []
    for day in range(14):  # bounded: two open weeks is far more than `limit` needs
        d = (after + timedelta(days=day)).date()
        if d.weekday() not in workdays:
            continue
        for hour in range(open_hour, close_hour):
            slot = datetime.combine(d, time(hour), tzinfo=CLINIC_TZ)
            if slot >= after:
                out.append(slot)
                if len(out) == limit:
                    return out
    return out


def available_slots(
    session: Session, doctor_id: int | None = None, now: datetime | None = None, count: int = 3
) -> list[datetime]:
    """The doctor's next free hours, clinic-local. Aware, so storing converts to UTC.

    Filtering here is a courtesy, not the guarantee: two patients can both be offered a
    slot before either confirms. appointments_doctor_slot_unique is what actually stops
    the double booking — see handle_booking.

    Hours and working days come from the doctor's own row, falling back to the module
    defaults for anything not recorded.

    ponytail: still a fixed window of candidates and no per-day exceptions (holidays,
    a one-off afternoon off). Those belong in the real calendar integration.
    """
    doctor = session.get(Doctor, doctor_id) if doctor_id is not None else None
    candidates = _open_hours(now, count * 6, doctor)  # room to skip a run of booked hours
    if doctor_id is None:
        return candidates[:count]

    taken = {
        _instant(t)
        for t in session.scalars(
            select(Appointment.slot_time).where(
                Appointment.doctor_id == doctor_id,
                Appointment.status != AppointmentStatus.cancelled,
                Appointment.slot_time.in_(candidates),
            )
        )
    }
    return [c for c in candidates if _instant(c) not in taken][:count]


def _fmt_slot(slot: datetime) -> str:
    """Patient-facing times are always clinic-local. Formatting an aware datetime
    without this prints whatever zone it happens to carry — a UTC slot rendered as
    "08:00 PM" reads as 8pm to the patient but is 1:30am for the clinic."""
    return f"{slot.astimezone(CLINIC_TZ):%a %d %b, %I:%M %p}"


# Strict schemas are enforced server-side, so the model cannot emit invalid JSON.
CLASSIFY_SCHEMA = {
    "name": "intent_classification",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "intent": {
                "type": "string",
                "enum": [
                    "new_inquiry",
                    "follow_up_reply",
                    "reschedule_request",
                    "cancel_request",
                    "feedback_response",
                    "unclear",
                ],
            },
            "medical": {"type": "boolean"},
        },
        "required": ["intent", "medical"],
        "additionalProperties": False,
    },
}

INTAKE_SCHEMA = {
    "name": "intake_turn",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "reply": {"type": "string"},
            "name": {"type": ["string", "null"]},
            "reason": {"type": ["string", "null"]},
            "complete": {"type": "boolean"},
        },
        "required": ["reply", "name", "reason", "complete"],
        "additionalProperties": False,
    },
}


def _completion(model: str, system: str, user: str, max_tokens: int, schema: dict | None):
    return client.chat.completions.create(
        model=model,
        max_tokens=max_tokens,
        reasoning_effort="low",  # gpt-oss reasoning is billed out of max_tokens; these tasks are simple
        response_format=(
            {"type": "json_schema", "json_schema": schema} if schema else {"type": "json_object"}
        ),
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )


def _simplified(system: str, schema: dict | None) -> str:
    """Retry prompt: drop the long instructions, never the guardrail."""
    shape = json.dumps(schema["schema"]["properties"]) if schema else "a JSON object"
    return prompts.GUARDRAIL + f"\nRespond with raw JSON only, matching: {shape}"


def _json_call(
    system: str, user: str, max_tokens: int = 2048, schema: dict | None = None
) -> dict[str, Any]:
    """One Groq call that must answer with a JSON object. Retries once, then {}."""
    global MODEL
    for attempt, sys_prompt in enumerate((system, _simplified(system, schema)), 1):
        try:
            resp = _completion(MODEL, sys_prompt, user, max_tokens, schema)
        except NotFoundError:
            # ponytail: account may not have the 120b; downgrade once, then stay there
            log.warning("%s unavailable, falling back to %s", MODEL, FALLBACK_MODEL)
            MODEL = FALLBACK_MODEL
            resp = _completion(MODEL, sys_prompt, user, max_tokens, schema)
        except BadRequestError as e:
            log.warning("attempt %s rejected by groq: %s", attempt, _failed_generation(e))
            continue

        choice = resp.choices[0]
        text = (choice.message.content or "").strip()
        text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        log.warning(
            "attempt %s returned unusable content (finish_reason=%s, usage=%s): %r",
            attempt,
            choice.finish_reason,
            getattr(resp, "usage", None),
            text or "<empty>",
        )
    return {}


def _failed_generation(err: BadRequestError) -> str:
    """Groq puts what the model actually produced in error.failed_generation."""
    body = getattr(err, "body", None) or {}
    if isinstance(body, dict):
        detail = body.get("error", body)
        if isinstance(detail, dict):
            return repr(detail.get("failed_generation") or detail.get("message") or detail)
    return repr(err)


# --- nodes ---------------------------------------------------------------


# A bare greeting is the most common opening message and must never be treated as
# unclear. Matched here so it does not depend on the model's confidence — and a
# greeting this narrow cannot carry clinical content, so skipping the call is safe.
GREETING = re.compile(
    r"(hi+|hey+|hello+|yo|hola|namaste|good\s+(morning|afternoon|evening|day))[\s!.,?]*",
    re.I,
)


# Sign-offs are matched here for the same reason greetings are: the phrasing is narrow
# and deterministic, and ending a conversation should not hinge on model confidence.
# Deliberately not an LLM intent — a false positive hangs up on a patient mid-request.
# Filler is bounded rather than starred: nested quantifiers over an alternation are how
# you get a regex that hangs on a long message that never matches.
_FILLER = r"(?:(?:ok(?:ay)?|alright|cool|great|perfect|thanks?|thank\s+you|ty)[\s,.!]*){0,3}"
CLOSING = re.compile(
    _FILLER
    + r"(?:bye+|goodbye|good\s*night|see\s+(?:you|ya)|that(?:'?s| is)\s+all|nothing\s+else|"
    r"i'?m\s+done|we'?re\s+done|all\s+good)"
    r"[\s!.,?]*" + _FILLER,
    re.I,
)


def _open_alert(session: Session, lead_id: int) -> bool:
    return (
        session.scalar(
            select(StaffAlert.id)
            .where(StaffAlert.lead_id == lead_id, StaffAlert.resolved.is_(False))
            .limit(1)
        )
        is not None
    )


def classify_intent(state: AgentState) -> AgentState:
    # A lead waiting on a human stays with the human: escalation ends only when
    # staff resolve the alert, never because the patient sent another message.
    # ponytail: any open alert holds the lead, not only medical ones. Add an alert
    # type column if benign alerts (garbled output) turn out to hold leads too long.
    if _open_alert(state["session"], state["lead_id"]):
        return {"intent": "unclear", "escalated": True}

    text_in = state["message_text"].strip()
    # Checked after the latch on purpose: a lead waiting on staff cannot sign off.
    if CLOSING.fullmatch(text_in):
        return {"intent": "closing", "medical": False}

    if GREETING.fullmatch(text_in):
        return {"intent": "new_inquiry", "medical": False}

    out = _json_call(
        prompts.CLASSIFY_SYSTEM,
        prompts.CLASSIFY_USER.format(history=state.get("history", ""), message=state["message_text"]),
        schema=CLASSIFY_SCHEMA,
    )
    intent = out.get("intent", "unclear")
    if intent not in {
        "new_inquiry",
        "follow_up_reply",
        "reschedule_request",
        "cancel_request",
        "feedback_response",
    }:
        intent = "unclear"
    return {"intent": intent, "medical": bool(out.get("medical"))}


def handle_new_inquiry(state: AgentState) -> AgentState:
    session, lead = state["session"], _lead(state)
    out = _json_call(
        prompts.INTAKE_SYSTEM.format(
            clinic_name=CLINIC_NAME,
            # resumed: the name we hold predates the goodbye, so ask again rather than
            # greeting them with possibly-stale details
            known_name="unknown" if state.get("resumed") else (lead.name or "unknown"),
            known_reason="see conversation",
            language=state.get("language") or "the patient's language",
        ),
        prompts.CLASSIFY_USER.format(history=state.get("history", ""), message=state["message_text"]),
        schema=INTAKE_SCHEMA,
    )
    if not out.get("reply"):  # model misbehaved — hand to staff rather than guess
        return {"intent": "unclear", "alert_reason": "intake model returned no reply"}

    if out.get("name") and not lead.name:
        lead.name = out["name"]
        session.add(lead)

    complete = bool(out.get("complete"))
    return {
        "reply": out["reply"],
        "new_stage": LeadStage.qualified if complete else LeadStage.contacted,
    }


def _last_outbound(session: Session, lead_id: int) -> str:
    """What we asked the patient last.

    ponytail: the graph has no checkpointer, so "which question is this answering?"
    is read back off the transcript. Give leads a pending_question column, or turn on
    a LangGraph checkpointer, if this ever needs to survive more than one question.
    """
    return (
        session.scalar(
            select(Conversation.message_text)
            .where(
                Conversation.lead_id == lead_id,
                Conversation.direction == MessageDirection.outbound,
            )
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
            .limit(1)
        )
        or ""
    )


def _pick(message_text: str, upper: int) -> int | None:
    """A bare '1'..'N' and nothing else. ponytail: add NL parsing when patients type dates."""
    m = re.fullmatch(r"\D*(\d+)\D*", message_text.strip())
    n = int(m.group(1)) if m else 0
    return n - 1 if 1 <= n <= upper else None


def _slots_reply(
    session: Session, doctor_id: int | None, doctor: str, preamble: str = ""
) -> str:
    """The 'here is what's free' message. Shared by first booking and reschedule."""
    fresh = available_slots(session, doctor_id=doctor_id)
    if not fresh:
        return prompts.NO_SLOTS.format(doctor=doctor)
    listing = "\n".join(f"{i}. {_fmt_slot(s)}" for i, s in enumerate(fresh, 1))
    body = prompts.SLOTS_MESSAGE.format(doctor=doctor, slots=listing)
    return f"{preamble}\n\n{body}" if preamble else body


def _active_appointment(session: Session, lead_id: int) -> Appointment | None:
    """The lead's live booking, latest first.

    ponytail: 'not cancelled' includes a completed visit, so a patient who already came
    in could reschedule it. Harmless while nothing sets `completed`; narrow the filter
    when a real check-in flow starts writing that status.
    """
    return session.scalar(
        select(Appointment)
        .where(
            Appointment.lead_id == lead_id,
            Appointment.status != AppointmentStatus.cancelled,
        )
        .order_by(Appointment.slot_time.desc())
        .limit(1)
    )


def handle_reschedule(state: AgentState) -> AgentState:
    """Free the old slot, then offer fresh ones with the same doctor."""
    session, lead = state["session"], _lead(state)
    appt = _active_appointment(session, lead.id)
    if appt is None:
        return {"reply": prompts.NO_APPOINTMENT}

    was = _fmt_slot(appt.slot_time)
    # Cancelling first is what frees the hour: appointments_doctor_slot_unique only
    # counts non-cancelled rows, so the patient can pick their old slot back if they want.
    appt.status = AppointmentStatus.cancelled
    session.flush()

    reply = _slots_reply(
        session, appt.doctor_id, appt.doctor_name, prompts.RESCHEDULING.format(slot=was)
    )
    # back to qualified: update_stage writes the audit row with intent as the reason
    return {"reply": reply, "new_stage": LeadStage.qualified}


def handle_cancel(state: AgentState) -> AgentState:
    session, lead = state["session"], _lead(state)
    appt = _active_appointment(session, lead.id)
    if appt is None:
        return {"reply": prompts.NO_APPOINTMENT}

    appt.status = AppointmentStatus.cancelled
    session.flush()
    return {
        "reply": prompts.CANCELLED.format(doctor=appt.doctor_name, slot=_fmt_slot(appt.slot_time)),
        # qualified, not lost: they have been through intake and may well rebook
        "new_stage": LeadStage.qualified,
    }


HONORIFIC = re.compile(r"^(dr\.?|doctor|prof\.?)$", re.I)
_WORD = re.compile(r"[a-z]+")


def _name_tokens(full_name: str) -> set[str]:
    """"Dr. Anita Rao" -> {"anita", "rao"}. The honorific is not a name."""
    return {w for w in _WORD.findall(full_name.lower()) if not HONORIFIC.fullmatch(w)}


def mentioned_doctor(session: Session, lead_id: int, message_text: str, doctors: list[Doctor]):
    """The one doctor the patient named in their own words, or None.

    None covers both "nobody was named" and "more than one matched", because the answer
    to each is the same: ask. A misspelling simply fails to match and asks too, which is
    what we want — guessing the wrong doctor is worse than one extra question.

    ponytail: whole-word match on the doctor's own name parts, per spec. A patient whose
    own name matches a doctor's could self-select; add a "dr" cue requirement if that
    ever happens in practice.
    """
    # Only what the *patient* wrote: our own messages name doctors constantly (the
    # numbered list names all of them), so scanning outbound text would match everything.
    said = [message_text, *session.scalars(
        select(Conversation.message_text)
        .where(
            Conversation.lead_id == lead_id,
            Conversation.direction == MessageDirection.inbound,
        )
        .order_by(Conversation.created_at.desc(), Conversation.id.desc())
        .limit(10)
    )]
    words = set(_WORD.findall(" ".join(said).lower()))

    # Score by how much of the name matched, so "Dr Anita Rao" beats the other Rao.
    # A bare "Rao" ties between them and stays ambiguous, which is the point.
    scored = [(len(_name_tokens(d.name) & words), d) for d in doctors]
    best = max((n for n, _ in scored), default=0)
    if not best:
        return None
    top = [d for n, d in scored if n == best]
    return top[0] if len(top) == 1 else None


def handle_booking(state: AgentState) -> AgentState:
    session, lead = state["session"], _lead(state)
    doctors = active_doctors(session)
    last = _last_outbound(session, lead.id)
    prior = state.get("reply")

    def send(body: str) -> AgentState:
        return {"reply": f"{prior}\n\n{body}" if prior else body}

    if not doctors:
        # ponytail: falls back to the single configured doctor so an empty table cannot
        # block bookings. Remove once the doctors table is the only source.
        doctor, doctor_id = DOCTOR, None
    elif len(doctors) == 1:
        doctor, doctor_id = doctors[0].name, doctors[0].id  # one doctor: never ask
    else:
        picked_doctor = None
        if prompts.DOCTOR_ASK in last:
            chosen = _pick(state["message_text"], len(doctors))
            picked_doctor = doctors[chosen] if chosen is not None else None
        else:
            # the slot listing names the doctor it was for — that choice still stands,
            # so picking a slot does not send the patient back to the doctor question
            picked_doctor = next((d for d in doctors if d.name in last), None)
            # ...and if they simply told us ("I want to see Dr Menon"), do not make
            # them pick their own doctor out of a numbered list
            if picked_doctor is None:
                picked_doctor = mentioned_doctor(session, lead.id, state["message_text"], doctors)

        if picked_doctor is None:
            listing = "\n".join(
                f"{i}. {d.name}" + (f" — {d.specialty}" if d.specialty else "")
                for i, d in enumerate(doctors, 1)
            )
            return send(prompts.DOCTOR_CHOICE.format(doctors=listing))
        doctor, doctor_id = picked_doctor.name, picked_doctor.id

    slots = available_slots(session, doctor_id=doctor_id)
    # A number right after the doctor question answered *that*, so offer slots rather
    # than reading it as a slot pick.
    picked = None if prompts.DOCTOR_ASK in last else _pick(state["message_text"], len(slots))

    def offer(preamble: str = "") -> AgentState:
        return send(_slots_reply(session, doctor_id, doctor, preamble))

    if picked is None:
        return offer()

    slot = slots[picked]
    try:
        # A savepoint, not the outer transaction: a losing race must not discard the
        # inbound message the caller already recorded.
        with session.begin_nested():
            session.add(
                Appointment(
                    lead_id=lead.id, doctor_id=doctor_id, doctor_name=doctor, slot_time=slot
                )
            )
            session.flush()
    except IntegrityError:
        # Someone confirmed this slot between us offering it and them picking it.
        log.info("slot %s for doctor %s taken mid-booking; re-offering", slot, doctor_id)
        return offer(prompts.SLOT_TAKEN.format(slot=_fmt_slot(slot)))

    return {
        "reply": prompts.BOOKING_CONFIRMED.format(doctor=doctor, slot=_fmt_slot(slot)),
        "new_stage": LeadStage.booked,
    }


def handle_closing(state: AgentState) -> AgentState:
    """Patient signed off. Everything is kept — this lead resumes, it is not lost."""
    return {
        "reply": prompts.SIGN_OFF,
        "new_stage": LeadStage.closed,
        "audit_reason": "conversation_closed",
    }


def handle_unclear(state: AgentState) -> AgentState:
    """Never answers. Logs for staff and sends a callback line.

    `escalated` is set by classify_intent when an alert was already open *before* this
    message, so it is exactly the first-vs-subsequent test: still one alert per lead,
    now with an acknowledgment instead of the same canned line over and over.
    """
    if state.get("escalated"):
        return {"reply": prompts.STAFF_CALLBACK_REPEAT}

    reason = state.get("alert_reason") or (
        "medical question — needs a human"
        if state.get("medical")
        else f"{state.get('intent')} — needs a human"
    )
    state["session"].add(StaffAlert(lead_id=state["lead_id"], reason=reason))
    return {"reply": prompts.STAFF_CALLBACK}


def update_stage(state: AgentState) -> AgentState:
    """Every stage transition passes through here, so stage_audit is never skipped."""
    new_stage = state.get("new_stage")
    lead = _lead(state)
    if new_stage and new_stage is not lead.stage:
        state["session"].add(
            StageAudit(
                lead_id=lead.id,
                from_stage=lead.stage,
                to_stage=new_stage,
                changed_by=ChangedBy.agent,
                reason=state.get("audit_reason") or state.get("intent"),
            )
        )
        lead.stage = new_stage
        state["session"].add(lead)
    return {}


def _lead(state: AgentState) -> Lead:
    return state["session"].get(Lead, state["lead_id"])


# --- wiring --------------------------------------------------------------


def _route_intent(state: AgentState) -> str:
    if state.get("medical") or state["intent"] in ("unclear", "feedback_response"):
        # ponytail: feedback goes to staff too; give it its own node when feedback volume matters
        return "handle_unclear"
    if state["intent"] == "closing":
        return "handle_closing"
    if state["intent"] == "cancel_request":
        return "handle_cancel"
    if state["intent"] == "reschedule_request":
        return "handle_reschedule"
    # A qualified lead has finished intake, so their next message is about scheduling —
    # picking a slot, picking a doctor, or asking what is free. Routing on stage rather
    # than on the intent label keeps a bare "2" out of the intake model.
    if _lead(state).stage is LeadStage.qualified:
        return "handle_booking"
    return "handle_new_inquiry"


def _route_intake(state: AgentState) -> str:
    if state.get("intent") == "unclear":
        return "handle_unclear"
    return "handle_booking" if state.get("new_stage") is LeadStage.qualified else "update_stage"


def build_graph():
    g = StateGraph(AgentState)
    for node in (
        classify_intent,
        handle_new_inquiry,
        handle_booking,
        handle_reschedule,
        handle_cancel,
        handle_closing,
        handle_unclear,
        update_stage,
    ):
        g.add_node(node.__name__, node)
    g.set_entry_point("classify_intent")
    g.add_conditional_edges("classify_intent", _route_intent)
    g.add_conditional_edges("handle_new_inquiry", _route_intake)
    for node in (
        "handle_booking",
        "handle_reschedule",
        "handle_cancel",
        "handle_closing",
        "handle_unclear",
    ):
        g.add_edge(node, "update_stage")
    g.add_edge("update_stage", END)
    return g.compile()


graph = build_graph()


def _closed_at(session: Session, lead_id: int) -> datetime | None:
    """When this lead last said goodbye, if they did."""
    return session.scalar(
        select(StageAudit.created_at)
        .where(StageAudit.lead_id == lead_id, StageAudit.to_stage == LeadStage.closed)
        .order_by(StageAudit.created_at.desc(), StageAudit.id.desc())
        .limit(1)
    )


def run(session: Session, lead: Lead, message_text: str) -> str:
    """Run the graph for one inbound message. Caller commits."""
    q = select(Conversation).where(Conversation.lead_id == lead.id)

    # A closed conversation starts over: the same lead row, the same appointments and
    # transcript in the CRM, but the agent is not handed last month's half-finished
    # intake as if it were still live. Cutting history at the goodbye is what makes the
    # resume behave like a fresh conversation on every turn, not just the first one.
    closed_at = _closed_at(session, lead.id)
    if closed_at is not None:
        q = q.where(Conversation.created_at > closed_at)

    history = "\n".join(
        f"{c.direction.value}: {c.message_text}"
        for c in session.scalars(
            q.order_by(Conversation.created_at.desc(), Conversation.id.desc()).limit(10)
        ).all()[::-1]
    )
    out = graph.invoke(
        {
            "session": session,
            "lead_id": lead.id,
            "message_text": message_text,
            "history": history,
            "language": lead.language_pref,
            # stale by definition: re-ask rather than greet them by a name from before
            "resumed": lead.stage is LeadStage.closed,
        }
    )
    return out.get("reply") or prompts.STAFF_CALLBACK
