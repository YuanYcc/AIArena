"""公开、管理和节点接口。公开接口只返回经筛选的数据。"""
import asyncio
import json
import logging
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import psycopg
from fastapi import Cookie, FastAPI, Header, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from . import admin, allocation, codex_link, competition as league, cost as accounting, db, jobs, live, profiles, rules
from .errors import ArenaError, require

LOG=logging.getLogger("arena.api")
COOKIE="arena_session"


@asynccontextmanager
async def lifespan(_app):
    db.open_pool()
    try:
        with db.connect() as conn:
            db.migrate(conn)
            if not rules.active(conn):
                admin.save_rules(conn,rules.DEFAULT,"bootstrap")
        yield
    finally:
        db.pool.close()


app=FastAPI(title="AI Arena",lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)


@app.exception_handler(ArenaError)
def app_error(_request,exc):
    return JSONResponse({"detail":exc.args[0]},status_code=exc.status)


@app.exception_handler(psycopg.IntegrityError)
def db_error(_request,exc):
    LOG.warning("业务约束拒绝操作 %s",exc.diag.constraint_name)
    return JSONResponse({"detail":"操作与当前业务约束冲突，请刷新检查"},status_code=409)


def origin(request):
    require(request.headers.get("origin")==os.environ["ARENA_ADMIN_ORIGIN"],"管理请求来源无效",403)


def authenticate(conn,token):
    require(isinstance(token,str) and len(token)==43,"需要超级管理员登录",401)
    row=conn.execute("""SELECT s.actor FROM admin_session s JOIN admin_user a ON a.id=s.actor
                        WHERE s.token_hash=%s AND s.expires_at>clock_timestamp() AND a.enabled""",
                    (admin.key(token),)).fetchone()
    require(row,"管理会话失效",401)
    return row["actor"]


def node(conn,worker,authorization):
    require(worker and authorization and authorization.startswith("Bearer ") and len(authorization)==50,
            "需要节点凭据",401)
    jobs.credential(conn,admin.identifier(worker),authorization[7:])


@app.get("/healthz")
def health():
    with db.connect() as conn:
        conn.execute("SELECT 1")
    return {"status":"ok"}


@app.get("/api/overview")
def overview(season:int|None=None, period:int|None=None):
    require(period in (None,1,2),"积分周期无效")
    with db.connect() as conn:
        cfg=rules.active(conn)["config"]
        current=season or datetime.now(timezone.utc).year
        available=[r["season"] for r in conn.execute("SELECT season FROM event UNION SELECT season FROM seat UNION SELECT season FROM seat_allocation ORDER BY season DESC")]
        if season is None and current not in available and available:
            current=available[0]
        events=list(conn.execute("""SELECT id,name,kind,season,starts_at,status,sealed
          FROM event WHERE season=%s AND archived_at IS NULL AND NOT options ? 'deleted' ORDER BY starts_at,id""",(current,)))
        seat_half=period or league.default_seat_half(current,cfg)
        rank=league.ranking(conn,current,period,seat_half=seat_half)
        allocations=[allocation.public(allocation.get(conn,current,half)) for half in (1,2)]
        majors=conn.execute("""SELECT * FROM event WHERE season=%s AND kind='major' AND archived_at IS NULL
             AND status IN ('draft','locked','running','paused','complete')
             ORDER BY CASE WHEN status='complete' THEN 1 ELSE 0 END,starts_at,id""",(current,))
        major=next((event for event in majors if period is None or rules.season_seat_half(event["starts_at"],cfg)==seat_half),None)
        major_direct=(league.visible_qualification(conn,major) or {}).get("direct",[]) if major else []
    return {"season":current,"seasons":sorted(set(available+[current]),reverse=True),
            "events":events,"ranking":rank,"timezone":cfg["timezone"],"seat_limit":rules.league_size(cfg),
            "seat_half":seat_half,"allocations":[row for row in allocations if row],
            "seat_dates":cfg["league"]["dates"],
            "major": {"event_id":major["id"],"direct":major_direct,"sealed":major["sealed"]} if major else None}


@app.get("/api/models/{model_id}")
def model_profile(model_id:str,season:int|None=None,half:int|None=None):
    with db.connect() as conn:
        return profiles.public_profile(conn,admin.identifier(model_id),season,half)


