"""远程节点队列。PostgreSQL 租约与回执是唯一有效状态。"""
import base64
import binascii
import hmac
import re

from . import game
from .admin import key
from .db import bump, canonical, jsonb, revision, sha, store_blob
from .errors import require

LEASE = 45
ATTEMPTS = 4
IMAGE = re.compile(r"sha256:[a-f0-9]{64}\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")


def credential(conn,worker,token):
    row=conn.execute("SELECT token_hash,enabled FROM worker WHERE id=%s",(worker,)).fetchone()
    require(row and row["enabled"] and hmac.compare_digest(row["token_hash"],key(token)),
            "节点凭据无效",401)


def note(conn,row,worker,status,detail=None):
    conn.execute("""INSERT INTO attempt_log(job_id,attempt,worker_id,state,detail)
         VALUES (%s,%s,%s,%s,%s)""",(row["id"],row["attempt"],worker,status,jsonb(detail or {})))


def reap(conn):
    rows=conn.execute("""WITH candidates AS (
        SELECT id,owner,attempt FROM job WHERE state='leased' AND lease_until<=clock_timestamp()
        FOR UPDATE SKIP LOCKED LIMIT 100
      ) UPDATE job j SET state=CASE WHEN c.attempt >= %s THEN 'failed' ELSE 'queued' END,
          owner=NULL,lease_until=NULL,error='节点租约到期',progress=NULL
        FROM candidates c WHERE c.id=j.id RETURNING j.id,c.owner,c.attempt,j.state""",(ATTEMPTS,))
    for row in rows:
        note(conn,row,row["owner"],"expired")
        if row["state"]=="failed":
            conn.execute("""UPDATE bot_build SET status='failed',finished_at=clock_timestamp(),diagnostic='节点租约到期'
                WHERE id=(SELECT target FROM job WHERE id=%s AND kind='build')""",(row["id"],))


def claim(conn,worker,kinds,image,resources=None,projects=False,workflow=None,bot_slots=None):
    require(isinstance(image,str) and IMAGE.fullmatch(image),"镜像 ID 无效")
    require(isinstance(kinds,list) and 0<len(kinds)<=2 and all(x in ("match","build") for x in kinds),"队列无效")
    if resources is not None:
        require(isinstance(resources,dict) and set(resources)=={"cpus","memory_mib","disk_mib","load100"}
                and all(type(x) is int and 0<=x<=10**9 for x in resources.values()),"节点资源格式无效")
    d1=type(workflow) is int and workflow in (1,2)
    d12=type(workflow) is int and workflow==2
    if bot_slots is not None:
        require(type(bot_slots) is int and 0<=bot_slots<=1024,"节点 Bot 槽位无效")
    seen=conn.execute("UPDATE worker SET last_seen=clock_timestamp(),environment=%s WHERE id=%s AND enabled",
                      (jsonb({"image":image,"kinds":kinds,"resources":resources,"projects":projects is True,
                              "d1":d1,"d12":d12}),worker))
    require(seen.rowcount==1,"节点已撤销",401)
    # 跨节点以同一把事务锁检查并登记租约，防止同时抢占而超出场次并发限制。
    conn.execute("SELECT pg_advisory_xact_lock(402023)")
    candidate=conn.execute("""SELECT j.id FROM job j WHERE j.kind=ANY(%s) AND j.state='queued'
      AND j.not_before<=clock_timestamp()
      AND (%s OR NOT (j.payload ? 'project'))
      AND (%s OR NOT (j.payload ? 'd1_scope'))
      AND (%s OR NOT (j.payload ? 'd12_series'))
      AND (CASE WHEN j.kind='match' THEN jsonb_array_length(j.payload->'bots') ELSE 1 END)<=%s
      AND (NOT(j.payload ? 'd1_scope') OR (SELECT count(*) FROM job leased
        WHERE leased.kind=j.kind AND leased.state='leased' AND leased.lease_until>clock_timestamp()
          AND leased.payload->>'d1_scope'=j.payload->>'d1_scope') < (j.payload->>'d1_limit')::integer)
      AND (j.kind='build' OR (j.payload->>'image'=%s AND EXISTS (
        SELECT 1 FROM fixture f JOIN event e ON e.id=f.event_id WHERE f.id=j.target
          AND f.execution=e.execution AND e.status='running' AND f.status='queued')))
      ORDER BY j.created_at,j.id FOR UPDATE OF j SKIP LOCKED LIMIT 1""",
       (kinds,projects is True,d1,d12,bot_slots if bot_slots is not None else 1024,image)).fetchone()
    if not candidate:
        return None
    row=conn.execute("""UPDATE job SET state='leased',owner=%s,attempt=attempt+1,
                       lease_until=clock_timestamp()+make_interval(secs=>%s),progress=NULL
                       WHERE id=%s RETURNING *""",(worker,LEASE,candidate["id"])).fetchone()
    note(conn,row,worker,"leased")
    return {k:row[k] for k in ("id","kind","target","payload","attempt","lease_until")}


