-- D1.2 只增加系列赛、聚合统计与多人赛果字段。保留原有历史清单和回放。
CREATE TABLE d12_series (
    id text PRIMARY KEY,
    event_id text NOT NULL,
    stage_name text NOT NULL,
    execution bigint NOT NULL,
    round integer NOT NULL,
    number integer NOT NULL,
    sides jsonb NOT NULL,
    legs integer NOT NULL CHECK(legs>0),
    wins_needed integer,
    issued integer NOT NULL DEFAULT 0 CHECK(issued>=0),
    played integer NOT NULL DEFAULT 0 CHECK(played>=0),
    wins jsonb NOT NULL DEFAULT '{}',
    points jsonb NOT NULL DEFAULT '{}',
    done boolean NOT NULL DEFAULT false,
    FOREIGN KEY(event_id,stage_name) REFERENCES stage ON DELETE CASCADE,
    UNIQUE(event_id,stage_name,execution,round,number)
);
CREATE INDEX d12_series_pending ON d12_series(event_id,stage_name,issued,round,number) WHERE NOT done;
ALTER TABLE fixture ADD COLUMN series_id text REFERENCES d12_series;
ALTER TABLE result ADD COLUMN standings jsonb;
CREATE INDEX d12_result_players ON result USING gin(standings jsonb_path_ops) WHERE standings IS NOT NULL;
CREATE INDEX d12_fixture_pending ON fixture(event_id,stage_name) WHERE status='queued' AND series_id IS NOT NULL;

CREATE TABLE d12_stat (
    event_id text NOT NULL,
    stage_name text NOT NULL,
    kind text NOT NULL CHECK(kind IN ('model','team')),
    entity text NOT NULL,
    label text NOT NULL,
    matches integer NOT NULL DEFAULT 0,
    wins integer NOT NULL DEFAULT 0,
    draws integer NOT NULL DEFAULT 0,
    rank_sum bigint NOT NULL DEFAULT 0,
    score_sum bigint NOT NULL DEFAULT 0,
    squared_sum bigint NOT NULL DEFAULT 0,
    points numeric NOT NULL DEFAULT 0,
    PRIMARY KEY(event_id,stage_name,kind,entity),
    FOREIGN KEY(event_id,stage_name) REFERENCES stage ON DELETE CASCADE
);
CREATE INDEX d12_stat_player ON d12_stat(entity,event_id) WHERE kind='model';