@app.get("/api/events/{event_id}")
def public_event(event_id:str,offset:int=0,phase:str|None=None):
    from . import d12
    require(0<=offset<=2147483647 and (phase is None or len(phase)<=32),"页码或阶段无效")
    with db.connect() as conn:
        event=league.find_event(conn,event_id)
        require(not event["options"].get("deleted"),"赛事不存在",404)
        cfg=league.config_for(conn,event)
        qualifier=league.visible_qualification(conn,event) if event["kind"]=="major" else None
        stages=list(conn.execute("""SELECT name,complete,state->'ranking' AS ranking,
                                    state->'bracket' AS bracket,config->>'format' AS format,
                                    config->'entrants' AS entrants,state->'advanced' AS advanced,
                                    state->'knocked_out' AS knocked_out,state->>'mode' AS mode,config->>'title' AS title,
                                    coalesce((state->>'awaiting_selection')::boolean,false) AS awaiting_selection
                                    FROM stage WHERE event_id=%s ORDER BY CASE name WHEN 'qualifying' THEN 0 ELSE 1 END,name""",(event_id,)))
        matches=list(conn.execute("""SELECT f.id,f.stage_name,f.status,
          f.manifest->'bots'->0->>'model' AS left_model, f.manifest->'bots'->1->>'model' AS right_model,
          f.manifest->'sides' AS sides,f.manifest->>'game' AS game,r.standings,
          CASE WHEN rr.id IS NULL THEN r.winner ELSE rr.winner END AS winner,
          (j.state='leased' AND %s) AS live, (r.replay_hash IS NOT NULL AND %s) AS replay
          FROM fixture f JOIN job j ON j.target=f.id AND j.kind='match'
          LEFT JOIN result r ON r.fixture_id=f.id
          LEFT JOIN LATERAL (SELECT id,winner FROM result_revision z WHERE z.fixture_id=f.id ORDER BY id DESC LIMIT 1) rr ON true
          WHERE f.event_id=%s ORDER BY f.stage_name,split_part(f.grouping,':',1)::integer,split_part(f.grouping,':',2)::integer,f.leg LIMIT 50 OFFSET %s""",
                                  (cfg["publish_replay"],cfg["publish_replay"],event_id,offset)))
        total=conn.execute("SELECT count(*) AS n FROM fixture WHERE event_id=%s",(event_id,)).fetchone()["n"]
        public={k:event[k] for k in ("id","name","kind","season","starts_at","status","sealed")}
        if event["options"].get("d1_test"):
            public["test"]=True
        decision=conn.execute("SELECT * FROM seat_allocation WHERE event_id=%s",(event_id,)).fetchone() if event["kind"]=="play_in" else None
        stage_summary=d12.summary(conn,event_id,phase) if event["options"].get("d12") else None
        final_ranking=(event["snapshot"] or {}).get("d12_final")
    return {"event":public,"qualification":qualifier,"allocation":allocation.public(decision),
            "stages":stages,"matches":matches,"total":total,"phase":stage_summary,"final_ranking":final_ranking}


@app.get("/api/matches/{fixture_id}/view")
def public_match(fixture_id:str):
    from . import game_multi
    with db.connect() as conn:
        row=conn.execute("""SELECT f.manifest,j.progress,j.state,r.replay_hash,e.id AS event_id,e.status AS event_status,
                  r.recorded_at AS ended_at,(SELECT min(created_at) FROM attempt_log WHERE job_id=j.id
                    AND attempt=j.attempt AND state='leased') AS started_at,
                  CASE WHEN rr.id IS NULL THEN r.winner ELSE rr.winner END AS winner,rr.id AS result_revision
          FROM fixture f JOIN event e ON e.id=f.event_id JOIN job j ON j.target=f.id AND j.kind='match'
          LEFT JOIN result r ON r.fixture_id=f.id
          LEFT JOIN LATERAL (SELECT id,winner FROM result_revision z WHERE z.fixture_id=f.id ORDER BY id DESC LIMIT 1) rr ON true
          WHERE f.id=%s""",(fixture_id,)).fetchone()
        require(row,"比赛不存在",404)
        cfg=league.config_for(conn,league.find_event(conn,row["event_id"]))
        require(cfg["publish_replay"],"本赛事未公开观战数据",404)
        payload=None
        manifest=row["manifest"]
        if row["replay_hash"]:
            payload=json.loads(conn.execute("SELECT body FROM blob WHERE hash=%s",(row["replay_hash"],)).fetchone()["body"])
            if manifest.get("game")==game_multi.VERSION:
                payload=game_multi.replay(manifest,[frame["actions"] for frame in payload["rounds"]],payload["faults"],
                                          include_state=True)
        return {"players":[x["model"] for x in manifest["bots"]],"sides":manifest.get("sides"),
                "game":manifest.get("game","starfield-1"),"seed":manifest.get("seed"),
                "versions":[b.get("version_id") for b in manifest["bots"]],
                "state":row["state"],"progress":row["progress"],"replay":payload,
                "winner":row["winner"],"result_revision":row["result_revision"],"event_id":row["event_id"],
                "event_status":row["event_status"],"started_at":row["started_at"],"ended_at":row["ended_at"]}


