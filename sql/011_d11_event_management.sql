-- 归档独立于赛果状态。继续保留历届排行榜、赛果与回放。
ALTER TABLE event ADD COLUMN archived_at timestamptz;
ALTER TABLE live_session ADD COLUMN archived_at timestamptz;
UPDATE event SET archived_at=clock_timestamp() WHERE options->>'deleted'='true';

CREATE TABLE event_deletion (
    event_id text PRIMARY KEY,
    natural_key text UNIQUE,
    deleted_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER keep_event_deletion BEFORE UPDATE OR DELETE ON event_deletion
    FOR EACH ROW EXECUTE FUNCTION prevent_rewrite();

-- 审计记录在赛事删除后依旧可按原 ID 阅读。
ALTER TABLE event_history DROP CONSTRAINT event_history_event_id_fkey;

-- 删除赛事时，仅拆开费用账目与开发场次的关联。预算和对账仍使用原调用账。
ALTER TABLE live_call ALTER COLUMN session_id DROP NOT NULL,
    ADD COLUMN deleted_event_id text REFERENCES event_deletion(event_id),
    ADD COLUMN deleted_service text,
    ADD CONSTRAINT live_call_retained_owner CHECK (
      (session_id IS NOT NULL AND deleted_event_id IS NULL AND deleted_service IS NULL) OR
      (session_id IS NULL AND deleted_event_id IS NOT NULL AND deleted_service IS NOT NULL AND status<>'reserved')
    );
CREATE INDEX event_management_list ON event(season, starts_at DESC, id DESC);
CREATE INDEX live_history_list ON live_session(created_at DESC,id DESC);
CREATE INDEX live_call_event_retention ON live_call(deleted_event_id) WHERE deleted_event_id IS NOT NULL;

-- 保留原正式赛保护。只有经整场删除确认、已登记删除记录的赛事可以清理开发快照。
CREATE FUNCTION guard_event_cleanup() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    owner_event text;
BEGIN
    IF TG_OP='DELETE' THEN
        IF TG_TABLE_NAME IN ('result','result_revision') THEN
            SELECT e.id INTO owner_event FROM fixture f JOIN event e ON e.id=f.event_id
            WHERE f.id=OLD.fixture_id AND e.options->>'d1_test'='true'
              AND NOT EXISTS (SELECT 1 FROM score s WHERE s.event_id=e.id);
        ELSE
            SELECT e.id INTO owner_event FROM live_session s JOIN event e ON e.id=s.event_id
            WHERE s.id=OLD.session_id;
        END IF;
        IF EXISTS (SELECT 1 FROM event_deletion WHERE event_id=owner_event) THEN
            RETURN OLD;
        END IF;
    END IF;
    RAISE EXCEPTION 'immutable record';
END
$$;

DROP TRIGGER keep_live_revision ON live_revision;
DROP TRIGGER keep_live_frozen ON live_frozen;
DROP TRIGGER keep_live_artifact ON live_artifact;
DROP TRIGGER keep_raw_result ON result;
DROP TRIGGER keep_result_revisions ON result_revision;

CREATE TRIGGER keep_live_revision BEFORE UPDATE OR DELETE ON live_revision FOR EACH ROW EXECUTE FUNCTION guard_event_cleanup();
CREATE TRIGGER keep_live_frozen BEFORE UPDATE OR DELETE ON live_frozen FOR EACH ROW EXECUTE FUNCTION guard_event_cleanup();
CREATE TRIGGER keep_live_artifact BEFORE UPDATE OR DELETE ON live_artifact FOR EACH ROW EXECUTE FUNCTION guard_event_cleanup();
CREATE TRIGGER keep_raw_result BEFORE UPDATE OR DELETE ON result FOR EACH ROW EXECUTE FUNCTION guard_event_cleanup();
CREATE TRIGGER keep_result_revisions BEFORE UPDATE OR DELETE ON result_revision FOR EACH ROW EXECUTE FUNCTION guard_event_cleanup();

-- 修复旧版已取消赛事可能遗留的开发和构建任务。
UPDATE live_session s SET status='CANCELLED',armed=false,error='关联赛事已结束'
FROM event e WHERE e.id=s.event_id AND e.status IN ('cancelled','terminated')
    AND s.status NOT IN ('FINISHED','FAILED','CANCELLED');

WITH ended AS (
    SELECT id FROM event WHERE status IN ('cancelled','terminated')
), scenes AS (
    SELECT id FROM live_session WHERE event_id IN (SELECT id FROM ended) OR status='CANCELLED'
), builds AS (
    SELECT build_id AS id FROM live_revision WHERE session_id IN (SELECT id FROM scenes)
    UNION SELECT final_build FROM live_frozen WHERE session_id IN (SELECT id FROM scenes)
    UNION SELECT candidate_build FROM live_entry WHERE session_id IN (SELECT id FROM scenes)
)
UPDATE job SET state='cancelled',lease_until=NULL,progress=NULL,error='关联赛事已结束'
WHERE state IN ('queued','leased','failed') AND (
    (kind='build' AND (target IN (SELECT id FROM builds) OR payload->>'d1_scope' IN (SELECT id FROM ended))) OR
    (kind='match' AND target IN (SELECT f.id FROM fixture f JOIN ended ON ended.id=f.event_id))
);
UPDATE fixture SET status='cancelled' WHERE status='queued' AND EXISTS (
    SELECT 1 FROM event e WHERE e.id=fixture.event_id AND e.status IN ('cancelled','terminated'));
UPDATE bot_build SET status='failed',finished_at=clock_timestamp(),diagnostic='关联赛事已结束'
WHERE status='queued' AND EXISTS(SELECT 1 FROM job j WHERE j.kind='build' AND j.target=bot_build.id
    AND j.state='cancelled' AND j.error='关联赛事已结束');
