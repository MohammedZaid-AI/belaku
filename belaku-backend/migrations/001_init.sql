-- Belaku initial schema
BEGIN;

CREATE TYPE lead_source AS ENUM ('whatsapp_inbound', 'missed_call', 'manual');
CREATE TYPE lead_stage AS ENUM ('new', 'contacted', 'qualified', 'follow_up', 'booked', 'visited', 'lost');
CREATE TYPE message_direction AS ENUM ('inbound', 'outbound');
CREATE TYPE message_type AS ENUM ('text', 'template', 'system');
CREATE TYPE appointment_status AS ENUM ('pending', 'confirmed', 'completed', 'cancelled', 'no_show');
CREATE TYPE changed_by AS ENUM ('agent', 'staff', 'system');

CREATE TABLE leads (
    id            bigserial PRIMARY KEY,
    phone_number  text        NOT NULL UNIQUE,
    name          text,
    source        lead_source NOT NULL,
    stage         lead_stage  NOT NULL DEFAULT 'new',
    language_pref text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
-- phone_number index comes free with UNIQUE
CREATE INDEX idx_leads_stage ON leads (stage);

CREATE TABLE conversations (
    id           bigserial PRIMARY KEY,
    lead_id      bigint NOT NULL REFERENCES leads (id) ON DELETE CASCADE,
    direction    message_direction NOT NULL,
    message_text text NOT NULL,
    message_type message_type NOT NULL DEFAULT 'text',
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_conversations_lead_id ON conversations (lead_id, created_at);

CREATE TABLE appointments (
    id          bigserial PRIMARY KEY,
    lead_id     bigint NOT NULL REFERENCES leads (id) ON DELETE CASCADE,
    doctor_name text NOT NULL,
    slot_time   timestamptz NOT NULL,
    status      appointment_status NOT NULL DEFAULT 'pending',
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_appointments_lead_id ON appointments (lead_id);

CREATE TABLE stage_audit (
    id         bigserial PRIMARY KEY,
    lead_id    bigint NOT NULL REFERENCES leads (id) ON DELETE CASCADE,
    from_stage lead_stage,
    to_stage   lead_stage NOT NULL,
    changed_by changed_by NOT NULL,
    reason     text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_stage_audit_lead_id ON stage_audit (lead_id);

CREATE TABLE staff_alerts (
    id         bigserial PRIMARY KEY,
    lead_id    bigint NOT NULL REFERENCES leads (id) ON DELETE CASCADE,
    reason     text NOT NULL,
    resolved   boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_staff_alerts_unresolved ON staff_alerts (lead_id) WHERE NOT resolved;

COMMIT;