@app.get("/api/live/matches")
def live_matches(event_id:str|None=None):
    with db.connect() as conn:
        return list(conn.execute("""SELECT f.id,e.id AS event_id,e.name,e.status AS event_status,
            f.manifest->'bots'->0->>'model' AS left_model,f.manifest->'bots'->1->>'model' AS right_model,
            f.manifest->'sides' AS sides,r.standings,r.winner,j.progress,j.state
            FROM fixture f JOIN event e ON e.id=f.event_id JOIN rules rls ON rls.version=e.rules_version
            JOIN job j ON j.target=f.id AND j.kind='match' LEFT JOIN result r ON r.fixture_id=f.id
            WHERE coalesce((rls.config->>'publish_replay')::boolean,false) AND f.execution=e.execution
              AND (%s::text IS NULL OR e.id=%s)
              AND (j.state='leased' OR (j.state='done' AND r.recorded_at>clock_timestamp()-interval '1 day'))
            ORDER BY (j.state='leased') DESC, r.recorded_at DESC NULLS LAST,j.created_at LIMIT 32""",(event_id,event_id)))


@app.get("/api/live/development")
def public_live_development():
    with db.connect() as conn:
        return [live.visible(row,False) for row in conn.execute("""SELECT s.* FROM live_session s JOIN event e ON e.id=s.event_id
            WHERE s.policy->>'public'='true' AND s.archived_at IS NULL AND e.archived_at IS NULL
            AND NOT e.options ? 'deleted' ORDER BY s.created_at DESC LIMIT 40""")]


@app.get("/api/admin/live/development")
def admin_live_development(group:str="active",status:str="all",search:str="",page:int=1,arena_session:str|None=Cookie(None)):
    from . import event_management
    require(group in ("active","history","archived") and status in ("all",*event_management.ACTIVE_LIVE,*event_management.HISTORY_LIVE)
            and 1<=page<=100000 and len(search)<=120,"开发场次筛选或页码无效")
    with db.connect() as conn:
        authenticate(conn,arena_session)
        control=conn.execute("SELECT * FROM live_control").fetchone()
        totals=live.meter(conn)
        ratio=float(totals["dollars"]/control["global_dollars"]) if control["global_dollars"] else 0
        summary=event_management.list_development(conn,group,status,search.strip(),page)
        return {**summary,"control":control,"usage":totals,"now":live.clock(conn),
                "warning":90 if ratio>=.9 else 80 if ratio>=.8 else None}


@app.get("/api/admin/live/deleted-costs")
def admin_deleted_costs(page:int=1,arena_session:str|None=Cookie(None)):
    require(1<=page<=100000,"账务页码无效")
    with db.connect() as conn:
        authenticate(conn,arena_session)
        return {"items":list(conn.execute("""SELECT id,deleted_service,model_id,status,dollars,provider_confirmed
          FROM live_call WHERE deleted_event_id IS NOT NULL AND NOT provider_confirmed AND billing_type='api'
          ORDER BY created_at DESC,id DESC LIMIT 12 OFFSET %s""",((page-1)*12,)))}


@app.get("/api/live/development/{ident}")
def public_live_detail(ident:str):
    with db.connect() as conn:
        return live.detail(conn,ident,False)


