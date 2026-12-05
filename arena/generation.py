"""模型开发场次。每席单独保存提示词、输出预算、构建反馈与截止时间。"""
import asyncio
import json
import logging
import os
import re
import signal
from datetime import datetime,timedelta,timezone
from pathlib import Path

import httpx

from . import admin,codex_link,cost,db,rules,vertex
from .errors import ArenaError, require

LOG=logging.getLogger("arena.generation")
SYSTEM="""你参加 AI Arena 自主编程竞赛。输出一个完整 C++20 单文件 bot.cpp。只输出源码。
目标为 9×9 星域争夺。位置坐标从 0 到 8，地图横向镜像。晶体被踏上即计分。
动作 north/south/east/west/wait，每回合同步处理。争抢同格和互换位置时双方留在原位。
晶体耗尽或达到回合上限时按总分比较。你无外网，仅可用标准 C++ 和 arena.hpp。
使用 #include <arena.hpp>，返回 arena::run([](const arena::Json& s){ ... });
s 的字段为 you（0 或 1），size，positions（两方的 [x,y]），scores，crystals（[x,y,value] 数组），legal。
不能影响裁判、网络、运行环境或其他参赛队。可依据给出的本队编译诊断改善。
"""


def admin_batch(conn,action,p):
    if action=="generation.resume":
        ident=admin.identifier(p.get("id"))
        before=conn.execute("SELECT * FROM generation_run WHERE id=%s",(ident,)).fetchone()
        require(before and before["status"]=="paused","仅可恢复已暂停任务",409)
        after=conn.execute("""UPDATE generation_run g SET status='queued',error=NULL,claim_key=NULL
                              FROM generation_batch b WHERE g.id=%s AND b.id=g.batch_id
                              AND clock_timestamp()<b.deadline RETURNING g.*""",(ident,)).fetchone()
        require(after,"该编程场次已截止",409)
        return before,after
    if action!="generation.add":
        require(False,"未知开发场次操作",404)
    name=admin.text(p.get("name"))
    instructions=admin.text(p.get("instructions") or "优化晶体收集策略",12000)
    opens=admin.timestamp(p["opens_at"]) if p.get("opens_at") else datetime.now(timezone.utc)
    minutes=rules.integer(p.get("minutes",60),1,180)
    calls=rules.integer(p.get("max_calls",6),1,30)
    tokens=rules.integer(p.get("max_tokens",6000),128,30000)
    ids=p.get("models")
    require(isinstance(ids,list) and 1<=len(ids)<=rules.MAX_SEATS,"请选择 1–24 个模型")
    models=[admin.get_model(conn,i) for i in ids]
    require(len(set(ids))==len(ids),"模型重复")
    require(all(m["status"]=="active" and m["service"] and m["provider_model"] for m in models),"模型需启用并绑定供应商")
    ident=db.uid()
    conn.execute("""INSERT INTO generation_batch(id,name,instructions,opens_at,deadline,max_calls,max_tokens,queue_enabled)
                     VALUES (%s,%s,%s,%s,%s,%s,%s,true)""",
                 (ident,name,instructions,opens,opens+timedelta(minutes=minutes),calls,tokens))
    snapshot={"models":cost.catalog(conn)}
    for model in models:
        rate=cost.quote(snapshot,model["service"],model["provider_model"])
        conn.execute("""INSERT INTO generation_run(id,batch_id,model_id,version_id,service,provider_model,provider_effort,pricing)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                     (db.uid(),ident,model["id"],model["current_version"],model["service"],model["provider_model"],
                      model["provider_effort"],db.jsonb(rate)))
    return None,{"id":ident,"name":name,"models":ids,"opens_at":opens,"deadline":opens+timedelta(minutes=minutes)}


def providers():
    path=Path(os.environ["ARENA_PROVIDERS_FILE"])
    raw=json.loads(path.read_text())
    require(isinstance(raw,dict),"供应商配置无效")
    for name,cfg in raw.items():
        admin.identifier(name)
        require(isinstance(cfg,dict),"供应商配置无效")
        if cfg.get("kind") in vertex.KINDS:
            vertex.validate(cfg)
            continue
        require(cfg.get("kind") in ("openai","anthropic","openrouter"),"未知供应商协议")
        require(isinstance(cfg.get("key"),str) and cfg["key"],"供应商缺少密钥")
        require(isinstance(cfg.get("url"),str) and cfg["url"].startswith("https://"),"供应商地址须使用 HTTPS")
    return raw


async def provider_call(client,cfg,model,user,max_tokens,timeout):
    if cfg["kind"] in vertex.KINDS:
        return await vertex.call(client,cfg,model,user,SYSTEM,max_tokens,timeout)
    anthropic=cfg["kind"]=="anthropic"
    if anthropic:
        headers={"x-api-key":cfg["key"],"anthropic-version":"2023-06-01"}
        payload={"model":model,"system":SYSTEM,"messages":[{"role":"user","content":user}],"max_tokens":max_tokens}
        endpoint="/messages"
    else:
        headers={"Authorization":"Bearer "+cfg["key"]}
        payload={"model":model,"messages":[{"role":"system","content":SYSTEM},{"role":"user","content":user}],
                 cfg.get("token_field","max_completion_tokens"):max_tokens}
        endpoint="/chat/completions"
        if cfg["kind"]=="openrouter":
            payload["provider"]={"allow_fallbacks":False}
            if cfg.get("provider_order"):
                payload["provider"].update(order=cfg["provider_order"],only=cfg["provider_order"])
    response=await client.post(cfg["url"].rstrip("/")+endpoint,json=payload,headers=headers,timeout=timeout)
    response.raise_for_status()
    result=response.json()
    usage=result.get("usage",{})
    if anthropic:
        content="\n".join(part["text"] for part in result["content"] if part.get("type")=="text")
        return content,usage.get("input_tokens",0),usage.get("output_tokens",0)
    return result["choices"][0]["message"]["content"],usage.get("prompt_tokens",0),usage.get("completion_tokens",0)


class LegacyStopped(Exception):
    pass


async def legacy_infer(request):
    task=asyncio.create_task(request)
    try:
        while not task.done():
            with db.connect() as conn:
                stopped=conn.execute("SELECT stopped OR global_dollars IS NOT NULL AS halted FROM live_control").fetchone()["halted"]
            if stopped:
                raise LegacyStopped
            await asyncio.wait([task],timeout=.2)
        return task.result()
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)


def claim(conn):
    from . import live
    control=conn.execute("SELECT * FROM live_control FOR UPDATE").fetchone()
    if live.concurrent_count(conn)>=control["parallel"]:
        return None
    row=conn.execute("""SELECT g.id FROM generation_run g JOIN generation_batch b ON b.id=g.batch_id
         WHERE b.queue_enabled AND NOT (SELECT stopped OR global_dollars IS NOT NULL FROM live_control)
           AND b.opens_at<=clock_timestamp() AND b.deadline>clock_timestamp()
           AND NOT EXISTS (SELECT 1 FROM event e WHERE e.status IN ('running','paused') AND e.snapshot->'entrants' ? g.model_id)
           AND (g.status='queued' OR (g.status='running' AND g.lease_until<clock_timestamp()))
         ORDER BY b.opens_at,g.model_id FOR UPDATE OF g SKIP LOCKED LIMIT 1""").fetchone()
    if not row:
        return None
    claim_key=db.uid()
    return conn.execute("""UPDATE generation_run g SET status='running',claim_key=%s,
                      lease_until=clock_timestamp()+interval '5 minutes',
                      started_at=coalesce(started_at,clock_timestamp())
                      FROM generation_batch b WHERE g.id=%s AND g.batch_id=b.id
                      RETURNING g.*,b.instructions,b.deadline,b.max_tokens,b.max_calls""",
                        (claim_key,row["id"])).fetchone()


def context(row):
    with db.connect() as conn:
        found=conn.execute("""SELECT g.calls,g.build_id,g.status,g.claim_key,b.status AS build_status,
                        b.diagnostic,bl.body AS source
          FROM generation_run g LEFT JOIN bot_build b ON g.build_id=b.id
          LEFT JOIN blob bl ON bl.hash=b.source_hash WHERE g.id=%s""",(row["id"],)).fetchone()
    if found["claim_key"]!=row["claim_key"]:
        return None
    return found


async def run_session(client,configs,row):
    ident,claim_key=row["id"],row["claim_key"]
    cfg=configs.get(row["service"])
    codex=row["service"]==codex_link.SERVICE
    if codex:
        cfg={"kind":"private_codex"}
    error="供应商未配置" if cfg is None else None
    count=0
    while cfg and datetime.now(timezone.utc)<row["deadline"]:
        current=context(row)
        if not current or current["status"] not in ("running",):
            return
        if current["build_status"]=="queued":
            with db.connect() as conn:
                conn.execute("""UPDATE generation_run SET lease_until=clock_timestamp()+interval '5 minutes'
                             WHERE id=%s AND claim_key=%s AND status='running'""",(ident,claim_key))
            await asyncio.sleep(2)
            continue
        count=current["calls"]
        if count>=row["max_calls"]:
            break
        if codex:
            try:
                await codex_link.request("check",model=row["provider_model"],effort=row["provider_effort"])
            except codex_link.CodexError as exc:
                if exc.code=="busy":
                    await asyncio.sleep(1)
                    continue
                with db.connect() as conn:
                    conn.execute("""UPDATE generation_run SET status='paused',error=%s,lease_until=NULL
                                    WHERE id=%s AND claim_key=%s AND status='running'""",(str(exc),ident,claim_key))
                return
        prompt=row["instructions"]
        if current["source"]:
            prompt+="\n上一版同队源码：\n"+current["source"].decode()
            prompt+="\n上一版构建状态："+str(current["build_status"])+"\n"+(current["diagnostic"] or "")
        with db.connect() as conn:
            updated=conn.execute("""UPDATE generation_run SET calls=calls+1,
                         lease_until=clock_timestamp()+interval '5 minutes'
                         WHERE id=%s AND claim_key=%s AND status='running' AND calls<%s
                         AND clock_timestamp()<%s AND NOT (SELECT stopped OR global_dollars IS NOT NULL FROM live_control) RETURNING calls""",
                         (ident,claim_key,row["max_calls"],row["deadline"])).fetchone()
            if not updated:
                break
            count=updated["calls"]
            prompt_hash=db.store_blob(conn,db.canonical({"system":SYSTEM,"user":prompt}))
            rate=row["pricing"] or cost.quote({"models":cost.catalog(conn)},row["service"],row["provider_model"])
            conn.execute("""INSERT INTO generation_call(run_id,number,prompt_hash,pricing,billing_type)
                         VALUES (%s,%s,%s,%s,%s)""",(ident,count,prompt_hash,db.jsonb(rate),rate["billing_type"]))
        limit=min(180,(row["deadline"]-datetime.now(timezone.utc)).total_seconds())
        error=None
        source=None
        inp=out=0
        pause=False
        undispatched=False
        busy=False
        if limit<=0:
            error="开发截止"
        else:
            try:
                async with asyncio.timeout(limit):
                    if codex:
                        payload=await legacy_infer(codex_link.request("generate",timeout=limit,model=row["provider_model"],
                                                        effort=row["provider_effort"],prompt=prompt,instructions=SYSTEM,
                                                        max_tokens=row["max_tokens"],turn_timeout=max(1,limit-16),expires_at=row["deadline"].timestamp()))
                        source,inp,out=payload["source"],payload["input_tokens"],payload["output_tokens"]
                    else:
                        source,inp,out=await legacy_infer(provider_call(client,cfg,row["provider_model"],prompt,row["max_tokens"],limit))
            except LegacyStopped:
                error="主办方已停止推理；本地取消，费用待确认"
                pause=True
            except codex_link.CodexError as exc:
                error=str(exc)
                inp,out=exc.input_tokens,exc.output_tokens
                undispatched=not exc.attempted
                busy=exc.code=="busy"
                pause=exc.code in ("not_connected","quota","quota_unknown","credits","model","unavailable")
            except httpx.HTTPStatusError as exc:
                error=f"供应商 HTTP {exc.response.status_code}"
            except TimeoutError:
                error="Codex 请求超时，待人工确认" if codex else "TimeoutError"
                pause=codex
            except (httpx.HTTPError,ValueError,KeyError,TypeError,IndexError,ArenaError) as exc:
                error=type(exc).__name__
        with db.connect() as conn:
            db.revision(conn,write=True)
            valid=conn.execute("""SELECT id,model_id FROM generation_run WHERE id=%s AND claim_key=%s
                AND status='running' AND clock_timestamp()<%s AND NOT (SELECT stopped OR global_dollars IS NOT NULL FROM live_control)
                FOR UPDATE""",(ident,claim_key,row["deadline"])).fetchone()
            if valid and source and isinstance(source,str):
                source=re.sub(r"\A\s*```(?:cpp|c\+\+)?\s*|\s*```\s*\Z","",source).strip()
                if not 0<len(source.encode())<=128*1024:
                    error="供应商源码大小无效"
                else:
                    model=admin.get_model(conn,row["model_id"])
                    build=admin.enqueue_build(conn,model,source,prompt_hash,row["started_at"],row["version_id"])
                    conn.execute("UPDATE generation_run SET build_id=%s WHERE id=%s",(build["id"],ident))
                    db.bump(conn)
            elif not source and not error:
                error="供应商未返回源码"
            if undispatched and valid:
                conn.execute("DELETE FROM generation_call WHERE run_id=%s AND number=%s",(ident,count))
                conn.execute("UPDATE generation_run SET calls=calls-1 WHERE id=%s",(ident,))
            else:
                conn.execute("""UPDATE generation_call SET finished_at=clock_timestamp(),input_tokens=%s,
                              output_tokens=%s,error=%s,dollars=%s WHERE run_id=%s AND number=%s""",
                             (inp,out,error,cost.money(rate,inp,out),ident,count))
                conn.execute("""UPDATE generation_run SET input_tokens=input_tokens+%s,output_tokens=output_tokens+%s
                             WHERE id=%s""",(inp,out,ident))
            if pause:
                conn.execute("""UPDATE generation_run SET status='paused',error=%s,lease_until=NULL
                                WHERE id=%s AND claim_key=%s AND status='running'""",(error,ident,claim_key))
        if pause:
            return
        if busy:
            await asyncio.sleep(1)
            continue
        if error:
            await asyncio.sleep(min(2**count,16))
    with db.connect() as conn:
        conn.execute("""UPDATE generation_run SET
            status=CASE WHEN build_id IS NULL THEN 'failed' ELSE 'complete' END,
            finished_at=clock_timestamp(),error=%s,lease_until=NULL
            WHERE id=%s AND claim_key=%s AND status='running'""",(error,ident,claim_key))


async def main():
    from . import live, live_worker
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    cfg=providers()
    db.open_pool()
    running=set()
    stop=asyncio.Event()
    for sig in (signal.SIGINT,signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig,stop.set)
    concurrency=min(24,rules.integer(int(os.getenv("ARENA_AGENT_CONCURRENCY","15")),1,30))
    LOG.info("开发调度器启动，并发 %s",concurrency)
    next_heartbeat=0.0
    async with httpx.AsyncClient(follow_redirects=False,trust_env=False) as client:
        while not stop.is_set():
            for item in tuple(running):
                if item.done():
                    running.remove(item)
                    try:
                        item.result()
                    except Exception:
                        LOG.exception("开发任务恢复等待")
            with db.connect() as conn:
                now=asyncio.get_running_loop().time()
                if now>=next_heartbeat:
                    with conn.cursor() as cur:
                        cur.executemany("""INSERT INTO d1_provider_status(service,protocol) VALUES (%s,%s)
                            ON CONFLICT(service) DO UPDATE SET protocol=EXCLUDED.protocol,updated_at=clock_timestamp()""",
                            [(service,config["kind"]) for service,config in cfg.items()])
                    next_heartbeat=now+15.0
                conn.execute("""UPDATE generation_run g SET
                  status=CASE WHEN build_id IS NULL THEN 'failed' ELSE 'complete' END,
                  finished_at=clock_timestamp(),error=coalesce(error,'开发窗口结束'),lease_until=NULL
                  FROM generation_batch b WHERE g.batch_id=b.id AND b.deadline<=clock_timestamp()
                  AND g.status IN ('queued','running','paused')""")
                item=live.claim(conn) if len(running)<concurrency else None
                row=claim(conn) if not item and len(running)<concurrency else None
            if item:
                running.add(asyncio.create_task(live_worker.run(client,cfg,item)))
            elif row:
                running.add(asyncio.create_task(run_session(client,cfg,row)))
            else:
                await asyncio.sleep(.25 if running else 1)
        for item in running:
            item.cancel()
        await asyncio.gather(*running,return_exceptions=True)


if __name__=="__main__":
    asyncio.run(main())
