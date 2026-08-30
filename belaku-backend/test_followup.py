"""Follow-up sweep check. `python test_followup.py`"""

import os

os.environ.setdefault("GROQ_API_KEY", "test-key")
os.environ.setdefault("DATABASE_URL", "sqlite://")

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from agent import prompts
from app import followup
from app.models import (
    Base,
    ChangedBy,
    Conversation,
    Lead,
    LeadSource,
    LeadStage,
    MessageDirection,
    MessageType,
    StaffAlert,
    StageAudit,
)

NOW = datetime(2026, 8, 27, 12, 0, tzinfo=timezone.utc)

sent = []
followup.send = lambda to, text: sent.append((to, text))


def fresh():
    """A sweep looks at every lead, so each test needs its own database."""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sent.clear()
    return Session(engine)


def make_lead(session, phone, idle, stage=LeadStage.contacted, nudges=0, alert=False):
    """A lead whose last inbound message was `idle` ago, with `nudges` already sent since."""
    spoke_at = NOW - idle
    lead = Lead(
        phone_number=phone,
        sender_jid=f"{phone}@lid",
        name="Anita",
        source=LeadSource.whatsapp_inbound,
        stage=stage,
        created_at=spoke_at,
    )
    session.add(lead)
    session.flush()
    session.add(
        Conversation(
            lead_id=lead.id,
            direction=MessageDirection.inbound,
            message_text="hi",
            message_type=MessageType.text,
            created_at=spoke_at,
        )
    )
    for i in range(nudges):
        session.add(
            Conversation(
                lead_id=lead.id,
                direction=MessageDirection.outbound,
                message_text="earlier nudge",
                message_type=MessageType.template,
                created_at=spoke_at + timedelta(minutes=i + 1),
            )
        )
    if alert:
        session.add(StaffAlert(lead_id=lead.id, reason="medical question — needs a human"))
    session.flush()
    return lead


def test_two_hour_idle_gets_exactly_one_nudge():
    with fresh() as s:
        lead = make_lead(s, "9101", timedelta(hours=3))
        assert followup.run_once(s, NOW)["first"] == 1

        assert len(sent) == 1, sent
        to, text = sent[0]
        assert to == "9101@lid", to  # routed by JID, not rebuilt digits
        assert text == prompts.FOLLOW_UP_FIRST.format(name="Anita")

        logged = s.scalars(
            select(Conversation).where(Conversation.lead_id == lead.id).order_by(Conversation.id)
        ).all()
        assert [c.message_type for c in logged[1:]] == [MessageType.template]

        # a second sweep before the patient replies must not repeat it
        sent.clear()
        assert followup.run_once(s, NOW + timedelta(minutes=15))["first"] == 0
        assert sent == []


def test_twenty_four_hour_idle_sends_different_wording():
    with fresh() as s:
        make_lead(s, "9102", timedelta(hours=25), stage=LeadStage.qualified, nudges=1)
        assert followup.run_once(s, NOW)["second"] == 1

        to, text = sent[0]
        assert text == prompts.FOLLOW_UP_SECOND.format(name="Anita")
        assert text != prompts.FOLLOW_UP_FIRST.format(name="Anita")

        sent.clear()  # two nudges is the cap until the patient replies
        assert followup.run_once(s, NOW + timedelta(hours=1))["second"] == 0
        assert sent == []


def test_three_day_idle_moves_to_lost_with_audit():
    with fresh() as s:
        lead = make_lead(s, "9103", timedelta(days=4), nudges=2)
        assert followup.run_once(s, NOW)["lost"] == 1

        assert lead.stage is LeadStage.lost
        assert sent == [], "a lost lead gets no further messages"
        audit = s.scalar(select(StageAudit).where(StageAudit.lead_id == lead.id))
        assert audit.to_stage is LeadStage.lost
        assert audit.from_stage is LeadStage.contacted
        assert audit.changed_by is ChangedBy.system

        # and it is out of NUDGE_STAGES now, so the next sweep ignores it entirely
        assert followup.run_once(s, NOW + timedelta(days=1)) == {
            "first": 0, "second": 0, "lost": 0, "skipped": 0
        }


def test_closed_leads_are_never_nudged():
    """Closing is an intentional end state — chasing it is a nuisance, not a follow-up.
    Distinct from `lost`, which is where this sweep sends leads that go silent."""
    with fresh() as s:
        closed = make_lead(s, "9105", timedelta(days=9), stage=LeadStage.closed)
        assert followup.run_once(s, NOW) == {"first": 0, "second": 0, "lost": 0, "skipped": 0}

        assert sent == []
        assert closed.stage is LeadStage.closed, "not demoted to lost either"
        assert s.scalar(select(StageAudit).where(StageAudit.lead_id == closed.id)) is None

        # sanity: the same staleness on a contacted lead does get acted on
        stale = make_lead(s, "9106", timedelta(days=9))
        assert followup.run_once(s, NOW)["lost"] == 1
        assert stale.stage is LeadStage.lost and closed.stage is LeadStage.closed


def test_escalated_lead_is_never_touched():
    with fresh() as s:
        lead = make_lead(s, "9104", timedelta(days=9), alert=True)
        assert followup.run_once(s, NOW)["skipped"] == 1

        assert sent == []
        assert lead.stage is LeadStage.contacted, "must not be marked lost either"
        assert s.scalar(select(StageAudit).where(StageAudit.lead_id == lead.id)) is None


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