@app.get("/api/admin/live/development/{ident}")
def admin_live_detail(ident:str,arena_session:str|None=Cookie(None)):
    with db.connect() as conn:
        authenticate(conn,arena_session)
        return live.detail(conn,ident,True)


@app.get("/api/admin/live/development/{ident}/files/{model}")
def admin_live_files(ident:str,model:str,revision:int|None=None,arena_session:str|None=Cookie(None)):
    with db.connect() as conn:
        authenticate(conn,arena_session)
        return live.files(conn,ident,model,revision)


@app.get("/api/admin/live/development/{ident}/calls/{call_id}/prompt")
def admin_call_prompt(ident:str,call_id:str,arena_session:str|None=Cookie(None)):
    with db.connect() as conn:
        authenticate(conn,arena_session)
        record=conn.execute("""SELECT b.body FROM live_call c JOIN blob b ON b.hash=c.prompt_hash
            WHERE c.session_id=%s AND c.id=%s""",(ident,call_id)).fetchone()
        require(record,"此调用没有保存请求快照",404)
        return {"prompt":record["body"].decode()}


def live_stream(request,scope,ident,after,once,token=None,private=False):
    try:
        cursor=max(after,int(request.headers.get("last-event-id","0")))
    except ValueError:
        raise ArenaError("事件游标无效") from None
    require(0<=cursor<2**63,"事件游标无效")

    def read(index,access=True):
        with db.connect() as conn:
            if access:
                if private:
                    authenticate(conn,token)
                elif scope=="development":
                    live.public_session(conn,ident)
                else:
                    event=conn.execute("SELECT event_id FROM fixture WHERE id=%s",(ident,)).fetchone()
                    require(event and league.config_for(conn,league.find_event(conn,event["event_id"]))["publish_replay"],
                            "未公开对局直播",404)
            return list(conn.execute("""SELECT id,kind,payload,created_at FROM live_signal
                WHERE scope=%s AND subject=%s AND id>%s AND (%s OR NOT private) ORDER BY id LIMIT 200""",
                (scope,ident,index,private)))

    async def stream(initial):
        index=cursor
        yield "retry: 1000\n\n"
        records=initial
        for turn in range(100):
            for item in records:
                index=item["id"]
                yield f"id: {index}\ndata: {db.canonical(item).decode()}\n\n"
            if once or await request.is_disconnected():
                return
            if turn%20==19:
                yield ": keep-alive\n\n"
            if len(records)<200:
                await asyncio.sleep(.25)
            try:
                records=await run_in_threadpool(read,index,turn%12==0)
            except ArenaError:
                return
    return StreamingResponse(stream(read(cursor)),media_type="text/event-stream",
                             headers={"Cache-Control":"no-store","X-Accel-Buffering":"no"})


@app.get("/api/live/development/{ident}/stream")
def stream_public_development(ident:str,request:Request,after:int=0,once:bool=False):
    return live_stream(request,"development",ident,after,once)


@app.get("/api/admin/live/development/{ident}/stream")
def stream_admin_development(ident:str,request:Request,after:int=0,once:bool=False,arena_session:str|None=Cookie(None)):
    return live_stream(request,"development",ident,after,once,arena_session,True)


@app.get("/api/live/matches/{ident}/stream")
def stream_match(ident:str,request:Request,after:int=0,once:bool=False):
    return live_stream(request,"match",ident,after,once)


