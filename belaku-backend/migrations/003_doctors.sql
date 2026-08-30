-- Multi-doctor support. appointments.doctor_name stays for the rows booked before
-- this table existed; new bookings write both, so doctor_id can become the only
-- source of truth once the old rows are backfilled or aged out.
BEGIN;

CREATE TABLE doctors (
    id         bigserial PRIMARY KEY,
    name       text NOT NULL,
    specialty  text,
    active     boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE appointments ADD COLUMN IF NOT EXISTS doctor_id bigint REFERENCES doctors (id);
CREATE INDEX idx_appointments_doctor_id ON appointments (doctor_id);

COMMIT;
