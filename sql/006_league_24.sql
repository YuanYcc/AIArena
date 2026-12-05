-- 已有年度席位在两个半年度均可查询；历史赛事继续引用原规则版本。
ALTER TABLE seat ADD COLUMN half smallint NOT NULL DEFAULT 1 CHECK(half IN (1,2));
ALTER TABLE seat DROP CONSTRAINT seat_pkey, DROP CONSTRAINT seat_season_model_id_key,
    DROP CONSTRAINT seat_position_check;
ALTER TABLE seat ADD PRIMARY KEY(season,half,position), ADD UNIQUE(season,half,model_id),
    ADD CONSTRAINT seat_position_check CHECK(position BETWEEN 1 AND 24);
INSERT INTO seat(season,position,model_id,half)
    SELECT season,position,model_id,2 FROM seat WHERE half=1;

ALTER TABLE protected_seat ADD COLUMN half smallint NOT NULL DEFAULT 1 CHECK(half IN (1,2));
ALTER TABLE protected_seat DROP CONSTRAINT protected_seat_pkey, DROP CONSTRAINT protected_seat_position_check;
ALTER TABLE protected_seat ADD PRIMARY KEY(season,half,position),
    ADD CONSTRAINT protected_seat_position_check CHECK(position BETWEEN 1 AND 24);
INSERT INTO protected_seat(season,position,half)
    SELECT season,position,2 FROM protected_seat WHERE half=1;

ALTER TABLE event DROP CONSTRAINT event_kind_check;
ALTER TABLE event ADD CONSTRAINT event_kind_check
    CHECK(kind IN ('monthly','quarterly','major','challenge','special','invitational','play_in'));

CREATE TABLE league_rollout (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    enabled_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
INSERT INTO league_rollout DEFAULT VALUES;

CREATE TABLE seat_allocation (
    season integer NOT NULL CHECK(season BETWEEN 2000 AND 2200),
    half smallint NOT NULL CHECK(half IN (1,2)), starts_at timestamptz NOT NULL,
    rules_version bigint NOT NULL REFERENCES rules,
    status text NOT NULL CHECK(status IN ('manual_required','awaiting_rules','awaiting_builds',
                                         'playing','complete','review','reverted')),
    snapshot jsonb NOT NULL,
    event_id text UNIQUE REFERENCES event,
    PRIMARY KEY(season,half)
);
CREATE INDEX seat_allocation_pending ON seat_allocation(starts_at) WHERE status IN ('awaiting_rules','awaiting_builds');

-- 生效规则另存修订；原有前 15 项、积分账本和冻结规则保留。
WITH previous AS (
    SELECT r.version,r.config FROM active_rules a JOIN rules r USING(version)
), replacement AS (
    INSERT INTO rules(config,actor)
    SELECT config || jsonb_build_object(
        'league', '{"seats":24,"direct":18,"play_in":6,"dates":["01-01","07-01"],"play_in_format":null}'::jsonb,
        'major_entrants',24,'major_direct',10,'major_qualifying',6,
        'rank_points',(config->'rank_points') || '[null,null,null,null,null,null,null,null,null]'::jsonb,
        'quarter_multipliers',(config->'quarter_multipliers') || '[null,null,null,null,null,null,null,null,null]'::jsonb
    ),'migration:006' FROM previous RETURNING version,config
), activated AS (
    UPDATE active_rules SET version=replacement.version FROM replacement WHERE singleton RETURNING active_rules.version
)
INSERT INTO audit(actor,operation,reason,before,after)
    SELECT 'migration:006','rules.migrate','启用 24 席规则并预留待确认分值',
        jsonb_build_object('version',previous.version,'config',previous.config),
        jsonb_build_object('version',replacement.version,'config',replacement.config)
    FROM previous CROSS JOIN replacement JOIN activated ON activated.version=replacement.version;
UPDATE revision_clock SET value=value+1 WHERE singleton;