@app.post("/api/admin/login")
def login(request:Request,data:dict,response:Response):
    origin(request)
    actor=admin.identifier(data.get("id"))
    key=data.get("key")
    require(isinstance(key,str) and 8<=len(key)<=256,"登录凭据无效",401)
    error=None
    with db.connect() as conn:
        row=conn.execute("""SELECT *,coalesce(otp_window>clock_timestamp()-interval '5 minutes',false)
                          AS recent FROM admin_user WHERE id=%s FOR UPDATE""",(actor,)).fetchone()
        require(row and row["enabled"],"登录凭据无效",401)
        locked=row["recent"] and row["failed_otp"]>=8
        password_only=not row["totp_required"]
        if password_only and locked:
            raise ArenaError("登录尝试过多，请稍后重试",429)
        valid_key=admin.login_key_matches(key,row["key_hash"])
        if not password_only:
            require(valid_key,"登录凭据无效",401)
        if locked:
            error=("动态验证码尝试过多，请稍后重试",429)
        elif not valid_key or (not password_only and not admin.check_otp(row["totp_secret"],data.get("otp"))):
            conn.execute("""UPDATE admin_user SET failed_otp=%s,
                  otp_window=CASE WHEN %s THEN otp_window ELSE clock_timestamp() END WHERE id=%s""",
                         ((row["failed_otp"] if row["recent"] else 0)+1,row["recent"],actor))
            error=("登录凭据无效",401)
        else:
            token=secrets.token_urlsafe(32)
            conn.execute("UPDATE admin_user SET failed_otp=0,otp_window=NULL WHERE id=%s",(actor,))
            conn.execute("DELETE FROM admin_session WHERE expires_at<=clock_timestamp()")
            conn.execute("""INSERT INTO admin_session VALUES (%s,%s,clock_timestamp()+interval '8 hours')""",
                         (admin.key(token),actor))
    if error:
        raise ArenaError(*error)
    response.set_cookie(COOKIE,token,max_age=28800,secure=os.environ["ARENA_ADMIN_ORIGIN"].startswith("https://"),
                        httponly=True,samesite="strict",path="/api/admin")
    return {"actor":actor}


@app.post("/api/admin/logout")
def logout(request:Request,response:Response,arena_session:str|None=Cookie(None)):
    origin(request)
    if arena_session:
        with db.connect() as conn:
            conn.execute("DELETE FROM admin_session WHERE token_hash=%s",(admin.key(arena_session),))
    response.delete_cookie(COOKIE,path="/api/admin")
    return {"status":"signed_out"}


@app.get("/api/admin/codex/{action}")
async def codex_read(action:str,request:Request,response:Response,arena_session:str|None=Cookie(None)):
    origin_host=request.headers.get("host","")
    require(origin_host==os.environ["ARENA_ADMIN_ORIGIN"].split("://",1)[-1],"仅在管理站点访问",403)
    with db.connect() as conn:
        authenticate(conn,arena_session)
    response.headers["Cache-Control"]="no-store"
    require(action in ("status","models"),"未知 Codex 操作",404)
    if not os.getenv(codex_link.SOCKET) and action=="status":
        return {"state":"disabled","windows":[]}
    try:
        return await codex_link.request(action,timeout=28)
    except codex_link.CodexError as exc:
        raise ArenaError(str(exc),503) from None


@app.post("/api/admin/codex/{action}")
async def codex_write(action:str,data:dict,request:Request,response:Response,arena_session:str|None=Cookie(None)):
    origin(request)
    require(request.headers.get("host")==os.environ["ARENA_ADMIN_ORIGIN"].split("://",1)[-1],"仅在管理站点访问",403)
    with db.connect() as conn:
        actor=authenticate(conn,arena_session)
    response.headers["Cache-Control"]="no-store"
    require(action in ("login","logout"),"未知 Codex 操作",404)
    if action=="logout":
        require(data.get("confirm")=="确认","请输入「确认」后解除授权")
    try:
        result=await codex_link.request(action,timeout=40)
    except codex_link.CodexError as exc:
        raise ArenaError(str(exc),409 if exc.code=="busy" else 503) from None
    with db.connect() as conn:
        db.audit(conn,actor,"codex."+action,"私有 ChatGPT 编程连接",None,{"action":action})
    return result


