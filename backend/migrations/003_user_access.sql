-- What an In-charge user may open, next to the cameras in user_cameras. Owner and admin ignore this column.
-- The default is what every In-charge user could open before this column existed; the audit log is opt-in.
ALTER TABLE users ADD COLUMN access_json TEXT NOT NULL DEFAULT '["live","events","alerts","system"]'
  CHECK(json_valid(access_json) AND json_type(access_json) = 'array');
