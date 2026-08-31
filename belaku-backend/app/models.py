import enum
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class LeadSource(enum.Enum):
    whatsapp_inbound = "whatsapp_inbound"
    missed_call = "missed_call"
    manual = "manual"


class LeadStage(enum.Enum):
    new = "new"
    contacted = "contacted"
    qualified = "qualified"
    follow_up = "follow_up"
    booked = "booked"
    visited = "visited"
    lost = "lost"
    closed = "closed"  # patient said goodbye; resumable, unlike lost


class MessageDirection(enum.Enum):
    inbound = "inbound"
    outbound = "outbound"


class MessageType(enum.Enum):
    text = "text"
    template = "template"
    system = "system"
    voice_transcript = "voice_transcript"  # spoken by the patient, transcribed by app.stt


class AppointmentStatus(enum.Enum):
    pending = "pending"
    confirmed = "confirmed"
    completed = "completed"
    cancelled = "cancelled"
    no_show = "no_show"


class ChangedBy(enum.Enum):
    agent = "agent"
    staff = "staff"
    system = "system"


def _enum(py_enum, name):
    return Enum(py_enum, name=name, native_enum=True, create_type=False)


# bigserial in Postgres; SQLite only auto-increments plain INTEGER (used by test_agent.py)
_ID = BigInteger().with_variant(Integer, "sqlite")


def _pk():
    return mapped_column(_ID, primary_key=True, autoincrement=True)


def _lead_fk():
    return mapped_column(_ID, ForeignKey("leads.id", ondelete="CASCADE"), nullable=False)


def _created_at():
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Lead(Base):
    __tablename__ = "leads"

    id: Mapped[int] = _pk()
    phone_number: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    # full WhatsApp JID (…@s.whatsapp.net or …@lid) — replies route here, not to the digits.
    # Nullable: manual/missed-call leads have never messaged us.
    sender_jid: Mapped[str | None] = mapped_column(String)
    name: Mapped[str | None] = mapped_column(String)
    source: Mapped[LeadSource] = mapped_column(_enum(LeadSource, "lead_source"), nullable=False)
    stage: Mapped[LeadStage] = mapped_column(
        _enum(LeadStage, "lead_stage"), nullable=False, server_default=LeadStage.new.value
    )
    language_pref: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    conversations: Mapped[list["Conversation"]] = relationship(back_populates="lead")
    appointments: Mapped[list["Appointment"]] = relationship(back_populates="lead")

    __table_args__ = (Index("idx_leads_stage", "stage"),)


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[int] = _pk()
    lead_id: Mapped[int] = _lead_fk()
    direction: Mapped[MessageDirection] = mapped_column(
        _enum(MessageDirection, "message_direction"), nullable=False
    )
    message_text: Mapped[str] = mapped_column(Text, nullable=False)
    message_type: Mapped[MessageType] = mapped_column(
        _enum(MessageType, "message_type"), nullable=False, server_default=MessageType.text.value
    )
    created_at: Mapped[datetime] = _created_at()

    lead: Mapped[Lead] = relationship(back_populates="conversations")

    __table_args__ = (Index("idx_conversations_lead_id", "lead_id", "created_at"),)


class Doctor(Base):
    __tablename__ = "doctors"

    id: Mapped[int] = _pk()
    name: Mapped[str] = mapped_column(String, nullable=False)
    specialty: Mapped[str | None] = mapped_column(String)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = _created_at()


class Appointment(Base):
    __tablename__ = "appointments"

    id: Mapped[int] = _pk()
    lead_id: Mapped[int] = _lead_fk()
    # doctor_name is kept in step with doctor_id on new bookings; rows created before
    # the doctors table have only the name.
    doctor_id: Mapped[int | None] = mapped_column(_ID, ForeignKey("doctors.id"))
    doctor_name: Mapped[str] = mapped_column(String, nullable=False)
    slot_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[AppointmentStatus] = mapped_column(
        _enum(AppointmentStatus, "appointment_status"),
        nullable=False,
        server_default=AppointmentStatus.pending.value,
    )
    created_at: Mapped[datetime] = _created_at()

    lead: Mapped[Lead] = relationship(back_populates="appointments")

    # See migrations/004_slot_uniqueness.sql. Partial so cancelled rows free the slot and
    # pre-doctors rows (doctor_id NULL) are exempt. Both dialects are given the predicate
    # so the tests exercise the same guarantee production has.
    __table_args__ = (
        Index("idx_appointments_lead_id", "lead_id"),
        Index("idx_appointments_doctor_id", "doctor_id"),
        Index(
            "appointments_doctor_slot_unique",
            "doctor_id",
            "slot_time",
            unique=True,
            postgresql_where=text("doctor_id IS NOT NULL AND status <> 'cancelled'"),
            sqlite_where=text("doctor_id IS NOT NULL AND status <> 'cancelled'"),
        ),
    )


class StageAudit(Base):
    __tablename__ = "stage_audit"

    id: Mapped[int] = _pk()
    lead_id: Mapped[int] = _lead_fk()
    from_stage: Mapped[LeadStage | None] = mapped_column(_enum(LeadStage, "lead_stage"))
    to_stage: Mapped[LeadStage] = mapped_column(_enum(LeadStage, "lead_stage"), nullable=False)
    changed_by: Mapped[ChangedBy] = mapped_column(_enum(ChangedBy, "changed_by"), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (Index("idx_stage_audit_lead_id", "lead_id"),)


class StaffAlert(Base):
    __tablename__ = "staff_alerts"

    id: Mapped[int] = _pk()
    lead_id: Mapped[int] = _lead_fk()
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    # default=False so the ORM sends a real boolean: a *string* server_default renders as
    # DEFAULT 'false', which Postgres casts but SQLite stores as the text "false" —
    # and then `resolved IS false` matches nothing. text() keeps the DDL unquoted too.
    resolved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = _created_at()
