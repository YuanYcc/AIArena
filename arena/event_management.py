"""赛事删除、归档及分页。所有写入沿用管理员预览和审计事务。"""
from . import admin, db
from .errors import require

DELETABLE=("draft","cancelled","terminated")
TERMINAL=("complete","cancelled","terminated")
ACTIVE_LIVE=("WAITING","DEVELOPING","PAUSED","FREEZING","BUILDING","READY","RUNNING")
HISTORY_LIVE=("FINISHED","FAILED","CANCELLED","TERMINATED")
PAGE=12


def build_ids(conn,session_id):
    return [row["id"] for row in conn.execute("""SELECT build_id AS id FROM live_revision WHERE session_id=%s
        UNION SELECT final_build FROM live_frozen WHERE session_id=%s
        UNION SELECT candidate_build FROM live_entry WHERE session_id=%s""",(session_id,)*3) if row["id"]]


def stop_tasks(conn,event_id):
    """持有调度控制锁，撤销关联工作节点租约和未发出的请求。"""
    from . import live
    conn.execute("SELECT * FROM live_control FOR UPDATE")
    session=conn.execute("SELECT * FROM live_session WHERE event_id=%s FOR UPDATE",(event_id,)).fetchone()
    ids=build_ids(conn,session["id"]) if session else []
    if session and session["status"] in ACTIVE_LIVE:
        owner=conn.execute("SELECT status FROM event WHERE id=%s",(event_id,)).fetchone()["status"]
        if owner=="complete":
            live.transition(conn,session,"FINISHED")
        else:
            live.transition(conn,session,"CANCELLED","关联赛事已取消、终止或移除")
        conn.execute("UPDATE live_session SET armed=false WHERE id=%s",(session["id"],))
    conn.execute("""UPDATE job SET state='cancelled',lease_until=NULL,progress=NULL,error='关联赛事已结束'
        WHERE state IN ('queued','leased','failed') AND (
            (kind='match' AND target IN (SELECT id FROM fixture WHERE event_id=%s)) OR
            (kind='build' AND (target=ANY(%s) OR payload->>'d1_scope'=%s)))""",(event_id,ids,event_id))
    conn.execute("""UPDATE bot_build SET status='failed',finished_at=clock_timestamp(),diagnostic='关联赛事已结束'
        WHERE id=ANY(%s) AND status='queued' AND EXISTS(
            SELECT 1 FROM job WHERE kind='build' AND target=bot_build.id AND state='cancelled')""",(ids,))
    conn.execute("UPDATE fixture SET status='cancelled' WHERE event_id=%s AND status='queued'",(event_id,))
    return session,ids


def protection(conn,event):
    event_id=event["id"]
    row=conn.execute("""SELECT
        EXISTS(SELECT 1 FROM score WHERE event_id=%s) AS scores,
        EXISTS(SELECT 1 FROM result r JOIN fixture f ON f.id=r.fixture_id WHERE f.event_id=%s) AS results,
        EXISTS(SELECT 1 FROM seat_allocation WHERE event_id=%s) AS seats,
        EXISTS(SELECT 1 FROM event WHERE parent_id=%s) AS lineage""",(event_id,)*4).fetchone()
    if row["scores"]:
        return "已有积分流水"
    if row["results"] and not event["options"].get("d1_test"):
        return "已有正式赛果"
    if row["seats"]:
        return "关联席位分配"
    if row["lineage"]:
        return "关联重办赛事"
    return None


