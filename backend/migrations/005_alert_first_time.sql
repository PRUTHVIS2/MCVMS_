-- A repeated alert is one row whose created_at moves to the newest time, so the first time was lost.
-- Alerts that were already repeated before this migration keep NULL: their first time is not known any more.
ALTER TABLE alerts ADD COLUMN first_at INTEGER;
UPDATE alerts SET first_at = created_at WHERE count = 1;
