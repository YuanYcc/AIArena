"""统一开发场次、预算预留与正式开赛屏障。所有截止检查使用数据库时间。"""
from datetime import timedelta
from decimal import Decimal
import logging
import math
import re
import difflib

from . import admin, codex_link, competition, cost, db, project, rules
from .errors import ArenaError, require

ZERO = Decimal(0)
LOG=logging.getLogger("arena.live")
MAX_TRANSIENT_RETRIES=3


class CutoffReached(Exception):
    pass


def emit(conn, scope, subject, kind, data, private=False):
    return conn.execute("""INSERT INTO live_signal(scope,subject,kind,private,payload)
        VALUES (%s,%s,%s,%s,%s) RETURNING id""",(scope,subject,kind,private,db.jsonb(data))).fetchone()["id"]


def clock(conn):
    return conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]


def busy(conn,models):
    return bool(conn.execute("""SELECT 1 WHERE EXISTS(SELECT 1 FROM live_call
          WHERE model_id=ANY(%s) AND status='reserved') OR EXISTS(SELECT 1 FROM generation_run g
          WHERE g.model_id=ANY(%s) AND g.status='running' AND g.lease_until>clock_timestamp())""",
          (models,models)).fetchone())


def concurrent_count(conn):
    return conn.execute("""SELECT (SELECT count(*) FROM live_call WHERE status='reserved')+
        (SELECT count(*) FROM generation_run WHERE status='running' AND lease_until>clock_timestamp()) AS n""").fetchone()["n"]


def session(conn, ident, lock=False, *, missing=False):
    row=conn.execute("SELECT * FROM live_session WHERE id=%s"+(" FOR UPDATE" if lock else ""),(ident,)).fetchone()
    require(row or missing,"开发场次不存在",404)
    return row


def public_session(conn,ident):
    row=conn.execute("""SELECT s.* FROM live_session s JOIN event e ON e.id=s.event_id
        WHERE s.id=%s AND s.archived_at IS NULL AND e.archived_at IS NULL AND NOT e.options ? 'deleted'
        AND s.policy->>'public'='true'""",(ident,)).fetchone()
    require(row,"未公开开发直播",404)
    return row


def amount(value):
    return str(rules.number(value,Decimal("0.001"),1000000)) if value not in (None,"") else None


def optional_tokens(value):
    return rules.integer(value,1,1000000000) if value is not None else None