@app.get("/api/admin/state")
def admin_state(season:int|None=None,half:int|None=None,arena_session:str|None=Cookie(None)):
    with db.connect() as conn:
        actor=authenticate(conn,arena_session)
        select=lambda sql,*args:list(conn.execute(sql,args))
        years=[r["season"] for r in select("SELECT season FROM event UNION SELECT season FROM seat UNION SELECT season FROM seat_allocation ORDER BY season DESC")]
        requested=season or (years[0] if years else datetime.now(timezone.utc).year)
        require(half in (None,1,2),"半年度无效")
        half=half or league.default_seat_half(requested,rules.active(conn)["config"])
        return {"actor":actor,"season":requested,"half":half,"seasons":sorted(set(years+[requested]),reverse=True),
                "revision":db.revision(conn),"rules":rules.active(conn),
                "rule_versions":select("SELECT version,actor,created_at FROM rules ORDER BY version DESC LIMIT 50"),
                "models":select("""SELECT m.*,v.label AS version FROM model m JOIN model_version v ON v.id=m.current_version
                                   ORDER BY m.name,m.id"""),
                "seats":select("SELECT * FROM seat WHERE season=%s AND half=%s ORDER BY position",requested,half),
                "allocations":select("SELECT * FROM seat_allocation WHERE season=%s ORDER BY half",requested),
                "events":select("SELECT * FROM event WHERE season=%s AND archived_at IS NULL ORDER BY starts_at DESC,id LIMIT 160",requested),
                "live_sessions":select("""SELECT s.id,s.event_id,s.name,s.status FROM live_session s JOIN event e ON e.id=s.event_id
                    WHERE s.archived_at IS NULL AND e.archived_at IS NULL ORDER BY s.created_at DESC LIMIT 160"""),
                "event_history":select("""SELECT h.id,h.event_id,h.document->>'name' AS name,
                    h.document->>'status' AS status,h.created_at FROM event_history h
                    JOIN event e ON e.id=h.event_id WHERE e.season=%s ORDER BY h.id DESC LIMIT 100""",requested),
                "challengers":select("SELECT * FROM challenger WHERE season=%s ORDER BY ranking",requested),
                "releases":select("SELECT * FROM model_release ORDER BY activates_at DESC LIMIT 100"),
                "scores":select("SELECT * FROM score WHERE season=%s ORDER BY id DESC LIMIT 200",requested),
                "builds":select("""SELECT id,model_id,version_id,status,source_hash,prompt_hash,sandbox_image,started_at,finished_at,diagnostic
                                   FROM bot_build ORDER BY started_at DESC LIMIT 100"""),
                "jobs":select("SELECT id,kind,target,state,attempt,error FROM job WHERE state='failed' ORDER BY created_at LIMIT 100"),
                "workers":select("SELECT id,enabled,last_seen,environment FROM worker ORDER BY id"),
                "cost":accounting.usage(conn),
                "audit":select("SELECT id,actor,operation,reason,created_at FROM audit ORDER BY id DESC LIMIT 100"),
                "batches":select("SELECT id,name,opens_at,deadline,max_calls,max_tokens FROM generation_batch ORDER BY opens_at DESC LIMIT 60"),
                "generation":select("""SELECT id,batch_id,model_id,version_id,provider_model,status,started_at,finished_at,
                                         calls,input_tokens,output_tokens,error,build_id
                                         FROM generation_run ORDER BY id DESC LIMIT 300""")}


@app.get("/api/admin/d1")
def admin_d1(arena_session:str|None=Cookie(None)):
    from . import d1
    with db.connect() as conn:
        authenticate(conn,arena_session)
        return d1.metadata(conn)


@app.get("/api/admin/events")
def admin_events(season:int,status:str="all",search:str="",page:int=1,arena_session:str|None=Cookie(None)):
    from . import event_management
    require(2000<=season<=2200 and 1<=page<=100000 and len(search)<=120 and status in
            ("all","archived","draft","locked","running","paused","complete","cancelled","terminated"),"赛事筛选或页码无效")
    with db.connect() as conn:
        authenticate(conn,arena_session)
        return event_management.list_events(conn,season,status,search.strip(),page)


@app.post("/api/admin/d12/estimate")
def estimate_stages(data:dict,request:Request,arena_session:str|None=Cookie(None)):
    from . import d12, game_multi
    origin(request)
    with db.connect() as conn:
        authenticate(conn,arena_session)
        members=data.get("models")
        require(isinstance(members,list) and len(members)<=game_multi.MAX_PLAYERS and
                all(isinstance(m,str) for m in members) and len(set(members))==len(members),"请先选择模型")
        raw=data.get("stage_plan")
        require(isinstance(raw,dict),"请配置阶段")
        plan,matches=d12.plan({**raw,"confirmed":True},members)
        override=data.get("turns")
        turns=rules.match_turns(rules.active(conn)["config"]["turns"] if override is None else override,
                               "turns（规模预估的每局回合上限）")
        return {"matches":matches,"max_bot_turns":d12.estimate_bot_turns(plan,members,turns),"confirm":matches>500}


@app.post("/api/admin/d1/readiness")
def d1_readiness(data:dict,request:Request,arena_session:str|None=Cookie(None)):
    from . import d1
    origin(request)
    with db.connect() as conn:
        return d1.readiness(conn,data,authenticate(conn,arena_session))


