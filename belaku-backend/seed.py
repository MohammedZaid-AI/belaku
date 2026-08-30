"""Insert 3 fake leads at different stages. Idempotent: `python seed.py`."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    ChangedBy,
    Conversation,
    Doctor,
    Lead,
    LeadSource,
    LeadStage,
    MessageDirection,
    StaffAlert,
    StageAudit,
)

now = datetime.now(timezone.utc)

LEADS = [
    dict(
        phone_number="919800000001",
        name="Anita Rao",
        source=LeadSource.whatsapp_inbound,
        stage=LeadStage.new,
        language_pref="en",
        first_message="Hi, do you do dental implants?",
    ),
    dict(
        phone_number="919800000002",
        name="Rahul Kumar",
        source=LeadSource.missed_call,
        stage=LeadStage.contacted,
        language_pref="kn",
        first_message="Missed call — agent followed up",
    ),
    dict(
        phone_number="919800000003",
        name="Priya Shetty",
        source=LeadSource.manual,
        stage=LeadStage.booked,
        language_pref="en",
        first_message="Please book me with Dr. Menon on Friday",
    ),
]


DOCTORS = [
    dict(name="Dr. Menon", specialty="General Dentistry"),
    dict(name="Dr. Kulkarni", specialty="Orthodontics"),
]


def seed_doctors(s):
    """Returns the active doctors, creating any that are missing."""
    for spec in DOCTORS:
        if s.scalar(select(Doctor).where(Doctor.name == spec["name"])):
            print(f"skip {spec['name']} (exists)")
            continue
        s.add(Doctor(**spec))
        print(f"seeded {spec['name']}")
    s.flush()

    doctors = list(s.scalars(select(Doctor).where(Doctor.active.is_(True)).order_by(Doctor.id)))

    # Rows booked before the doctors table only carry doctor_name. Link the ones whose
    # name matches; the rest keep doctor_id NULL, which is what the column allows for.
    by_name = {d.name: d.id for d in doctors}
    for appt in s.scalars(select(Appointment).where(Appointment.doctor_id.is_(None))):
        if appt.doctor_name in by_name:
            appt.doctor_id = by_name[appt.doctor_name]
            print(f"linked appointment {appt.id} -> {appt.doctor_name}")

    return doctors


def main():
    with SessionLocal() as s:
        doctors = seed_doctors(s)
        for spec in LEADS:
            first_message = spec.pop("first_message")
            if s.scalar(select(Lead).where(Lead.phone_number == spec["phone_number"])):
                print(f"skip {spec['phone_number']} (exists)")
                continue

            lead = Lead(**spec)
            s.add(lead)
            s.flush()  # need lead.id

            s.add(
                Conversation(
                    lead_id=lead.id,
                    direction=MessageDirection.inbound,
                    message_text=first_message,
                )
            )
            s.add(
                StageAudit(
                    lead_id=lead.id,
                    from_stage=None if lead.stage is LeadStage.new else LeadStage.new,
                    to_stage=lead.stage,
                    changed_by=ChangedBy.system,
                    reason="seed",
                )
            )
            if lead.stage is LeadStage.booked:
                s.add(
                    Appointment(
                        lead_id=lead.id,
                        doctor_id=doctors[0].id,
                        doctor_name=doctors[0].name,
                        slot_time=now + timedelta(days=2),
                        status=AppointmentStatus.confirmed,
                    )
                )
            if lead.stage is LeadStage.contacted:
                s.add(StaffAlert(lead_id=lead.id, reason="No reply after 2 follow-ups"))

            print(f"seeded {lead.phone_number} @ {lead.stage.value}")
        s.commit()


if __name__ == "__main__":
    main()
