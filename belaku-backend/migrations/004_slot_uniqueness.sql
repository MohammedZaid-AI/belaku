-- One doctor cannot be in two places at once.
--
-- Enforced in the database, not just in the agent: available_slots() filters taken
-- slots, but two patients confirming the same slot concurrently both pass that check
-- before either writes. Only the index stops the second insert.
--
-- Partial, because cancelled appointments must not block the slot being rebooked, and
-- legacy rows with a NULL doctor_id predate the doctors table and cannot be compared.
CREATE UNIQUE INDEX IF NOT EXISTS appointments_doctor_slot_unique
    ON appointments (doctor_id, slot_time)
    WHERE doctor_id IS NOT NULL AND status <> 'cancelled';