def create(conn,data,*,wizard=False):
    event=competition.find_event(conn,admin.identifier(data.get("event_id")))
    require(not event["options"].get("d1_dev") or wizard,"D1 赛事须通过赛事向导确认开发",409)
    models, _=competition.selection(conn,event)
    require(event["kind"]!="play_in","联赛资格赛继续由现有系统管理")
    requested=data.get("models")
    if requested is not None:
        require(isinstance(requested,list) and all(isinstance(x,str) for x in requested)
                and len(requested)==len(models) and set(requested)==set(models),"参赛模型须与现有赛事资格名单一致")
    opens=admin.timestamp(data.get("opens_at"))
    deadline=admin.timestamp(data["deadline"]) if data.get("deadline") else opens+timedelta(minutes=rules.integer(data.get("minutes",30),1,360))
    require(0<(deadline-opens).total_seconds()<=21600 and deadline>clock(conn),"开发期限无效")
    suppliers=data.get("suppliers",{})
    require(isinstance(suppliers,dict) and len(suppliers)<=24,"供应商并发配置无效")
    fallback=data.get("fallback","last_ready")
    require(fallback in ("last_ready","disqualify"),"失败处理规则无效")
    if event["price_snapshot"] is None:
        event=cost.freeze_event(conn,event)
    policy={
        "parallel":rules.integer(data.get("parallel",24),1,24),
        "suppliers":{admin.identifier(k):rules.integer(v,1,24) for k,v in suppliers.items()},
        "calls":rules.integer(data.get("calls",4),1,30),
        "output_tokens":rules.integer(data.get("output_tokens",4096),128,30000),
        "model_tokens":optional_tokens(data.get("model_tokens")),
        "event_tokens":optional_tokens(data.get("event_tokens")),
        "model_dollars":amount(data.get("model_dollars")),
        "event_dollars":amount(data.get("event_dollars")),
        "prepare_seconds":rules.integer(data.get("prepare_seconds",180),1,3600),
        "fallback":fallback,
        "auto_start":data.get("auto_start",False),
        "public":data.get("public",False),
        "instructions":admin.text(data.get("instructions") or "实现最优的晶体采集策略。",12000),
        "price_snapshot":event["price_snapshot"],
        "entrants":models,
    }
    require(all(type(policy[k]) is bool for k in ("auto_start","public")),"场次开关无效")
    dev=event["options"].get("d1_dev")
    if dev is not None:
        policy["d1"]=dev
        if not dev["iterate"]:
            policy["calls"]=1
    if event["options"].get("d12"):
        # 冻结队伍与阶段，开发开始前即可向 Bot 提供统一赛场说明。
        policy["d12"]=event["options"]["d12"]
    ident=db.uid()
    starter=project.save(conn,project.STARTER)
    row=conn.execute("""INSERT INTO live_session(id,event_id,name,opens_at,deadline,policy,kit_hash)
        VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (ident,event["id"],admin.text(data.get("name") or event["name"]),opens,deadline,db.jsonb(policy),starter)).fetchone()
    for model_id in models:
        m=admin.get_model(conn,model_id)
        require(m["status"]=="active" and m["service"] and m["provider_model"],f"模型 {model_id} 尚未配置供应商")
        conn.execute("""INSERT INTO live_entry(session_id,model_id,version_id,service,provider_model,provider_effort,head)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""",(ident,model_id,m["current_version"],m["service"],m["provider_model"],
            dev["effort"] if dev and dev["effort"]!="default" else m["provider_effort"],starter))
    emit(conn,"development",ident,"phase",{"status":"WAITING"})
    return row


def transition(conn,row,status,error=None):
    result=conn.execute("UPDATE live_session SET status=%s,error=%s WHERE id=%s RETURNING *",
                        (status,error,row["id"])).fetchone()
    emit(conn,"development",row["id"],"phase",{"status":status,"error":error})
    return result


def freeze(conn,row):
    now=clock(conn)
    cutoff=min(now,row["deadline"])
    row=transition(conn,row,"FREEZING")
    row=conn.execute("""UPDATE live_session SET frozen_at=%s,prepare_until=clock_timestamp()+make_interval(secs=>%s)
        WHERE id=%s RETURNING *""",(cutoff,row["policy"]["prepare_seconds"],row["id"])).fetchone()
    for e in conn.execute("SELECT * FROM live_entry WHERE session_id=%s ORDER BY model_id",(row["id"],)):
        fallback=conn.execute("""SELECT b.id FROM live_revision r JOIN bot_build b ON b.id=r.build_id
            WHERE r.session_id=%s AND r.model_id=%s AND r.accepted_at<%s AND b.status='ready'
              AND NOT EXISTS(SELECT 1 FROM job j WHERE j.kind='build' AND j.target=b.id AND j.payload->>'tests'='false')
              AND b.finished_at<%s ORDER BY r.id DESC LIMIT 1""",(row["id"],e["model_id"],cutoff,cutoff)).fetchone()
        dev=row["policy"].get("d1")
        final=project.build(conn,e,e["head"],scope=row["event_id"] if dev else None,limit=dev["build_parallel"] if dev else None)
        conn.execute("INSERT INTO live_frozen VALUES (%s,%s,%s,%s,%s)",
                     (row["id"],e["model_id"],e["head"],final,fallback["id"] if fallback else None))
        conn.execute("UPDATE live_entry SET state='frozen' WHERE session_id=%s AND model_id=%s",(row["id"],e["model_id"]))
    return transition(conn,row,"BUILDING")


def prepare(conn,row):
    rows=list(conn.execute("""SELECT f.*,b.status,b.finished_at,k.status AS fallback_status FROM live_frozen f
         JOIN bot_build b ON b.id=f.final_build LEFT JOIN bot_build k ON k.id=f.fallback_build
         WHERE f.session_id=%s ORDER BY f.model_id""",(row["id"],)))
    if clock(conn)<row["prepare_until"] and any(r["status"]=="queued" for r in rows):
        return row
    for item in rows:
        if conn.execute("SELECT 1 FROM live_artifact WHERE session_id=%s AND model_id=%s",
                        (row["id"],item["model_id"])).fetchone():
            continue
        build=item["final_build"] if item["status"]=="ready" and item["finished_at"]<=row["prepare_until"] else None
        if not build and row["policy"]["fallback"]=="last_ready" and item["fallback_status"]=="ready":
            build=item["fallback_build"]
        if build:
            conn.execute("""INSERT INTO live_artifact
                SELECT %s,%s,id,source_hash,binary_hash,sandbox_image FROM bot_build WHERE id=%s""",
                (row["id"],item["model_id"],build))
        conn.execute("UPDATE live_entry SET state=%s,error=%s WHERE session_id=%s AND model_id=%s",
                     ("ready" if build else "failed",None if build else "冻结版本未通过准备检查",row["id"],item["model_id"]))
        emit(conn,"development",row["id"],"prepared",{"model":item["model_id"],"ready":bool(build),
                                                      "fallback":bool(build and build!=item["final_build"])})
    ready=not conn.execute("SELECT 1 FROM live_entry WHERE session_id=%s AND state<>'ready'",(row["id"],)).fetchone()
    return transition(conn,row,"READY" if ready else "FAILED",None if ready else "名单有未就绪模型，原赛事资格规则阻止开赛")


def launch(conn,row):
    event=competition.find_event(conn,row["event_id"])
    entrants,snap=competition.selection(conn,event)
    require(entrants==row["policy"]["entrants"],"赛事资格或名单在开发后改变，请复核",409)
    require(not busy(conn,entrants),"参赛模型仍有开发请求，需等待本地关闭",409)
    frozen=list(conn.execute("""SELECT a.model_id AS model,a.build_id AS build,a.binary_hash,a.sandbox_image,e.version_id
       FROM live_artifact a JOIN live_entry e USING(session_id,model_id) JOIN model m ON m.id=e.model_id
       WHERE a.session_id=%s AND m.current_version=e.version_id AND m.status='active'""",(row["id"],)))
    require(len(frozen)==len(entrants) and len({r["sandbox_image"] for r in frozen})==1,"冻结制品或模型版本不一致",409)
    version=competition.rule_version(conn,event)
    event=competition.locked(conn,event,version,{**snap,"builds":{r["model"]:r for r in frozen}})
    competition.start(conn,event,live_release=True)
    admin.actor_event(conn,competition.find_event(conn,event["id"]),"live")
    return transition(conn,row,"RUNNING")


def operation(conn,action,data):
    if action=="live.create":
        return None,create(conn,data)
    if action=="live.control":
        before=conn.execute("SELECT * FROM live_control FOR UPDATE").fetchone()
        stopped=data.get("stopped",before["stopped"])
        require(type(stopped) is bool,"紧急停止值无效")
        after=conn.execute("""UPDATE live_control SET stopped=%s,global_dollars=%s,parallel=%s
            RETURNING *""",(stopped,amount(data["global_dollars"]) if "global_dollars" in data else before["global_dollars"],
            rules.integer(data.get("parallel",before["parallel"]),1,24))).fetchone()
        return before,after
    if action=="live.reconcile":
        conn.execute("SELECT * FROM live_control FOR UPDATE")
        ident=admin.identifier(data.get("call_id"))
        before=conn.execute("SELECT * FROM live_call WHERE id=%s FOR UPDATE",(ident,)).fetchone()
        require(before and before["status"]!="reserved","请求尚未完成或不存在",409)
        require(before["billing_type"]=="api","Codex 订阅调用不参与美元对账",409)
        if before["session_id"]:
            session(conn,before["session_id"],True)
        charge=rules.number(data.get("dollars"),0,1000000)
        cancelled=data.get("cancelled",False)
        require(type(cancelled) is bool,"供应商取消确认无效")
        after=conn.execute("""UPDATE live_call SET dollars=%s,provider_confirmed=true,
            status=CASE WHEN %s THEN 'provider_cancelled' ELSE status END WHERE id=%s RETURNING *""",
            (charge,cancelled,ident)).fetchone()
        if after["session_id"]:
            emit(conn,"development",after["session_id"],"usage",{"model":after["model_id"],"status":after["status"]})
        return before,after
    if action in ("live.start","live.cancel"):
        conn.execute("SELECT * FROM live_control FOR UPDATE")
    row=session(conn,admin.identifier(data.get("id")),True)
    event=competition.find_event(conn,row["event_id"])
    require(not row["archived_at"] and not event["archived_at"]
            and event["status"] not in ("complete","cancelled","terminated"),"已结束或归档的场次不可恢复",409)
    status=row["status"]
    now=clock(conn)
    after=None
    if action=="live.arm":
        require(status=="WAITING" and now<row["deadline"],"场次无法启动",409)
        row2=conn.execute("UPDATE live_session SET armed=true WHERE id=%s RETURNING *",(row["id"],)).fetchone()
        after=transition(conn,row2,"DEVELOPING") if now>=row["opens_at"] else row2
    elif action=="live.pause" and status=="DEVELOPING":
        after=transition(conn,row,"PAUSED")
    elif action=="live.resume" and status=="PAUSED" and now<row["deadline"]:
        after=transition(conn,row,"DEVELOPING")
    elif action=="live.freeze" and status in ("DEVELOPING","PAUSED"):
        after=freeze(conn,row)
    elif action=="live.cancel" and status in ("WAITING","DEVELOPING","PAUSED","BUILDING","READY"):
        from .event_management import stop_tasks
        stop_tasks(conn,row["event_id"])
        after=session(conn,row["id"])
    elif action=="live.start" and status=="READY":
        after=launch(conn,row)
    elif action=="live.retry_build" and status=="FAILED" and row["frozen_at"]:
        builds=list(conn.execute("""SELECT f.final_build,j.id FROM live_frozen f JOIN job j ON j.target=f.final_build AND j.kind='build'
            WHERE f.session_id=%s AND j.state='failed' AND NOT EXISTS(SELECT 1 FROM live_artifact a
               WHERE a.session_id=f.session_id AND a.model_id=f.model_id) FOR UPDATE OF j""",(row["id"],)))
        require(builds,"没有可恢复的冻结构建基础设施任务",409)
        for build in builds:
            conn.execute("""UPDATE job SET state='queued',owner=NULL,lease_until=NULL,not_before=clock_timestamp(),error=NULL
                             WHERE id=%s""",(build["id"],))
            conn.execute("UPDATE bot_build SET status='queued',diagnostic=NULL,finished_at=NULL WHERE id=%s",(build["final_build"],))
        conn.execute("UPDATE live_session SET prepare_until=clock_timestamp()+make_interval(secs=>%s) WHERE id=%s",
                     (row["policy"]["prepare_seconds"],row["id"]))
        after=transition(conn,row,"BUILDING")
    elif action=="live.retry" and status=="DEVELOPING" and now<row["deadline"]:
        model=admin.identifier(data.get("model"))
        entry=conn.execute("SELECT * FROM live_entry WHERE session_id=%s AND model_id=%s FOR UPDATE",(row["id"],model)).fetchone()
        require(entry,"本场模型不存在",404)
        rounds,limit=entry["successful_rounds"],row["policy"]["calls"]
        require(rounds<limit,f"已用完 {rounds}/{limit} 成功轮次",409)
        require(entry["error"]!="模型已提前提交终稿","模型已提前提交终稿",409)
        require(entry["state"] in ("exhausted","queued") and entry["error"],"仅可恢复失败、退避或预算拦截的调用",409)
        conn.execute("""UPDATE live_entry SET state='queued',retry_at=clock_timestamp(),retry_streak=0
            WHERE session_id=%s AND model_id=%s""",(row["id"],model))
        emit(conn,"development",row["id"],"model",{"model":model,"state":"queued"})
        after=row
    require(after,"当前场次状态无法执行该操作",409)
    return row,after


def tick():
    with db.connect() as conn:
        candidates=list(conn.execute("""SELECT id FROM live_session WHERE archived_at IS NULL AND status IN
            ('WAITING','DEVELOPING','PAUSED','BUILDING','READY','RUNNING') ORDER BY created_at"""))
    for candidate in candidates:
        with db.connect() as conn:
            db.revision(conn,write=True)
            conn.execute("SELECT * FROM live_control FOR UPDATE")
            release_old_calls(conn)
            row=session(conn,candidate["id"],True,missing=True)
            if not row or row["archived_at"]:
                continue
            now=clock(conn)
            state=row["status"]
            after=row
            if state=="WAITING" and row["armed"]:
                if now>=row["deadline"]:
                    after=transition(conn,row,"CANCELLED","未在截止前开始")
                elif now>=row["opens_at"]:
                    after=transition(conn,row,"DEVELOPING")
            elif state in ("DEVELOPING","PAUSED") and now>=row["deadline"]:
                after=freeze(conn,row)
            elif state=="BUILDING":
                after=prepare(conn,row)
            elif state=="READY" and row["policy"]["auto_start"]:
                event=competition.find_event(conn,row["event_id"])
                if event["starts_at"]<=now and not busy(conn,row["policy"]["entrants"]):
                    try:
                        with conn.transaction():
                            after=launch(conn,row)
                    except ArenaError as exc:
                        after=transition(conn,row,"FAILED",str(exc))
            elif state=="RUNNING":
                event=competition.find_event(conn,row["event_id"])
                if event["status"]=="complete":
                    after=transition(conn,row,"FINISHED")
                elif event["status"] in ("terminated","cancelled"):
                    after=transition(conn,row,"CANCELLED")
            if after!=row:
                db.audit(conn,"scheduler","live."+after["status"].lower(),"开发和比赛状态转换",row["status"],after["status"])
                db.bump(conn)


def release_old_calls(conn):
    # 调度器崩溃后无法得知供应商是否计费，保留预留直到后续账单核对。
    rows=list(conn.execute("""SELECT DISTINCT session_id FROM live_call WHERE status='reserved'
        AND deadline<=clock_timestamp() ORDER BY session_id"""))
    for old in rows:
        ident=old["session_id"]
        session(conn,ident,True)
        conn.execute("""WITH expired AS (UPDATE live_call SET status='unknown',error='执行器失联，费用待核对',
          transient_error=true,error_code='lease_expired',
          finished_at=clock_timestamp() WHERE session_id=%s AND status='reserved' AND deadline<=clock_timestamp() RETURNING model_id)
          UPDATE live_entry SET state=CASE WHEN retry_streak<%s THEN 'queued' ELSE 'exhausted' END,
          retry_streak=retry_streak+1,retry_at=clock_timestamp(),error='上次调用结果未知'
          WHERE session_id=%s AND model_id IN (SELECT model_id FROM expired) AND state='running'""",
          (ident,MAX_TRANSIENT_RETRIES,ident))


def estimate_input(prompt):
    # 按代码词段估计 ASCII，以 Unicode 字符估计其他文字，另留协议和模板余量。
    chunks=re.findall(r"[A-Za-z0-9_]+|[^\s]",prompt)
    base=sum(math.ceil(len(chunk)/3.5) if chunk.isascii() else 1 for chunk in chunks)
    return math.ceil((base+prompt.count("\n"))*1.2)+96


def meter(conn, ident=None, model=None):
    return conn.execute("""SELECT count(*) AS calls,coalesce(sum(input_tokens),0) AS input,
      coalesce(sum(output_tokens),0) AS output,
      coalesce(sum(CASE WHEN status='reserved' THEN reserved_tokens ELSE coalesce(input_tokens,0)+coalesce(output_tokens,0) END),0) AS tokens,
      coalesce(sum(CASE WHEN status='reserved' THEN reserved_dollars ELSE dollars END) FILTER(WHERE billing_type='api'),0) AS dollars,
      coalesce(sum(reserved_dollars) FILTER(WHERE billing_type='api' AND dollars IS NULL AND status IN ('reserved','unknown','local_cancelled')),0) AS held,
      coalesce(sum(dollars) FILTER(WHERE billing_type='api' AND NOT provider_confirmed),0) AS estimated,
      coalesce(sum(dollars) FILTER(WHERE billing_type='api' AND provider_confirmed),0) AS reported,
      count(*) FILTER(WHERE billing_type='subscription') AS subscription_calls,
      count(*) FILTER(WHERE billing_type='api' AND dollars IS NULL AND (status<>'reserved' OR reserved_dollars IS NULL)) AS unpriced
      FROM live_call WHERE (%s::text IS NULL OR session_id=%s) AND (%s::text IS NULL OR model_id=%s)""",
      (ident,ident,model,model)).fetchone()


def fits(used,key,need,limit):
    return limit is None or need is None or used[key]+need<=Decimal(limit)


def claim(conn):
    control=conn.execute("SELECT * FROM live_control FOR UPDATE").fetchone()
    release_old_calls(conn)
    if control["stopped"]:
        return None
    if concurrent_count(conn)>=control["parallel"]:
        return None
    candidates=list(conn.execute("""SELECT e.* FROM live_entry e JOIN live_session s ON s.id=e.session_id
      JOIN event owner_event ON owner_event.id=s.event_id
      LEFT JOIN bot_build b ON b.id=e.candidate_build
      WHERE s.status='DEVELOPING' AND s.opens_at<=clock_timestamp() AND s.deadline>clock_timestamp()
        AND s.archived_at IS NULL AND owner_event.archived_at IS NULL AND owner_event.status='draft'
        AND NOT EXISTS (SELECT 1 FROM event running WHERE running.status IN ('running','paused')
               AND running.snapshot->'entrants' ? e.model_id)
        AND e.retry_at<=clock_timestamp() AND (e.state='queued' OR (e.state='checking' AND b.status<>'queued'))
      ORDER BY e.attempts,e.retry_at,s.created_at,e.model_id LIMIT 256"""))
    for entry in candidates:
        row=session(conn,entry["session_id"],True)
        if row["status"]!="DEVELOPING" or row["deadline"]<=clock(conn):
            continue
        p=row["policy"]
        inflight=conn.execute("""SELECT count(*) AS event,
           count(*) FILTER(WHERE e.service=%s) AS supplier FROM live_call c JOIN live_entry e USING(session_id,model_id)
           WHERE c.status='reserved' AND c.session_id=%s""",(entry["service"],row["id"])).fetchone()
        if inflight["event"]>=p["parallel"] or inflight["supplier"]>=p["suppliers"].get(entry["service"],24):
            continue
        dev=p.get("d1")
        tools=dev["tools"] if dev else {}
        bundle={"instructions":p["instructions"]}
        if tools.get("sdk",True):
            bundle["rules"]=project.INSTRUCTIONS
        if p.get("d12"):
            from . import d12
            if tools.get("sdk",True):
                bundle["rules"]=d12.INSTRUCTIONS
            bundle["stages"]=d12.context(p["d12"],entry["model_id"])
            bundle["multi_protocol"]="星域争夺 v2 使用兼容的动作协议和 13×13 同步棋盘。观察包含 size、positions、teams、team、teammates、team_scores、out 和 legal。队友的数据只通过裁判观察读取。所有阶段使用同一版本二进制。"
        if tools.get("files",True):
            bundle["files"]=project.load(conn,entry["head"])
        if tools.get("diagnostics",True):
            bundle["check"]=conn.execute("SELECT diagnostic,status FROM bot_build WHERE id=%s",(entry["candidate_build"],)).fetchone()
        if tools.get("history"):
            bundle["history"]=list(conn.execute("""SELECT f.id,f.model_a,f.model_b,r.winner,e.name
               FROM fixture f JOIN result r ON r.fixture_id=f.id JOIN event e ON e.id=f.event_id
               WHERE f.model_a=%s OR f.model_b=%s ORDER BY e.starts_at DESC,f.id LIMIT 10""",
               (entry["model_id"],entry["model_id"])))
        if tools.get("docs"):
            from . import d11_docs
            bundle["documents"]=d11_docs.bundle(dev.get("documents",[]),multi=bool(p.get("d12")))
        if dev and dev["early_submit"]:
            bundle["submit"]="可在项目输出中附加 final: true，提前结束自己的开发。"
        prompt=db.canonical(bundle).decode()
        round_no=entry["successful_rounds"]+1
        previous=conn.execute("""SELECT c.transient_error,b.body FROM live_call c
            LEFT JOIN blob b ON b.hash=c.prompt_hash
            WHERE c.session_id=%s AND c.model_id=%s AND c.round_no=%s AND NOT c.accepted
            ORDER BY c.number DESC LIMIT 1""",(row["id"],entry["model_id"],round_no)).fetchone()
        if previous and previous["body"] is not None:
            prompt=previous["body"].decode()
        max_in=estimate_input(prompt)
        reserve_tokens=max_in+p["output_tokens"]
        rate=cost.price_for_entry(p,entry)
        reserve_dollars=cost.money(rate,max_in,p["output_tokens"])
        user=meter(conn,row["id"],entry["model_id"])
        event=meter(conn,row["id"])
        global_cost=meter(conn) if control["global_dollars"] is not None else None
        code=None
        if not tools.get("write",True):
            code="本场次禁止模型写入参赛源码"
        elif entry["successful_rounds"]>=p["calls"]:
            code=f"已用完 {entry['successful_rounds']}/{p['calls']} 成功轮次"
        elif entry["service"]==codex_link.SERVICE and (p["model_tokens"] or p["event_tokens"]):
            code="官方私有执行器无法承诺调用前的硬 Token 上限"
        elif not all((fits(user,"tokens",reserve_tokens,p["model_tokens"]),fits(event,"tokens",reserve_tokens,p["event_tokens"]),
                      fits(user,"dollars",reserve_dollars,p["model_dollars"]),fits(event,"dollars",reserve_dollars,p["event_dollars"]),
                      global_cost is None or fits(global_cost,"dollars",reserve_dollars,control["global_dollars"]))):
            code="预算不足：已知费用预留或 Token 预留超过上限"
        if code:
            conn.execute("UPDATE live_entry SET state='exhausted',error=%s WHERE session_id=%s AND model_id=%s",
                         (code,row["id"],entry["model_id"]))
            emit(conn,"development",row["id"],"model",{"model":entry["model_id"],"state":"exhausted","error":code})
            continue
        ident=db.uid()
        deadline=min(row["deadline"],clock(conn)+timedelta(seconds=200))
        if rate["billing_type"]=="api" and reserve_dollars is None:
            LOG.warning("费用未定价、需人工核对 session=%s call=%s service=%s model=%s",
                        row["id"],ident,entry["service"],entry["provider_model"])
        conn.execute("""INSERT INTO live_call(id,session_id,model_id,number,reserved_tokens,reserved_dollars,deadline,
           service,provider_model,round_no,prompt_hash,pricing,billing_type)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
           (ident,row["id"],entry["model_id"],entry["attempts"]+1,reserve_tokens,reserve_dollars,deadline,
            entry["service"],entry["provider_model"],round_no,db.store_blob(conn,prompt.encode()),db.jsonb(rate),rate["billing_type"]))
        conn.execute("""UPDATE live_entry SET state='running',attempts=attempts+1,
                     transient_retries=transient_retries+%s,error=NULL WHERE session_id=%s AND model_id=%s""",
                     (int(bool(previous and previous["transient_error"])),row["id"],entry["model_id"]))
        emit(conn,"development",row["id"],"request",{"model":entry["model_id"],"round":round_no})
        return {**entry,"call":ident,"deadline":deadline,"prompt":prompt,"max_tokens":p["output_tokens"],"rate":rate,
                "d1":dev,"round_no":round_no}
    return None