@app.get("/api/admin/d1/roster")
def d1_roster(starts_at:str,arena_session:str|None=Cookie(None)):
    with db.connect() as conn:
        authenticate(conn,arena_session)
        date=admin.timestamp(starts_at)
        cfg=rules.active(conn)["config"]
        zone=rules.ZoneInfo(cfg["timezone"])
        season=date.astimezone(zone).year
        seat_half=rules.season_seat_half(date,cfg)
        rows=league.ranking(conn,season,rules.half(date,cfg),seat_half=seat_half)
        return {"ranking":rows,"seats":[r for r in rows if r["seat_position"] and r["seat_position"]<=rules.league_size(cfg)]}


@app.get("/api/admin/audit/{ident}")
def audit_detail(ident:int,arena_session:str|None=Cookie(None)):
    with db.connect() as conn:
        authenticate(conn,arena_session)
        row=conn.execute("SELECT * FROM audit WHERE id=%s",(ident,)).fetchone()
        require(row,"审计记录不存在",404)
        return row


@app.post("/api/admin/preview")
def preview(request:Request,data:dict,arena_session:str|None=Cookie(None)):
    origin(request)
    with db.connect() as conn:
        return admin.make_preview(conn,authenticate(conn,arena_session),data)


@app.post("/api/admin/commit/{ident}")
def commit(ident:str,request:Request,data:dict,arena_session:str|None=Cookie(None)):
    origin(request)
    with db.connect() as conn:
        result=admin.commit_preview(conn,authenticate(conn,arena_session),ident,data.get("confirm"))
    from .scheduler import wake
    wake()
    return result


@app.post("/internal/v1/jobs/claim")
def claim(data:dict,x_arena_worker:str|None=Header(None),authorization:str|None=Header(None)):
    with db.connect() as conn:
        node(conn,x_arena_worker,authorization)
        return {"job":jobs.claim(conn,x_arena_worker,data.get("kinds"),data.get("image"),data.get("resources"),data.get("projects"),
                                 data.get("workflow"),data.get("bot_slots"))}


@app.post("/internal/v1/jobs/{ident}/{action}")
def job_state(ident:str,action:str,data:dict,x_arena_worker:str|None=Header(None),
              authorization:str|None=Header(None)):
    handler={"heartbeat":jobs.heartbeat,"result":jobs.receive,"failure":jobs.failure,"progress":jobs.progress}.get(action)
    require(handler,"未知节点操作",404)
    with db.connect() as conn:
        node(conn,x_arena_worker,authorization)
        result=handler(conn,ident,x_arena_worker,data)
    if action=="result":
        from .scheduler import wake
        wake()
    return result


@app.get("/internal/v1/jobs/{ident}/blob/{digest}")
def blob(ident:str,digest:str,attempt:int,x_arena_worker:str|None=Header(None),
         authorization:str|None=Header(None)):
    with db.connect() as conn:
        node(conn,x_arena_worker,authorization)
        body=jobs.fetch_blob(conn,ident,x_arena_worker,attempt,digest)
    return Response(body,media_type="application/octet-stream",headers={"Cache-Control":"no-store"})


@app.get("/internal/v1/metrics")
def metrics(x_arena_worker:str|None=Header(None),authorization:str|None=Header(None)):
    with db.connect() as conn:
        node(conn,x_arena_worker,authorization)
        rows=list(conn.execute("SELECT kind,state,count(*) AS n FROM job GROUP BY kind,state ORDER BY kind,state"))
        workers=conn.execute("SELECT count(*) AS n FROM worker WHERE enabled AND last_seen>clock_timestamp()-interval '2 minutes'").fetchone()
        costs=accounting.usage(conn)["jobs"]
    lines=["# TYPE arena_jobs gauge",*(f'arena_jobs{{kind="{r["kind"]}",state="{r["state"]}"}} {r["n"]}' for r in rows),
           f'arena_online_workers {workers["n"]}',
           *(f'arena_attempt_wall_seconds{{kind="{r["kind"]}"}} {int(r["seconds"])}' for r in costs)]
    return Response("\n".join(lines)+"\n",media_type="text/plain; version=0.0.4")
