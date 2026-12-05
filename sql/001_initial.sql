CREATE TABLE revision_clock (singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), value bigint NOT NULL DEFAULT 0);
INSERT INTO revision_clock VALUES (true,0);

CREATE TABLE admin_user (
    id text PRIMARY KEY, key_hash text NOT NULL, totp_secret text NOT NULL, enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE admin_session (
    token_hash text PRIMARY KEY, actor text NOT NULL REFERENCES admin_user, expires_at timestamptz NOT NULL
);
CREATE TABLE admin_preview (
    id text PRIMARY KEY, actor text NOT NULL REFERENCES admin_user, revision bigint NOT NULL,
    payload jsonb NOT NULL, expires_at timestamptz NOT NULL, committed jsonb
);
CREATE TABLE audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, actor text NOT NULL, operation text NOT NULL,
    reason text NOT NULL, before jsonb, after jsonb, created_at timestamptz DEFAULT clock_timestamp()
);

CREATE TABLE rules (
    version bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, config jsonb NOT NULL,
    actor text NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE active_rules (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), version bigint NOT NULL REFERENCES rules
);

CREATE TABLE model (
    id text PRIMARY KEY, name text NOT NULL, vendor text NOT NULL, family text NOT NULL,
    tier text NOT NULL, service text, provider_model text, status text NOT NULL DEFAULT 'active'
        CHECK (status IN ('active','banned','retired')),
    current_version text NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE model_version (
    id text PRIMARY KEY, model_id text NOT NULL REFERENCES model, label text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(model_id,id), UNIQUE(model_id,label)
);
ALTER TABLE model ADD CONSTRAINT current_model_version_fk
    FOREIGN KEY (id,current_version) REFERENCES model_version(model_id,id) DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE seat (
    season integer NOT NULL, position smallint NOT NULL CHECK(position BETWEEN 1 AND 15),
    model_id text NOT NULL REFERENCES model, PRIMARY KEY(season,position), UNIQUE(season,model_id)
);
CREATE TABLE blob (
    hash text PRIMARY KEY CHECK(length(hash)=64), body bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE bot_build (
    id text PRIMARY KEY, model_id text NOT NULL REFERENCES model, version_id text NOT NULL,
    source_hash text NOT NULL REFERENCES blob, binary_hash text REFERENCES blob,
    sandbox_image text, status text NOT NULL DEFAULT 'queued'
        CHECK(status IN ('queued','ready','rejected','failed')),
    prompt_hash text REFERENCES blob, started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz, diagnostic text, FOREIGN KEY(model_id,version_id) REFERENCES model_version(model_id,id)
);
CREATE INDEX builds_current ON bot_build(model_id,version_id,finished_at DESC) WHERE status='ready';

CREATE TABLE event (
    id text PRIMARY KEY, natural_key text UNIQUE, parent_id text REFERENCES event,
    season integer NOT NULL CHECK(season BETWEEN 2000 AND 2200), name text NOT NULL,
    kind text NOT NULL CHECK(kind IN ('monthly','quarterly','major','challenge','special','invitational')),
    starts_at timestamptz NOT NULL, status text NOT NULL DEFAULT 'draft'
        CHECK(status IN ('draft','locked','running','paused','complete','cancelled','terminated')),
    rules_version bigint REFERENCES rules, options jsonb NOT NULL DEFAULT '{}',
    snapshot jsonb, sealed boolean NOT NULL DEFAULT false, execution bigint NOT NULL DEFAULT 0, automatically_start boolean NOT NULL DEFAULT false
);
CREATE INDEX event_schedule ON event(starts_at,status);
CREATE TABLE event_history (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, event_id text NOT NULL REFERENCES event,
    document jsonb NOT NULL, actor text NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE stage (
    event_id text NOT NULL REFERENCES event, name text NOT NULL, config jsonb NOT NULL,
    state jsonb NOT NULL, complete boolean NOT NULL DEFAULT false, PRIMARY KEY(event_id,name)
);
CREATE TABLE fixture (
    id text PRIMARY KEY, event_id text NOT NULL, stage_name text NOT NULL, execution bigint NOT NULL,
    grouping text NOT NULL, leg integer NOT NULL, manifest jsonb NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','completed','cancelled')),
    FOREIGN KEY(event_id,stage_name) REFERENCES stage(event_id,name),
    UNIQUE(event_id,stage_name,execution,grouping,leg)
);

CREATE TABLE worker (
    id text PRIMARY KEY, token_hash text NOT NULL, enabled boolean NOT NULL DEFAULT true,
    last_seen timestamptz, environment jsonb
);
CREATE TABLE job (
    id text PRIMARY KEY, kind text NOT NULL CHECK(kind IN ('build','match')), target text NOT NULL,
    state text NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','leased','done','failed','cancelled')),
    payload jsonb NOT NULL, owner text REFERENCES worker, attempt integer NOT NULL DEFAULT 0,
    lease_until timestamptz, not_before timestamptz NOT NULL DEFAULT clock_timestamp(),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(), result_hash text, receipt jsonb, error text, progress jsonb,
    UNIQUE(kind,target)
);
CREATE INDEX job_claim ON job(kind,not_before,created_at) WHERE state IN ('queued','leased');
CREATE TABLE attempt_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, job_id text NOT NULL REFERENCES job,
    attempt integer NOT NULL, worker_id text NOT NULL REFERENCES worker, state text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE result (
    fixture_id text PRIMARY KEY REFERENCES fixture, winner integer CHECK(winner IN (0,1)),
    replay_hash text NOT NULL REFERENCES blob, reason text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE result_revision (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, fixture_id text NOT NULL REFERENCES result,
    winner integer CHECK(winner IN (0,1)), reason text NOT NULL, actor text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE score (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, model_id text NOT NULL REFERENCES model,
    season integer NOT NULL, half smallint NOT NULL CHECK(half IN (1,2)),
    scope text NOT NULL CHECK(scope IN ('event','half','year','season')),
    event_id text REFERENCES event, delta numeric(14,3) NOT NULL,
    origin text UNIQUE, reverses bigint UNIQUE REFERENCES score, actor text NOT NULL, reason text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((scope = 'event' AND event_id IS NOT NULL) OR (scope <> 'event' AND event_id IS NULL))
);
CREATE INDEX score_rank ON score(season,half,model_id);
CREATE TABLE qualification_override (
    event_id text PRIMARY KEY REFERENCES event, direct jsonb NOT NULL, qualifying jsonb NOT NULL,
    actor text NOT NULL, updated_at timestamptz DEFAULT clock_timestamp()
);
CREATE TABLE generation_batch (
    id text PRIMARY KEY, name text NOT NULL, instructions text NOT NULL,
    opens_at timestamptz NOT NULL, deadline timestamptz NOT NULL,
    max_calls smallint NOT NULL CHECK(max_calls BETWEEN 1 AND 30),
    max_tokens integer NOT NULL CHECK(max_tokens BETWEEN 128 AND 30000),
    CHECK(deadline > opens_at)
);
CREATE TABLE generation_run (
    id text PRIMARY KEY, batch_id text NOT NULL REFERENCES generation_batch,
    model_id text NOT NULL REFERENCES model, version_id text NOT NULL,
    service text NOT NULL, provider_model text NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','complete','failed')),
    lease_until timestamptz, claim_key text, started_at timestamptz, finished_at timestamptz, error text,
    calls integer NOT NULL DEFAULT 0, input_tokens bigint NOT NULL DEFAULT 0, output_tokens bigint NOT NULL DEFAULT 0,
    build_id text REFERENCES bot_build, UNIQUE(batch_id,model_id),
    FOREIGN KEY(model_id,version_id) REFERENCES model_version(model_id,id)
);
CREATE TABLE generation_call (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, run_id text NOT NULL REFERENCES generation_run,
    number integer NOT NULL, prompt_hash text NOT NULL REFERENCES blob, started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz, input_tokens integer, output_tokens integer, error text, UNIQUE(run_id,number)
);

CREATE FUNCTION prevent_rewrite() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'immutable record';
END
$$;
CREATE TRIGGER keep_raw_result BEFORE UPDATE OR DELETE ON result FOR EACH ROW EXECUTE FUNCTION prevent_rewrite();
CREATE TRIGGER keep_score_ledger BEFORE UPDATE OR DELETE ON score FOR EACH ROW EXECUTE FUNCTION prevent_rewrite();
CREATE TRIGGER keep_audit BEFORE UPDATE OR DELETE ON audit FOR EACH ROW EXECUTE FUNCTION prevent_rewrite();
CREATE TRIGGER keep_rules BEFORE UPDATE OR DELETE ON rules FOR EACH ROW EXECUTE FUNCTION prevent_rewrite();
CREATE TRIGGER keep_result_revisions BEFORE UPDATE OR DELETE ON result_revision FOR EACH ROW EXECUTE FUNCTION prevent_rewrite();
CREATE TRIGGER keep_event_history BEFORE UPDATE OR DELETE ON event_history FOR EACH ROW EXECUTE FUNCTION prevent_rewrite();
