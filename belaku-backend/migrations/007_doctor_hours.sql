-- Per-doctor working hours, replacing the global OPEN_HOUR/CLOSE_HOUR/CLOSED_WEEKDAY
-- constants in agent/graph.py.
--
-- Seven boolean columns rather than a boolean[]: the agent tests run on SQLite, which
-- has no array type and no SQLAlchemy variant for one, so an array column would make
-- per-doctor scheduling untestable. Seven booleans behave the same on both dialects,
-- map one-to-one onto the dashboard's day toggles, and stay legible in a table editor.
--
-- Nullable with a default: the default backfills existing rows so nothing changes
-- behaviour today, and NULL still means "use the global default" for any row that
-- predates this or is deliberately cleared.
BEGIN;

ALTER TABLE doctors ADD COLUMN IF NOT EXISTS open_hour  integer DEFAULT 10;
ALTER TABLE doctors ADD COLUMN IF NOT EXISTS close_hour integer DEFAULT 19;

-- Mon-Sat by default, closed Sunday: exactly what CLOSED_WEEKDAY = 6 did globally.
ALTER TABLE doctors ADD COLUMN IF NOT EXISTS works_mon boolean DEFAULT true;
ALTER TABLE doctors ADD COLUMN IF NOT EXISTS works_tue boolean DEFAULT true;
ALTER TABLE doctors ADD COLUMN IF NOT EXISTS works_wed boolean DEFAULT true;
ALTER TABLE doctors ADD COLUMN IF NOT EXISTS works_thu boolean DEFAULT true;
ALTER TABLE doctors ADD COLUMN IF NOT EXISTS works_fri boolean DEFAULT true;
ALTER TABLE doctors ADD COLUMN IF NOT EXISTS works_sat boolean DEFAULT true;
ALTER TABLE doctors ADD COLUMN IF NOT EXISTS works_sun boolean DEFAULT false;

-- An appointment starts on the hour and the last one starts at close_hour - 1, so
-- close_hour must be strictly greater than open_hour or the doctor has no slots.
ALTER TABLE doctors DROP CONSTRAINT IF EXISTS doctors_hours_ordered;
ALTER TABLE doctors ADD CONSTRAINT doctors_hours_ordered CHECK (
    open_hour IS NULL OR close_hour IS NULL
    OR (open_hour >= 0 AND close_hour <= 24 AND open_hour < close_hour)
);

COMMIT;
