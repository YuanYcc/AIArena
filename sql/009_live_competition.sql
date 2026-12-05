-- 普通历史编程任务在升级后仅供查询，须由主办方审核后另行安排。
ALTER TABLE generation_batch ADD COLUMN queue_enabled boolean NOT NULL DEFAULT false;

CREATE TABLE live_control (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    stopped boolean NOT NULL DEFAULT false,
    global_dollars numeric(18,6) CHECK(global_dollars>0),
    parallel smallint NOT NULL DEFAULT 24 CHECK(parallel BETWEEN 1 AND 24)
);
INSERT INTO live_control DEFAULT VALUES;

CREATE TABLE live_session (
    id text PRIMARY KEY,
    event_id text NOT NULL UNIQUE REFERENCES event(id),
    name text NOT NULL,
    status text NOT NULL DEFAULT 'WAITING' CHECK(status IN
        ('WAITING','DEVELOPING','PAUSED','FREEZING','BUILDING','READY','RUNNING','FINISHED','FAILED','CANCELLED')),
    opens_at timestamptz NOT NULL,
    deadline timestamptz NOT NULL CHECK(deadline>opens_at),
    frozen_at timestamptz,
    prepare_until timestamptz,
    armed boolean NOT NULL DEFAULT false,
    policy jsonb NOT NULL,
    kit_hash text NOT NULL REFERENCES blob(hash),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    error text
);

CREATE TABLE live_entry (
    session_id text NOT NULL REFERENCES live_session(id),
    model_id text NOT NULL,
    version_id text NOT NULL,
    service text NOT NULL,
    provider_model text NOT NULL,
    provider_effort text,
    state text NOT NULL DEFAULT 'queued' CHECK(state IN
        ('queued','running','checking','exhausted','frozen','ready','failed')),
    head text NOT NULL REFERENCES blob(hash),
    candidate_build text REFERENCES bot_build(id),
    retry_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    attempts integer NOT NULL DEFAULT 0,
    error text,
    PRIMARY KEY(session_id,model_id),
    FOREIGN KEY(model_id,version_id) REFERENCES model_version(model_id,id)
);
CREATE INDEX live_entry_queue ON live_entry(state,retry_at);

-- 每一份被接纳的文件快照是追加记录，工作节点只获得本次任务的摘要。
CREATE TABLE live_revision (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id text NOT NULL,
    model_id text NOT NULL,
    source_hash text NOT NULL REFERENCES blob(hash),
    build_id text NOT NULL UNIQUE REFERENCES bot_build(id),
    accepted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(session_id,model_id) REFERENCES live_entry(session_id,model_id)
);
CREATE INDEX live_revision_entry ON live_revision(session_id,model_id,id DESC);
CREATE TRIGGER keep_live_revision BEFORE UPDATE OR DELETE ON live_revision FOR EACH ROW EXECUTE FUNCTION prevent_rewrite();

CREATE TABLE live_frozen (
    session_id text NOT NULL,
    model_id text NOT NULL,
    cutoff_hash text NOT NULL REFERENCES blob(hash),
    final_build text NOT NULL UNIQUE REFERENCES bot_build(id),
    fallback_build text REFERENCES bot_build(id),
    PRIMARY KEY(session_id,model_id),
    FOREIGN KEY(session_id,model_id) REFERENCES live_entry(session_id,model_id)
);
CREATE TRIGGER keep_live_frozen BEFORE UPDATE OR DELETE ON live_frozen FOR EACH ROW EXECUTE FUNCTION prevent_rewrite();
CREATE TABLE live_artifact (
    session_id text NOT NULL,
    model_id text NOT NULL,
    build_id text NOT NULL REFERENCES bot_build(id),
    source_hash text NOT NULL REFERENCES blob(hash),
    binary_hash text NOT NULL REFERENCES blob(hash),
    sandbox_image text NOT NULL,
    PRIMARY KEY(session_id,model_id),
    FOREIGN KEY(session_id,model_id) REFERENCES live_frozen(session_id,model_id)
);
CREATE TRIGGER keep_live_artifact BEFORE UPDATE OR DELETE ON live_artifact FOR EACH ROW EXECUTE FUNCTION prevent_rewrite();

CREATE TABLE live_call (
    id text PRIMARY KEY,
    session_id text NOT NULL,
    model_id text NOT NULL,
    number integer NOT NULL,
    status text NOT NULL DEFAULT 'reserved' CHECK(status IN
        ('reserved','completed','failed','local_cancelled','provider_cancelled','unknown')),
    reserved_tokens integer NOT NULL,
    reserved_dollars numeric(18,6),
    input_tokens integer,
    output_tokens integer,
    dollars numeric(18,6),
    provider_confirmed boolean NOT NULL DEFAULT false,
    deadline timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    error text,
    FOREIGN KEY(session_id,model_id) REFERENCES live_entry(session_id,model_id),
    UNIQUE(session_id,model_id,number)
);
CREATE INDEX live_call_session ON live_call(session_id,status);

CREATE TABLE live_signal (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scope text NOT NULL,
    subject text NOT NULL,
    kind text NOT NULL,
    private boolean NOT NULL DEFAULT false,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX live_signal_tail ON live_signal(scope,subject,id);