def still_open(conn,item):
    return bool(conn.execute("""SELECT 1 FROM live_session s JOIN live_call c ON c.session_id=s.id
      JOIN event e ON e.id=s.event_id
      WHERE c.id=%s AND c.status='reserved' AND c.deadline>clock_timestamp()
      AND s.status='DEVELOPING' AND s.deadline>clock_timestamp() AND NOT (SELECT stopped FROM live_control)
      AND s.archived_at IS NULL AND e.archived_at IS NULL AND e.status='draft'""",
      (item["call"],)).fetchone())


def settle(conn,item,files=None,*,inp=None,out=None,dollars=None,error=None,kind="completed",confirmed=False,retryable=False,
           early=False,cached=None,written=None,usage_note=None,error_code=None,provider_request_id=None):
    conn.execute("SELECT * FROM live_control FOR UPDATE")
    row=session(conn,item["session_id"],True,missing=True)
    call=conn.execute("SELECT * FROM live_call WHERE id=%s FOR UPDATE",(item["call"],)).fetchone()
    if not call or call["status"] not in ("reserved","unknown"):
        return False
    api=call["billing_type"]=="api"
    amount=(dollars if dollars is not None else cost.money(call["pricing"] or item["rate"],inp,out,cached,written)) if api else None
    if not usage_note and (inp is None or out is None):
        usage_note="供应商用量缺失"
    if not usage_note and inp==out==0:
        usage_note="供应商返回零 Token"
    if api and amount is None:
        LOG.warning("费用未定价、需人工核对 call=%s service=%s model=%s usage_note=%s",
                    call["id"],call["service"],call["provider_model"],usage_note or "无适用报价")
    fields=(kind,inp,out,amount,api and confirmed,error,cached,written,usage_note,error_code,provider_request_id)
    if not row:
        # 正式开发数据已经清除，仅保留迟到的账务回执。
        conn.execute("""UPDATE live_call SET status=%s,input_tokens=%s,output_tokens=%s,dollars=%s,
          provider_confirmed=%s,error=coalesce(%s,error),cached_input_tokens=%s,cache_write_tokens=%s,usage_note=%s,
          error_code=%s,provider_request_id=%s,finished_at=clock_timestamp()
          WHERE id=%s AND deleted_event_id IS NOT NULL""",
          (*fields,item["call"]))
        return False
    authoritative=call["status"]=="reserved"
    dev=row["policy"].get("d1")
    tools=dev["tools"] if dev else {}
    accepted=bool(kind=="completed" and files and authoritative and tools.get("write",True) and still_open(conn,item))
    if files and not accepted and not error:
        error="截止或状态变更，源码未接纳"
        error_code="cutoff_rejected"
    e=conn.execute("SELECT * FROM live_entry WHERE session_id=%s AND model_id=%s",(row["id"],item["model_id"])).fetchone()
    if accepted:
        previous=project.load(conn,e["head"])
        try:
            with conn.transaction():
                digest=project.save(conn,files)
                build=project.build(conn,e,digest,scope=row["event_id"] if dev else None,
                                    limit=dev["build_parallel"] if dev else None,tests=tools.get("tests",True)) if tools.get("compile",True) else None
                saved=conn.execute("""INSERT INTO live_revision(session_id,model_id,source_hash,build_id)
                    SELECT %s,%s,%s,%s WHERE clock_timestamp()<%s RETURNING id""",
                    (row["id"],e["model_id"],digest,build,min(row["deadline"],call["deadline"]))).fetchone()
                if not saved:
                    raise CutoffReached
            changes=[{"path":name,"change":"deleted" if name not in files else "created" if name not in previous else "modified"}
                     for name in sorted(set(files)|set(previous)) if files.get(name)!=previous.get(name)]
            submitted=dev and dev["early_submit"] and early
            state="exhausted" if submitted else "checking" if build else "queued"
            conn.execute("""UPDATE live_entry SET state=%s,head=%s,candidate_build=%s,error=%s,
                successful_rounds=successful_rounds+1,retry_streak=0
                WHERE session_id=%s AND model_id=%s""",(state,digest,build,"模型已提前提交终稿" if submitted else None,row["id"],e["model_id"]))
            emit(conn,"development",row["id"],"files",{"model":e["model_id"],"revision":saved["id"],"count":len(files)})
            emit(conn,"development",row["id"],"file_changes",{"model":e["model_id"],"revision":saved["id"],"changes":changes},private=True)
        except CutoffReached:
            accepted=False
            error="截止后未接纳源码"
            error_code="cutoff_rejected"
    conn.execute("""UPDATE live_call SET status=%s,input_tokens=%s,output_tokens=%s,dollars=%s,
        provider_confirmed=%s,error=%s,cached_input_tokens=%s,cache_write_tokens=%s,usage_note=%s,
        error_code=%s,provider_request_id=%s,accepted=%s,transient_error=%s,finished_at=clock_timestamp() WHERE id=%s""",
        (kind,inp,out,amount,api and confirmed,error,cached,written,usage_note,error_code,provider_request_id,
         accepted,retryable and not accepted,item["call"]))
    if not accepted and authoritative and e["state"]=="running":
        streak=e["retry_streak"]+int(retryable)
        state=("queued" if retryable and streak<=MAX_TRANSIENT_RETRIES else "exhausted") if row["status"] in ("DEVELOPING","PAUSED") else "frozen"
        message=(error+"（自动重试已达上限，可手动重试）" if
                 error and retryable and streak>MAX_TRANSIENT_RETRIES and state=="exhausted" else error)
        conn.execute("""UPDATE live_entry SET state=%s,error=%s,retry_streak=%s,
            retry_at=clock_timestamp()+make_interval(secs=>%s)
            WHERE session_id=%s AND model_id=%s""",(state,message,streak,2**min(streak,6),row["id"],e["model_id"]))
    emit(conn,"development",row["id"],"usage",{"model":e["model_id"],"status":kind,"input":inp,"output":out,"error":error})
    return accepted


