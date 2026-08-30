"""Automated follow-up nudges. Started by app.main's lifespan; see test_followup.py."""

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agent import prompts
from agent.graph import _open_alert  # one definition of the escalation latch, not two
from app.db import SessionLocal
from app.models import (
    ChangedBy,
    Conversation,
    Lead,
    LeadStage,
    MessageDirection,
    MessageType,
    StageAudit,
)

log = logging.getLogger("belaku.followup")

# --- tuning knobs --------------------------------------------------------
INTERVAL = timedelta(minutes=15)
FIRST_NUDGE_AFTER = timedelta(hours=2)
SECOND_NUDGE_AFTER = timedelta(hours=24)
LOST_AFTER = timedelta(days=3)
# Only these are nudged. `closed` is absent on purpose: the patient ended the
# conversation deliberately, so chasing them is not a follow-up, it is a nuisance.
# `lost` is absent too — that is where this sweep sends leads, not one it revisits.
NUDGE_STAGES = (LeadStage.contacted, LeadStage.qualified)
# -------------------------------------------------------------------------

GATEWAY_SEND_URL = os.environ.get("GATEWAY_SEND_URL", "http://gateway:3000/send")


def send(to: str, text: str) -> None:
    httpx.post(GATEWAY_SEND_URL, json={"to": to, "text": text}, timeout=15)


def _aware(ts: datetime) -> datetime:
    """SQLite drops tzinfo on the way out; comparing it to an aware `now` would raise."""
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _idle_since(session: Session, lead: Lead) -> datetime:
    """Last time the *patient* spoke. Our own nudges must not reset the clock,
    or a lead would never age past the first tier."""
    ts = session.scalar(
        select(func.max(Conversation.created_at)).where(
            Conversation.lead_id == lead.id,
            Conversation.direction == MessageDirection.inbound,
        )
    )
    return _aware(ts or lead.created_at)


def _nudges_since(session: Session, lead: Lead, since: datetime) -> int:
    return session.scalar(
        select(func.count())
        .select_from(Conversation)
        .where(
            Conversation.lead_id == lead.id,
            Conversation.message_type == MessageType.template,
            Conversation.created_at > since,
        )
    )


def _nudge(session: Session, lead: Lead, text: str, now: datetime) -> None:
    session.add(
        Conversation(
            lead_id=lead.id,
            direction=MessageDirection.outbound,
            message_text=text,
            message_type=MessageType.template,
            created_at=now,  # the sweep's clock, so the tier counters stay consistent
        )
    )
    # route by JID: @lid leads are unreachable at `${digits}@s.whatsapp.net`
    send(lead.sender_jid or lead.phone_number, text)


def _mark_lost(session: Session, lead: Lead) -> None:
    session.add(
        StageAudit(
            lead_id=lead.id,
            from_stage=lead.stage,
            to_stage=LeadStage.lost,
            changed_by=ChangedBy.system,
            reason="no reply after automated follow-ups",
        )
    )
    lead.stage = LeadStage.lost


def run_once(session: Session, now: datetime | None = None) -> dict[str, int]:
    """One sweep. Returns per-action counts; caller gets a committed session."""
    now = now or datetime.now(timezone.utc)
    counts = {"first": 0, "second": 0, "lost": 0, "skipped": 0}

    for lead in session.scalars(select(Lead).where(Lead.stage.in_(NUDGE_STAGES))):
        # ponytail: per-lead queries; fine at MVP volume, fold into one join if the
        # sweep ever gets slow enough to notice.
        if _open_alert(session, lead.id):
            counts["skipped"] += 1  # waiting on a human — never nudge past the latch
            continue

        since = _idle_since(session, lead)
        idle = now - since
        sent = _nudges_since(session, lead, since)

        if idle >= LOST_AFTER:
            _mark_lost(session, lead)
            counts["lost"] += 1
        elif idle >= SECOND_NUDGE_AFTER and sent < 2:
            _nudge(session, lead, prompts.FOLLOW_UP_SECOND.format(name=lead.name or "there"), now)
            counts["second"] += 1
        elif idle >= FIRST_NUDGE_AFTER and sent < 1:
            _nudge(session, lead, prompts.FOLLOW_UP_FIRST.format(name=lead.name or "there"), now)
            counts["first"] += 1

    session.commit()
    return counts


def _tick() -> None:
    with SessionLocal() as session:
        counts = run_once(session)
    if any(counts.values()):
        log.info("follow-up sweep: %s", counts)


async def loop() -> None:
    """Sequential by construction: the next sweep starts only after this one returns,
    so a slow sweep delays the schedule rather than overlapping itself."""
    while True:
        await asyncio.sleep(INTERVAL.total_seconds())
        try:
            await asyncio.to_thread(_tick)
        except Exception:  # a bad sweep must not kill the scheduler
            log.exception("follow-up sweep failed")