def purge(conn,event,session,owned):
    event_id=event["id"]
    conn.execute("INSERT INTO event_deletion(event_id,natural_key) VALUES (%s,%s)",(event_id,event["natural_key"]))
    match_ids=[r["id"] for r in conn.execute("SELECT id FROM fixture WHERE event_id=%s",(event_id,))]
    session_id=session["id"] if session else None
    if session_id:
        conn.execute("""UPDATE live_call c SET deleted_event_id=%s,deleted_service=e.service,session_id=NULL,prompt_hash=NULL,
             status=CASE WHEN c.status='reserved' THEN 'unknown' ELSE c.status END,
             error=CASE WHEN c.status='reserved' THEN '赛事已删除，费用待核对' ELSE c.error END,
             finished_at=coalesce(c.finished_at,clock_timestamp())
             FROM live_entry e WHERE c.session_id=e.session_id AND c.model_id=e.model_id AND e.session_id=%s""",
             (event_id,session_id))
        conn.execute("DELETE FROM live_artifact WHERE session_id=%s",(session_id,))
        conn.execute("DELETE FROM live_frozen WHERE session_id=%s",(session_id,))
        conn.execute("DELETE FROM live_revision WHERE session_id=%s",(session_id,))
        conn.execute("DELETE FROM live_entry WHERE session_id=%s",(session_id,))
        conn.execute("DELETE FROM live_session WHERE id=%s",(session_id,))
    if event["options"].get("d1_test"):
        conn.execute("DELETE FROM result_revision WHERE fixture_id=ANY(%s)",(match_ids,))
        conn.execute("DELETE FROM result WHERE fixture_id=ANY(%s)",(match_ids,))
    conn.execute("DELETE FROM fixture WHERE event_id=%s",(event_id,))
    conn.execute("DELETE FROM stage WHERE event_id=%s",(event_id,))
    conn.execute("DELETE FROM qualification_override WHERE event_id=%s",(event_id,))
    conn.execute("""DELETE FROM live_signal WHERE (scope='development' AND subject=%s)
        OR (scope='match' AND subject=ANY(%s))""",(session_id,match_ids))
    conn.execute("DELETE FROM event WHERE id=%s",(event_id,))
    # 同一制品可能已经被其他正式赛事引用。清理仅归属本场的任务及制品。
    removable=[row["id"] for row in conn.execute("""SELECT b.id FROM bot_build b WHERE b.id=ANY(%s)
        AND NOT EXISTS(SELECT 1 FROM generation_run g WHERE g.build_id=b.id)
        AND NOT EXISTS(SELECT 1 FROM live_entry x WHERE x.candidate_build=b.id)
        AND NOT EXISTS(SELECT 1 FROM live_revision x WHERE x.build_id=b.id)
        AND NOT EXISTS(SELECT 1 FROM live_frozen x WHERE x.final_build=b.id OR x.fallback_build=b.id)
        AND NOT EXISTS(SELECT 1 FROM live_artifact x WHERE x.build_id=b.id)
        AND NOT EXISTS(SELECT 1 FROM fixture f CROSS JOIN LATERAL jsonb_array_elements(f.manifest->'bots') bots
                       WHERE bots->>'build'=b.id)
        AND NOT EXISTS(SELECT 1 FROM event e CROSS JOIN LATERAL jsonb_each(
                       CASE WHEN jsonb_typeof(e.snapshot->'builds')='object' THEN e.snapshot->'builds' ELSE '{}'::jsonb END) builds
                       WHERE builds.value->>'build'=b.id)""",(owned,))]
    targets=list(conn.execute("""SELECT id FROM job WHERE (kind='match' AND target=ANY(%s)) OR
        (kind='build' AND (target=ANY(%s) OR (payload->>'d1_scope'=%s AND NOT EXISTS (
            SELECT 1 FROM bot_build WHERE id=job.target))))""",(match_ids,removable,event_id)))
    jobs=[r["id"] for r in targets]
    conn.execute("DELETE FROM attempt_log WHERE job_id=ANY(%s)",(jobs,))
    conn.execute("DELETE FROM job WHERE id=ANY(%s)",(jobs,))
    conn.execute("DELETE FROM bot_build WHERE id=ANY(%s)",(removable,))


def selected(data):
    items=data.get("ids",[data.get("id")])
    require(isinstance(items,list) and 1<=len(items)<=50,"请选择 1 至 50 项")
    ids=[admin.identifier(ident) for ident in items]
    require(len(ids)==len(set(ids)),"所选项目重复")
    return sorted(ids)


def operate(conn,action,data,actor):
    ids=selected(data)
    conn.execute("SELECT * FROM live_control FOR UPDATE")
    if action=="live.archive":
        records=list(conn.execute("""SELECT s.id,s.name,s.status,s.archived_at,e.id AS event_id,e.status AS event_status
            FROM live_session s JOIN event e ON e.id=s.event_id WHERE s.id=ANY(%s) ORDER BY s.id FOR UPDATE OF s""",(ids,)))
        require(len(records)==len(ids),"开发场次不存在",404)
        for r in records:
            require(r["status"] in HISTORY_LIVE or r["event_status"] in TERMINAL,"只能归档已结束的开发场次",409)
        # 修复旧版取消后遗留的调度状态。
        for r in records:
            if r["event_status"] in ("cancelled","terminated"):
                stop_tasks(conn,r["event_id"])
        conn.execute("UPDATE live_session SET archived_at=coalesce(archived_at,clock_timestamp()) WHERE id=ANY(%s)",(ids,))
        return records,{"items":[{"id":r["id"],"name":r["name"],"outcome":"archived"} for r in records]}
    from . import competition
    records=[competition.find_event(conn,ident) for ident in ids]
    outcomes=[]
    for event in records:
        deleting=action=="event.delete"
        allowed=(*DELETABLE,"complete")
        require(event["status"] in allowed,f"{event['name']}：请先结束或取消赛事",409)
        reason=protection(conn,event) if deleting else None
        session,owned=stop_tasks(conn,event["id"])
        if deleting and not reason:
            purge(conn,event,session,owned)
            result="deleted"
        else:
            # 归档草稿时结束其开发和赛历定时任务。
            row=conn.execute("""UPDATE event SET archived_at=coalesce(archived_at,clock_timestamp()),
              status=CASE WHEN status='draft' THEN 'cancelled' ELSE status END WHERE id=%s RETURNING *""",
              (event["id"],)).fetchone()
            admin.actor_event(conn,row,actor)
            result="archived"
        outcomes.append({"id":event["id"],"name":event["name"],"outcome":result,"reason":reason})
    return records,{"items":outcomes}