def entries(conn,ident):
    return list(conn.execute("""SELECT e.model_id AS id,m.name,m.vendor,e.state,e.attempts,e.error,
       e.service,e.provider_model,e.successful_rounds,e.transient_retries,
       f.cutoff_hash,f.final_build,a.build_id AS selected_build,a.binary_hash,a.sandbox_image,
       b.status AS build_status,b.finished_at,
       coalesce((SELECT array_agg(k ORDER BY k) FROM jsonb_object_keys(convert_from(h.body,'UTF8')::jsonb) k),ARRAY[]::text[]) AS files
       FROM live_entry e JOIN model m ON m.id=e.model_id JOIN blob h ON h.hash=e.head
       LEFT JOIN live_frozen f USING(session_id,model_id) LEFT JOIN live_artifact a USING(session_id,model_id)
       LEFT JOIN bot_build b ON b.id=coalesce(f.final_build,e.candidate_build)
       WHERE e.session_id=%s ORDER BY m.name,m.id""",(ident,)))


def visible(row,private):
    return {k:row[k] for k in ("id","event_id","name","status","opens_at","deadline","frozen_at","prepare_until","error","armed")} | (
        {"policy":row["policy"]} if private else {})


def detail(conn,ident,private):
    row=session(conn,ident) if private else public_session(conn,ident)
    models=entries(conn,ident)
    config=row["policy"]
    used=meter(conn,ident)
    providers=list(conn.execute("""SELECT service,provider_model,billing_type,sum(input_tokens) AS input,sum(output_tokens) AS output,
       sum(dollars) FILTER(WHERE billing_type='api') AS dollars,
       sum(reserved_dollars) FILTER(WHERE billing_type='api' AND dollars IS NULL) AS held, count(*) AS calls
       FROM live_call WHERE session_id=%s GROUP BY service,provider_model,billing_type""",(ident,)))
    now=clock(conn)
    for m in models:
        m["usage"]=meter(conn,ident,m["id"])
        price=cost.price_for_entry(config,m)
        m["billing_type"]=price["billing_type"]
        m["round_limit"]=config["calls"]
        m["can_retry"]=(row["status"]=="DEVELOPING" and now<row["deadline"] and
                        m["successful_rounds"]<m["round_limit"] and m["state"] in ("exhausted","queued") and
                        bool(m["error"]) and m["error"]!="模型已提前提交终稿")
        m["price_unverified"]=price["billing_type"]=="api" and price.get("input") is None
        ratio=max((Decimal(m["usage"][key])/Decimal(limit) for key,limit in
                  (("dollars",config.get("model_dollars")),("tokens",config.get("model_tokens"))) if limit),default=ZERO)
        m["warning"]=90 if ratio>=Decimal(".9") else 80 if ratio>=Decimal(".8") else None
        if not private:
            m["file_count"]=len(m.pop("files"))
            for key in ("service","provider_model","can_retry"):
                m.pop(key)
    max_ratio=max((Decimal(used[key])/Decimal(limit) for key,limit in
                   (("dollars",config.get("event_dollars")),("tokens",config.get("event_tokens"))) if limit),default=ZERO)
    calls=list(conn.execute("""SELECT id,model_id,status,input_tokens,output_tokens,dollars,reserved_dollars,
        provider_confirmed,error,created_at,finished_at,service,provider_model,round_no,number,accepted,
        billing_type,usage_note,error_code,provider_request_id,prompt_hash FROM live_call WHERE session_id=%s ORDER BY created_at DESC LIMIT 100""",
        (ident,))) if private else []
    return {"session":visible(row,private),"models":models,"usage":used,"providers":providers if private else [],"calls":calls,
            "warning":90 if max_ratio>=Decimal(".9") else 80 if max_ratio>=Decimal(".8") else None,
            "now":now}


