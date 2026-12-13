-- Step 15: result of the weekly file check and time of the optional backup (docs/07 s7).
ALTER TABLE clips ADD COLUMN integrity TEXT CHECK(integrity IN ('ok','corrupt','missing'));
ALTER TABLE clips ADD COLUMN verified_at INTEGER;
ALTER TABLE clips ADD COLUMN backed_up_at INTEGER;
-- A clip that was cut again has to be checked and copied again.
CREATE TRIGGER clips_new_content AFTER UPDATE OF sha256 ON clips WHEN OLD.sha256 IS NOT NEW.sha256
BEGIN
  UPDATE clips SET integrity = NULL, verified_at = NULL, backed_up_at = NULL WHERE id = NEW.id;
END;
CREATE INDEX ix_clips_expires ON clips(expires_at) WHERE expires_at IS NOT NULL;
