ALTER TABLE model ADD COLUMN bio text NOT NULL DEFAULT '' CHECK(char_length(bio)<=1500);
CREATE INDEX fixture_profile_left ON fixture ((manifest->'bots'->0->>'model')) WHERE status='completed';
CREATE INDEX fixture_profile_right ON fixture ((manifest->'bots'->1->>'model')) WHERE status='completed';