def list_events(conn,season,status,search,page):
    pattern=search_pattern(search)
    where="""e.season=%s AND (%s::text='all' OR
        CASE WHEN %s='archived' THEN e.archived_at IS NOT NULL ELSE e.status=%s END)
        AND (%s='archived' OR e.archived_at IS NULL) AND e.name ILIKE %s"""
    args=(season,status,status,status,status,pattern)
    n=conn.execute("SELECT count(*) AS n FROM event e WHERE "+where,args).fetchone()["n"]
    rows=list(conn.execute("""SELECT e.*,s.status AS development_status,s.id AS development_id
        FROM event e LEFT JOIN live_session s ON s.event_id=e.id WHERE """+where+
        " ORDER BY e.starts_at DESC,e.id DESC LIMIT %s OFFSET %s",(*args,PAGE,(page-1)*PAGE)))
    return {"items":rows,"total":n,"page":page,"page_size":PAGE}


LIVE_STATUS="""CASE WHEN e.status='terminated' THEN 'TERMINATED'
    WHEN e.status='cancelled' THEN 'CANCELLED' WHEN e.status='complete' THEN 'FINISHED'
    WHEN e.status='paused' AND s.status='RUNNING' THEN 'PAUSED' ELSE s.status END"""


def list_development(conn,group,status,search,page):
    where=f"""SELECT s.id,s.event_id,e.name,{LIVE_STATUS} AS status,s.deadline,s.created_at,
             coalesce(s.archived_at,e.archived_at) AS archived_at,s.policy->>'event_dollars' AS budget,
             e.options ? 'd12' AS multi,
             s.policy->>'event_tokens' AS token_budget
         FROM live_session s JOIN event e ON e.id=s.event_id WHERE NOT e.options ? 'deleted'"""
    pattern=search_pattern(search)
    filtered=f""" FROM ({where}) scenes WHERE
         (CASE WHEN %s='active' THEN NOT(status=ANY(%s)) AND archived_at IS NULL
               WHEN %s='archived' THEN archived_at IS NOT NULL ELSE status=ANY(%s) AND archived_at IS NULL END)
         AND (%s='all' OR status=%s) AND name ILIKE %s"""
    args=(group,list(HISTORY_LIVE),group,list(HISTORY_LIVE),status,status,pattern)
    total=conn.execute("SELECT count(*) AS n"+filtered,args).fetchone()["n"]
    rows=list(conn.execute("""WITH selected AS (SELECT * """+filtered+"""
         ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s)
       SELECT s.*,counts.*,fees.* FROM selected s
       CROSS JOIN LATERAL (
         SELECT count(*) AS total,
                count(*) FILTER (WHERE e.state='queued' AND s.status NOT IN ('CANCELLED','TERMINATED','FAILED')) AS queued,
                count(*) FILTER (WHERE e.state='running' AND s.status NOT IN ('CANCELLED','TERMINATED','FAILED')) AS developing,
                count(*) FILTER (WHERE e.state IN ('checking','frozen') AND s.status NOT IN ('CANCELLED','TERMINATED','FAILED')) AS building,
                count(*) FILTER (WHERE e.state='ready' AND s.status NOT IN ('CANCELLED','TERMINATED')) AS ready,
                count(*) FILTER (WHERE (e.state IN ('failed','exhausted') AND e.error IS DISTINCT FROM '模型已提前提交终稿')
                       OR s.status IN ('CANCELLED','TERMINATED') OR (s.status='FAILED' AND e.state<>'ready')) AS failed,
                count(*) FILTER (WHERE e.state='exhausted' AND e.error='模型已提前提交终稿'
                       AND s.status NOT IN ('CANCELLED','TERMINATED','FAILED')) AS submitted
         FROM live_entry e WHERE e.session_id=s.id
       ) counts
       CROSS JOIN LATERAL (
         SELECT coalesce(sum(dollars) FILTER(WHERE billing_type='api'),0) AS spent,
                coalesce(sum(reserved_dollars) FILTER(WHERE billing_type='api' AND dollars IS NULL AND status IN ('reserved','unknown','local_cancelled')),0) AS held,
                count(*) FILTER(WHERE billing_type='api' AND dollars IS NULL AND (status<>'reserved' OR reserved_dollars IS NULL)) AS unpriced,
                count(*) FILTER(WHERE billing_type='subscription') AS subscription_calls,
                coalesce(sum(input_tokens),0)+coalesce(sum(output_tokens),0) AS used_tokens
         FROM live_call WHERE session_id=s.id
       ) fees
       ORDER BY s.created_at DESC,s.id DESC""",(*args,PAGE,(page-1)*PAGE)))
    from . import d12
    for row in rows:
        if row.pop("multi") and row["status"] in ("RUNNING","PAUSED","FINISHED","TERMINATED","CANCELLED"):
            row["competition"]=d12.summary(conn,row["event_id"])
    return {"sessions":rows,"total":total,"page":page,"page_size":PAGE}


def search_pattern(value):
    return "%"+value.replace("\\","\\\\").replace("%","\\%").replace("_","\\_")+"%"
