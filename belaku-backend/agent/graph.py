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
from sqlalchemy.orm import Session

from agent import prompts
from app.models import (
    Appointment,
    ChangedBy,
    Conversation,
    Lead,
    LeadStage,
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


# Placeholder hours until a real clinic's are known: Mon-Sat, 10:00-19:00 clinic-local.
OPEN_HOUR, CLOSE_HOUR = 10, 19  # last appointment starts at CLOSE_HOUR - 1
CLOSED_WEEKDAY = 6  # Sunday


def available_slots(now: datetime | None = None, count: int = 3) -> list[datetime]:
    """Stub calendar: the next open hours, clinic-local. Aware, so storing converts to UTC.

    ponytail: hours only — it does not check existing appointments, so it will happily
    offer a slot twice. Swap for the real calendar integration before that matters.
    """
    local = (now or datetime.now(timezone.utc)).astimezone(CLINIC_TZ)
    after = local.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

    slots: list[datetime] = []
    for day in range(14):  # bounded: two open weeks is far more than `count` needs
        d = (after + timedelta(days=day)).date()
        if d.weekday() == CLOSED_WEEKDAY:
            continue
        for hour in range(OPEN_HOUR, CLOSE_HOUR):
            slot = datetime.combine(d, time(hour), tzinfo=CLINIC_TZ)
            if slot >= after:
                slots.append(slot)
                if len(slots) == count:
                    return slots
    return slots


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

    if GREETING.fullmatch(state["message_text"].strip()):
        return {"intent": "new_inquiry", "medical": False}

    out = _json_call(
        prompts.CLASSIFY_SYSTEM,
        prompts.CLASSIFY_USER.format(history=state.get("history", ""), message=state["message_text"]),
        schema=CLASSIFY_SCHEMA,
    )
    intent = out.get("intent", "unclear")
    if intent not in {"new_inquiry", "follow_up_reply", "reschedule_request", "feedback_response"}:
        intent = "unclear"
    return {"intent": intent, "medical": bool(out.get("medical"))}


def handle_new_inquiry(state: AgentState) -> AgentState:
    session, lead = state["session"], _lead(state)
    out = _json_call(
        prompts.INTAKE_SYSTEM.format(
            clinic_name=CLINIC_NAME,
            known_name=lead.name or "unknown",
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


def handle_booking(state: AgentState) -> AgentState:
    session, lead = state["session"], _lead(state)
    slots = available_slots()
    # ponytail: only bare "1"/"2"/"3" counts as a pick; add NL slot parsing when patients type dates
    picked = re.fullmatch(r"\D*([123])\D*", state["message_text"].strip())

    if not picked:
        listing = "\n".join(f"{i}. {_fmt_slot(s)}" for i, s in enumerate(slots, 1))
        slot_msg = prompts.SLOTS_MESSAGE.format(doctor=DOCTOR, slots=listing)
        prior = state.get("reply")
        return {"reply": f"{prior}\n\n{slot_msg}" if prior else slot_msg}

    slot = slots[int(picked.group(1)) - 1]
    session.add(Appointment(lead_id=lead.id, doctor_name=DOCTOR, slot_time=slot))
    return {
        "reply": prompts.BOOKING_CONFIRMED.format(doctor=DOCTOR, slot=_fmt_slot(slot)),
        "new_stage": LeadStage.booked,
    }


def handle_unclear(state: AgentState) -> AgentState:
    """Never answers. Logs for staff and sends the callback line."""
    if not state.get("escalated"):  # one open alert per lead, not one per message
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
                reason=state.get("intent"),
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
    if state["intent"] == "reschedule_request":
        return "handle_booking"
    return "handle_new_inquiry"


def _route_intake(state: AgentState) -> str:
    if state.get("intent") == "unclear":
        return "handle_unclear"
    return "handle_booking" if state.get("new_stage") is LeadStage.qualified else "update_stage"


def build_graph():
    g = StateGraph(AgentState)
    for node in (classify_intent, handle_new_inquiry, handle_booking, handle_unclear, update_stage):
        g.add_node(node.__name__, node)
    g.set_entry_point("classify_intent")
    g.add_conditional_edges("classify_intent", _route_intent)
    g.add_conditional_edges("handle_new_inquiry", _route_intake)
    g.add_edge("handle_booking", "update_stage")
    g.add_edge("handle_unclear", "update_stage")
    g.add_edge("update_stage", END)
    return g.compile()


graph = build_graph()


def run(session: Session, lead: Lead, message_text: str) -> str:
    """Run the graph for one inbound message. Caller commits."""
    history = "\n".join(
        f"{c.direction.value}: {c.message_text}"
        for c in session.scalars(
            select(Conversation).where(Conversation.lead_id == lead.id).order_by(Conversation.created_at.desc()).limit(10)
        ).all()[::-1]
    )
    out = graph.invoke(
        {
            "session": session,
            "lead_id": lead.id,
            "message_text": message_text,
            "history": history,
            "language": lead.language_pref,
        }
    )
    return out.get("reply") or prompts.STAFF_CALLBACK
