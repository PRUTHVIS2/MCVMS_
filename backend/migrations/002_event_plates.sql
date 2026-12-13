-- Step 13: plate of an event, searchable by any part of it (docs/03).
-- plate_key is upper-case A-Z0-9 without spaces, NULL when nothing was read. The triggers keep the index in step.
ALTER TABLE events ADD COLUMN plate_key TEXT;

CREATE VIRTUAL TABLE events_plate_fts USING fts5(event_id UNINDEXED, plate_key, tokenize='trigram');

CREATE TRIGGER events_plate_ins AFTER INSERT ON events WHEN NEW.plate_key IS NOT NULL
BEGIN
  INSERT INTO events_plate_fts(event_id, plate_key) VALUES (NEW.id, NEW.plate_key);
END;

CREATE TRIGGER events_plate_upd AFTER UPDATE OF plate_key ON events WHEN OLD.plate_key IS NOT NEW.plate_key
BEGIN
  DELETE FROM events_plate_fts WHERE event_id = OLD.id;
  INSERT INTO events_plate_fts(event_id, plate_key) SELECT NEW.id, NEW.plate_key WHERE NEW.plate_key IS NOT NULL;
END;

CREATE TRIGGER events_plate_del AFTER DELETE ON events WHEN OLD.plate_key IS NOT NULL
BEGIN
  DELETE FROM events_plate_fts WHERE event_id = OLD.id;
END;