def locked_job(conn,job_id):
    row=conn.execute("SELECT *,lease_until>clock_timestamp() AS alive FROM job WHERE id=%s FOR UPDATE",
                     (job_id,)).fetchone()
    require(row,"任务不存在",404)
    return row


def valid_lease(row,worker,attempt):
    require(row["state"]=="leased" and row["alive"] and row["owner"]==worker
            and type(attempt) is int and row["attempt"]==attempt,"租约失效",409)


def heartbeat(conn,job_id,worker,data):
    row=locked_job(conn,job_id)
    valid_lease(row,worker,data.get("attempt"))
    progress=data.get("progress")
    require(progress is None or isinstance(progress,dict) and len(canonical(progress))<=4096,"进度超限")
    return conn.execute("""UPDATE job SET lease_until=clock_timestamp()+make_interval(secs=>%s),progress=coalesce(%s,progress)
                         WHERE id=%s RETURNING lease_until""",(LEASE,jsonb(progress) if progress else None,job_id)).fetchone()


def progress(conn,job_id,worker,data):
    from . import live
    row=locked_job(conn,job_id)
    valid_lease(row,worker,data.get("attempt"))
    require(row["kind"]=="match","仅对局可推送观战帧")
    event=conn.execute("""SELECT e.status FROM fixture f JOIN event e ON e.id=f.event_id
                          WHERE f.id=%s AND f.execution=e.execution""",(row["target"],)).fetchone()
    require(event and event["status"] in ("running","paused"),"对局执行代次失效",409)
    frames=data.get("rounds")
    require(isinstance(frames,list),"rounds（观战帧）须为数组")
    require(len(frames)<=row["payload"]["turns"],
            f"rounds（观战帧数）当前值 {len(frames)}，允许 0–{row['payload']['turns']} 帧")
    previous=(row["progress"] or {}).get("turn",-1)
    from . import game_multi
    multi=row["payload"]["game"]==game_multi.VERSION
    faults=data.get("faults",[]) if multi else []
    require(isinstance(faults,list) and len(faults)<=game_multi.MAX_PLAYERS,"判罚帧格式无效")
    if len(frames)>previous or (len(frames)==previous and len(faults)>(row["progress"] or {}).get("fault_count",0)):
        if multi:
            try:
                public=game_multi.replay(row["payload"],frames,faults,partial=True)
            except ValueError as exc:
                require(False,str(exc))
            except (TypeError,KeyError):
                require(False,"多人观战动作无效")
        else:
            board=game.initial(int(row["payload"]["seed"]))
            for actions in frames:
                require(board[2] and isinstance(actions,list) and len(actions)==2
                        and all(a in game.legal(p) for a,p in zip(actions,board[0])),"观战动作无效")
                board=game.advance(board,actions)
            public=game.snapshot(board)
        payload={**public,"turn":len(frames),"actions":frames[-1] if frames else [],
                 "attempt":row["attempt"],"fault_count":len(faults)}
        conn.execute("UPDATE job SET progress=%s WHERE id=%s",(jsonb(payload),job_id))
        live.emit(conn,"match",row["target"],"frame",payload)
    return {"paused":event["status"]=="paused"}


def fetch_blob(conn,job_id,worker,attempt,digest):
    require(HASH.fullmatch(digest),"内容摘要无效")
    row=conn.execute("SELECT *,lease_until>clock_timestamp() AS alive FROM job WHERE id=%s",(job_id,)).fetchone()
    require(row,"任务不存在",404)
    valid_lease(row,worker,attempt)
    allowed=([row["payload"]["hash"]] if row["kind"]=="build"
             else [b["binary_hash"] for b in row["payload"]["bots"]])
    require(digest in allowed,"制品不属于当前任务",403)
    return conn.execute("SELECT body FROM blob WHERE hash=%s",(digest,)).fetchone()["body"]