def files(conn,ident,model,revision=None):
    entry=conn.execute("SELECT * FROM live_entry WHERE session_id=%s AND model_id=%s",(ident,model)).fetchone()
    require(entry,"参赛模型不存在",404)
    revisions=list(conn.execute("""SELECT r.id,r.source_hash,r.accepted_at,b.status,b.diagnostic
      FROM live_revision r LEFT JOIN bot_build b ON b.id=r.build_id WHERE r.session_id=%s AND r.model_id=%s
      ORDER BY r.id DESC LIMIT 30""",(ident,model)))
    if revision is None:
        current=revisions[0] if revisions else None
    else:
        current=conn.execute("SELECT * FROM live_revision WHERE session_id=%s AND model_id=%s AND id=%s",
                             (ident,model,revision)).fetchone()
        require(current,"源码版本不存在",404)
    earlier=conn.execute("""SELECT source_hash FROM live_revision WHERE session_id=%s AND model_id=%s AND id<%s
                            ORDER BY id DESC LIMIT 1""",(ident,model,current["id"])).fetchone() if current else None
    latest=project.load(conn,current["source_hash"] if current else entry["head"])
    older=project.load(conn,earlier["source_hash"] if earlier else session(conn,ident)["kit_hash"])
    diffs={}
    for path in sorted(set(latest)|set(older)):
        patch="".join(difflib.unified_diff(older.get(path,"").splitlines(True),latest.get(path,"").splitlines(True),
                                           fromfile=path,tofile=path))
        if patch:
            diffs[path]=patch[:16000]
    final=conn.execute("""SELECT b.status,b.diagnostic,b.finished_at,f.cutoff_hash,a.build_id AS selected_build
       FROM live_frozen f JOIN bot_build b ON b.id=f.final_build LEFT JOIN live_artifact a
           ON a.session_id=f.session_id AND a.model_id=f.model_id
       WHERE f.session_id=%s AND f.model_id=%s""",(ident,model)).fetchone()
    return {"files":latest,"diffs":diffs,"revisions":revisions,"final":final}