def receive(conn,job_id,worker,data):
    # 管理停止、已接纳结果与重复提交以一致的锁顺序进行。
    revision(conn,write=True)
    row=locked_job(conn,job_id)
    attempt=data.get("attempt")
    require(type(attempt) is int and attempt>0,"代次无效")
    digest=sha(canonical(data))
    if row["state"]=="done" and row["owner"]==worker and row["attempt"]==attempt:
        require(row["result_hash"]==digest,"回执正文不一致",409)
        return row["receipt"]
    valid_lease(row,worker,attempt)
    if row["kind"]=="build":
        image=data.get("image")
        require(isinstance(image,str) and IMAGE.fullmatch(image),"镜像 ID 无效")
        registered=conn.execute("SELECT environment->>'image' AS image FROM worker WHERE id=%s",(worker,)).fetchone()
        require(registered["image"]==image,"节点构建镜像漂移")
        binary=None
        if data.get("binary") is not None:
            try:
                binary=base64.b64decode(data["binary"],validate=True)
            except (TypeError,ValueError,binascii.Error):
                require(False,"无效二进制")
            require(binary.startswith(b"\x7fELF") and len(binary)<=2*1024*1024,"二进制大小或格式无效")
            require(not row["payload"].get("checks") or data.get("checks_passed") is True,"项目制品缺少检查回执")
        diagnostic=data.get("diagnostic","")
        require(isinstance(diagnostic,str) and len(diagnostic)<=6000,"诊断字段超限")
        conn.execute("""UPDATE bot_build SET status=%s,binary_hash=%s,sandbox_image=%s,diagnostic=%s,
                        finished_at=clock_timestamp() WHERE id=%s""",
                     ("ready" if binary else "rejected",store_blob(conn,binary) if binary else None,image,
                      diagnostic,row["target"]))
        receipt={"status":"ready" if binary else "rejected","build":row["target"]}
    else:
        from . import d12, game_multi
        manifest=row["payload"]
        require(data.get("manifest_hash")==sha(canonical(manifest)),"比赛清单不匹配",409)
        rounds,faults=data.get("rounds"),data.get("faults")
        require(isinstance(rounds,list) and isinstance(faults,list),"赛果格式无效")
        try:
            report=(game_multi.replay(manifest,rounds,faults) if manifest["game"]==game_multi.VERSION
                    else game.replay(int(manifest["seed"]),manifest["turns"],rounds,faults))
        except ValueError as exc:
            require(False,str(exc))
        except TypeError:
            require(False,"回放无法验证")
        e=conn.execute("""SELECT e.status,e.execution,e.id AS event_id,f.stage_name,f.series_id,f.execution AS fixture_run FROM event e
             JOIN fixture f ON f.event_id=e.id WHERE f.id=%s""",(row["target"],)).fetchone()
        require(e["status"] in ("running","paused") and e["execution"]==e["fixture_run"],
                "赛事执行版本失效",409)
        replay_hash=store_blob(conn,canonical(report))
        rankings=report.get("standings")
        conn.execute("INSERT INTO result(fixture_id,winner,replay_hash,reason,standings) VALUES (%s,%s,%s,%s,%s)",
                     (row["target"],report["winner"],replay_hash,report["reason"],jsonb(rankings) if rankings is not None else None))
        if e["series_id"]:
            d12.record(conn,e["event_id"],e["stage_name"],e["series_id"],report,manifest)
        conn.execute("UPDATE fixture SET status='completed' WHERE id=%s",(row["target"],))
        receipt={"status":"completed","fixture":row["target"],"replay_hash":replay_hash}
        from . import live
        live.emit(conn,"match",row["target"],"completed",{"winner":report["winner"],"turn":len(rounds)})
    conn.execute("UPDATE job SET state='done',result_hash=%s,receipt=%s,progress=NULL WHERE id=%s",
                 (digest,jsonb(receipt),job_id))
    note(conn,row,worker,"done")
    bump(conn)
    return receipt


def failure(conn,job_id,worker,data):
    row=locked_job(conn,job_id)
    valid_lease(row,worker,data.get("attempt"))
    message=data.get("message")
    require(isinstance(message,str) and 0<len(message)<=500,"失败说明无效")
    state="failed" if row["attempt"]>=ATTEMPTS else "queued"
    conn.execute("""UPDATE job SET state=%s,owner=NULL,lease_until=NULL,error=%s,progress=NULL,
       not_before=clock_timestamp()+make_interval(secs=>%s) WHERE id=%s""",
                 (state,message,2**min(row["attempt"],8),job_id))
    if row["kind"]=="build" and state=="failed":
        conn.execute("UPDATE bot_build SET status='failed',diagnostic=%s,finished_at=clock_timestamp() WHERE id=%s",
                     (message,row["target"]))
    note(conn,row,worker,state,{"error":message})
    return {"status":state}
