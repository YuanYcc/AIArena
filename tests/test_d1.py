"""D1 使用本地 PostgreSQL、模拟供应商与可信 C++ 样例，不发送付费请求。"""
import asyncio
import base64
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import os
import tempfile
from pathlib import Path

import pytest

from arena import db, live, live_worker, project, rules, sandbox, scheduler
from test_integration import IMAGE, ORIGIN, add_model, api_client, call, result
from test_live import take, trusted_bot


def preview(client, action, data):
    return client.post("/api/admin/preview", headers={"Origin": ORIGIN},
                       json={"action":action,"data":data,"reason":"D1 自动验收"})


def event_data(models, fmt="single_round", **dev):
    now=datetime.now(timezone.utc)
    return {"name":"四模型验收","test":True,"kind":"invitational","starts_at":now.isoformat(),
            "models":models,"game":"starfield-1","turns":4,"format":{"format":fmt},
            "development":{"opens_at":(now-timedelta(seconds=2)).isoformat(),"minutes":10,
                           "public":True,"build_parallel":1,"match_parallel":2,**dev}}


def lease(client,node,kind):
    response=client.post("/internal/v1/jobs/claim",headers=node,
                         json={"kinds":[kind],"image":IMAGE,"projects":True,"workflow":1})
    assert response.status_code==200,response.text
    return response.json()["job"]


async def play_local(binaries,payload):
    bots=[await asyncio.create_subprocess_exec(str(binary),stdin=asyncio.subprocess.PIPE,
          stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE) for binary in binaries]
    try:
        return await sandbox.run_pair(bots,payload,{})
    finally:
        await asyncio.gather(*(p.wait() for p in bots))


async def test_four_models_wizard_to_replay(api_client,trusted_bot,monkeypatch,tmp_path):
    client,node=api_client
    ids=[f"demo{i}" for i in range(4)]
    for ident in ids:
        add_model(client,ident)
    source=(trusted_bot.parent/"bot.cpp").read_text().replace('#include <string>','#include <string>\n#include "check.hpp"')
    source=source.replace('int main(){','int main(){ if(check()!=7) return 9;')
    files={"bot.cpp":source,"check.hpp":"int check();",
           "src/check.cpp":'#include "check.hpp"\nint check(){return 7;}'}

    @asynccontextmanager
    async def local_fixture_launcher(image,argv,building,file=None):
        assert image==IMAGE
        with tempfile.TemporaryDirectory(dir=tmp_path,prefix="trusted-") as output:
            mapped=[arg.replace("/entry/input",str(file)).replace("/tmp/bot",output+"/bot") for arg in argv] if building else [str(file)]
            proc=await asyncio.create_subprocess_exec(*mapped,stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
            try:
                yield proc
            finally:
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()
    monkeypatch.setattr(sandbox,"launch",local_fixture_launcher)
    cfg=event_data(ids,tools={"compile":False,"tests":False,"sdk":False,"files":False,"diagnostics":False},early_submit=True)
    created=call(client,"d1.create",cfg)
    assert preview(client,"event.lock",{"id":created["id"]}).status_code==409
    scene=call(client,"d1.start_development",{"id":created["id"]})
    assert scene["status"]=="DEVELOPING"
    assert preview(client,"d1.edit",{**cfg,"id":created["id"]}).status_code==409
    call(client,"live.pause",{"id":scene["id"]})
    assert take() is None
    call(client,"live.resume",{"id":scene["id"]})
    seen=[]
    all_started=asyncio.Event()

    async def provider(_,cfg,item,delta,tool):
        prompt=json.loads(item["prompt"])
        assert not {"files","check","rules"} & prompt.keys()
        seen.append(item["model_id"])
        if len(seen)==4:
            all_started.set()
        await asyncio.wait_for(all_started.wait(),3)
        await delta("本地模拟生成")
        return json.dumps({"files":files,"final":True}),40,30,None

    items=[take() for _ in ids]
    assert all(items)
    await asyncio.gather(*(live_worker.run(None,{"mock":{}},item,provider) for item in items))
    assert sorted(seen)==ids and take() is None
    with db.connect() as conn:
        assert len(list(conn.execute("SELECT id FROM live_revision WHERE build_id IS NULL")))==4
        assert all(x["error"]=="模型已提前提交终稿" for x in live.entries(conn,scene["id"]))
        for ident in ids:
            assert live.files(conn,scene["id"],ident)["files"]==files
    assert lease(client,node,"build") is None
    call(client,"live.freeze",{"id":scene["id"]})
    assert client.post("/internal/v1/jobs/claim",headers=node,json={"kinds":["build"],"image":IMAGE,
                       "projects":True}).json()["job"] is None
    for _ in ids:
        build=lease(client,node,"build")
        assert build["payload"]["tests"] and lease(client,node,"build") is None
        path=f"/internal/v1/jobs/{build['id']}/blob/{build['payload']['hash']}"
        blob=client.get(path,params={"attempt":build["attempt"]},headers=node)
        assert blob.status_code==200
        binary,diagnostic=await sandbox.compile_project(IMAGE,blob.content)
        assert binary and "四组动作" in diagnostic
        receipt=result(client,node,build,{"binary":base64.b64encode(binary).decode(),"checks_passed":True,
                                           "image":IMAGE,"diagnostic":diagnostic})
        assert receipt.status_code==200,receipt.text
    scheduler.tick()
    call(client,"live.start",{"id":scene["id"]})
    first=lease(client,node,"match")
    second=lease(client,node,"match")
    assert first and second and lease(client,node,"match") is None
    match_jobs=[first,second]
    while match_jobs:
        job=match_jobs.pop(0)
        stream_path=f"/api/live/matches/{job['target']}/stream?once=true"
        progress=client.post(f"/internal/v1/jobs/{job['id']}/progress",headers=node,
                         json={"attempt":job["attempt"],"rounds":[["wait","wait"]]})
        assert progress.status_code==200,progress.text
        assert '"kind":"frame"' in client.get(stream_path).text
        binaries=[]
        for bot in job["payload"]["bots"]:
            path=tmp_path/bot["binary_hash"]
            blob=client.get(f"/internal/v1/jobs/{job['id']}/blob/{path.name}",
                            params={"attempt":job["attempt"]},headers=node)
            assert blob.status_code==200 and db.sha(blob.content)==path.name
            if not path.exists():
                path.write_bytes(blob.content)
                path.chmod(0o500)
            binaries.append(path)
        report=await play_local(binaries,job["payload"])
        receipt=result(client,node,job,{"rounds":[f["actions"] for f in report["rounds"]],"faults":report["faults"],
                                "manifest_hash":db.sha(db.canonical(job["payload"]))})
        assert receipt.status_code==200,receipt.text
        view=client.get(f"/api/matches/{job['target']}/view").json()
        assert view["replay"]["final_hash"]==report["final_hash"]
        if pending:=lease(client,node,"match"):
            match_jobs.append(pending)
    scheduler.tick()
    scheduler.tick()
    with db.connect() as conn:
        assert live.session(conn,scene["id"])["status"]=="FINISHED"
        assert live.meter(conn,scene["id"])["calls"]==4
        assert conn.execute("SELECT count(*) AS n FROM fixture WHERE event_id=%s",(created["id"],)).fetchone()["n"]==6
        assert conn.execute("SELECT count(*) AS n FROM score WHERE event_id=%s",(created["id"],)).fetchone()["n"]==0
        assert len(conn.execute("SELECT state FROM stage WHERE event_id=%s",(created["id"],)).fetchone()["state"]["ranking"])==4


@pytest.mark.parametrize("fmt",["single_round","double_round","single_ko","double_ko","swiss","win_loss","groups","points","manual"])
def test_formats_against_real_queue_and_settlement(api_client,fmt):
    client,node=api_client
    ids=[f"seed{i}" for i in range(4)]
    for ident in ids:
        add_model(client,ident)
    req=event_data(ids,iterate=False)
    req["format"]={"format":fmt,"wins":2,"losses":2,"rounds":4,"advance":2,"eliminate":1,
                   "best_of":1,"advance_best_of":3,"elimination_best_of":5,
                   "promotion":"manual" if fmt in ("points","manual") else "auto"}
    event=call(client,"d1.create",req)
    scene=call(client,"d1.start_development",{"id":event["id"]})
    call(client,"live.freeze",{"id":scene["id"]})
    while job:=lease(client,node,"build"):
        build_result=result(client,node,job,{"binary":base64.b64encode(b"\x7fELF deterministic fixture").decode(),
                                            "checks_passed":True,"image":IMAGE})
        assert build_result.status_code==200,build_result.text
    scheduler.tick()
    call(client,"live.start",{"id":scene["id"]})
    count=0
    snapshots=[]
    for _ in range(12):
        while job:=lease(client,node,"match"):
            count+=1
            body={"rounds":[["east","wait"]]*4,"faults":[],
                  "manifest_hash":db.sha(db.canonical(job["payload"]))}
            submitted=result(client,node,job,body)
            assert submitted.status_code==200,submitted.text
        scheduler.tick()
        with db.connect() as conn:
            stage=conn.execute("SELECT * FROM stage WHERE event_id=%s",(event["id"],)).fetchone()
        snapshots.append(stage["state"])
        if stage["complete"] or stage["state"].get("awaiting_selection"):
            break
    if fmt in ("manual","points"):
        waiting=client.get("/api/admin/d1").json()["promotions"]
        entry=next(p for p in waiting if p["id"]==event["id"])
        assert preview(client,"d1.promote",{"id":event["id"],"models":[ids[0]]}).status_code==422
        call(client,"d1.promote",{"id":event["id"],"models":entry["ranking"][-2:]})
    with db.connect() as conn:
        stage=conn.execute("SELECT * FROM stage WHERE event_id=%s",(event["id"],)).fetchone()
        assert stage["complete"] and set(stage["state"]["ranking"])==set(ids)
        assert len(stage["state"]["advanced"])==2
        if fmt in ("manual","points"):
            assert stage["state"]["advanced"]==stage["state"]["ranking"][-2:]
            assert not set(stage["state"]["advanced"]) & set(stage["state"]["knocked_out"])
    if fmt in ("swiss","win_loss"):
        assert 2<=count and len(snapshots)<=4
        assert any(length>1 for snap in snapshots for length in snap["series"])
    if fmt in ("single_round","double_round","single_ko","double_ko","groups"):
        assert count=={"single_round":6,"double_round":12,"single_ko":3,"double_ko":6,"groups":3}[fmt] or (
            fmt=="double_ko" and count==7)


def test_approval_preserves_unused_ranks_and_requires_distinct_operator(api_client,monkeypatch):
    client,node=api_client
    original=client.get("/api/admin/state").json()["rules"]
    cfg=original["config"]
    cfg={**cfg,"league":{**cfg["league"],"seats":12,"direct":9,"play_in":3},"major_entrants":8,
         "major_direct":4,"major_qualifying":4,"major_rank_points":list(range(8,0,-1))}
    cfg["rank_points"][23]=12
    draft=call(client,"rule_draft.create",{"config":cfg})
    assert draft["status"]=="draft"
    call(client,"rule_draft.submit",{"id":draft["id"]})
    monkeypatch.setenv("ARENA_RULE_APPROVAL","dual")
    assert preview(client,"rule_draft.approve",{"id":draft["id"]}).status_code==403
    assert preview(client,"rules.save",{"config":cfg}).status_code==403
    from arena import admin
    with db.connect() as conn:
        admin.operation(conn,"rule_draft.approve",{"id":draft["id"]},"other-admin","独立审批")
    active=call(client,"rule_draft.activate",{"id":draft["id"]})
    version=active["active_version"]
    assert version>original["version"]
    config=client.get("/api/admin/state").json()["rules"]["config"]
    assert config["rank_points"][23]==12 and config["major_entrants"]==8
    copied=call(client,"rule_draft.restore",{"version":original["version"]})
    assert copied["status"]=="draft"
    assert client.get("/api/admin/state").json()["rules"]["version"]==version
    assert client.get("/api/admin/d1",headers={"Cookie":""}).status_code==401


def test_budget_failure_cancel_and_permission_validation(api_client):
    client,node=api_client
    ids=["modela","modelb"]
    for name in ids:
        add_model(client,name)
    denied=event_data(ids,tools={"internet":True})
    assert preview(client,"d1.create",denied).status_code==422
    event=call(client,"d1.create",event_data(ids,event_tokens=10))
    scene=call(client,"d1.start_development",{"id":event["id"]})
    assert take() is None
    with db.connect() as conn:
        assert all("预算不足" in x["error"] for x in live.entries(conn,scene["id"]))
    call(client,"event.cancel",{"id":event["id"]})
    with db.connect() as conn:
        assert live.session(conn,scene["id"])["status"]=="CANCELLED"
    assert take() is None


@pytest.mark.parametrize("quota",["CpuCfsQuota","CPUCfsQuota"])
async def test_gvisor_preflight_accepts_both_docker_schema_versions(monkeypatch,quota):
    @asynccontextmanager
    async def launch(*args):
        class Process:
            async def wait(self):
                return 0
        yield Process()

    async def docker(*args):
        if args[0]=="info":
            return 0,json.dumps({"CgroupVersion":"2","Runtimes":{"runsc":{"runtimeArgs":[]}},
                quota:True,"MemoryLimit":True,"SwapLimit":True,"PidsLimit":True}).encode(),b""
        return 0,IMAGE.encode(),b""
    monkeypatch.delenv("ARENA_WORKER_ID",raising=False)
    monkeypatch.setattr(sandbox,"docker",docker)
    monkeypatch.setattr(sandbox,"launch",launch)
    assert await sandbox.preflight()==IMAGE


async def test_provider_failure_isolated_from_other_model(api_client):
    client,_=api_client
    ids=["modela","modelb"]
    for name in ids:
        add_model(client,name)
    event=call(client,"d1.create",event_data(ids,iterate=False))
    scene=call(client,"d1.start_development",{"id":event["id"]})

    async def mock_provider(_,cfg,item,delta,tool):
        if item["model_id"]==ids[0]:
            from arena import codex_link
            raise codex_link.CodexError("quota")
        return json.dumps({"files":project.STARTER}),10,5,None

    items=[take(),take()]
    await asyncio.gather(*(live_worker.run(None,{"mock":{}},item,mock_provider) for item in items))
    with db.connect() as conn:
        records={row["id"]:row for row in live.entries(conn,scene["id"])}
        assert records[ids[0]]["state"]=="exhausted"
        assert records[ids[1]]["state"]=="checking"
        assert conn.execute("SELECT status FROM event WHERE id=%s",(event["id"],)).fetchone()["status"]=="draft"


@pytest.mark.parametrize("previous",[9,10,11,12])
def test_migration_keeps_data_rules_and_password(monkeypatch,previous):
    import secrets
    import psycopg
    from psycopg import conninfo,sql
    from psycopg.rows import dict_row
    from fastapi.testclient import TestClient

    from arena import admin
    from arena.api import app

    target=os.getenv("ARENA_TEST_DB")
    if not target:
        pytest.skip("需设置 ARENA_TEST_DB")
    name="arena_d1_migration_"+secrets.token_hex(6)
    password=secrets.token_urlsafe(16)
    with psycopg.connect(target,autocommit=True) as origin:
        origin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            url=conninfo.make_conninfo(target,dbname=name)
            monkeypatch.setenv("ARENA_DATABASE_URL",url)
            monkeypatch.setenv("ARENA_ADMIN_ORIGIN",ORIGIN)
            monkeypatch.setenv("ARENA_SEED_KEY","migration-test")
            with psycopg.connect(url,row_factory=dict_row) as conn:
                conn.execute("CREATE TABLE schema_migration(name text PRIMARY KEY)")
                folder=Path(__file__).resolve().parents[1]/"sql"
                for migration in sorted(folder.glob("*.sql")):
                    if int(migration.name[:3])>previous:
                        continue
                    conn.execute(migration.read_text())
                    conn.execute("INSERT INTO schema_migration VALUES (%s)",(migration.name,))
                assert conn.execute("SELECT count(*) AS n FROM schema_migration").fetchone()["n"]==previous
                admin.save_rules(conn,rules.DEFAULT,"bootstrap")
                admin.initialize_password_admin(conn,"AdminAA",password,"",totp_required=False)
                conn.execute("INSERT INTO model(id,name,vendor,family,tier,current_version) VALUES ('old','旧模型','测试','test','p','vold')")
                conn.execute("INSERT INTO model_version(id,model_id,label) VALUES ('vold','old','首次发布')")
                conn.execute("INSERT INTO seat(season,half,position,model_id) VALUES (2026,1,12,'old')")
                conn.execute("""INSERT INTO score(model_id,season,half,scope,delta,actor,reason)
                             VALUES ('old',2026,1,'half',31,'migration','迁移保留')""")
                db.audit(conn,"AdminAA","d1.migration_fixture","迁移前审计",None,{"test":True})
                if previous==10:
                    digest=db.store_blob(conn,db.canonical(project.STARTER))
                    conn.execute("""INSERT INTO event(id,season,name,kind,starts_at,status,options)
                        VALUES ('old-event',2026,'旧取消测试','special',clock_timestamp(),'cancelled','{"deleted":true}')""")
                    conn.execute("""INSERT INTO live_session(id,event_id,name,status,opens_at,deadline,policy,kit_hash,armed)
                        VALUES ('old-live','old-event','旧取消测试','DEVELOPING',clock_timestamp(),
                        clock_timestamp()+interval '1 hour','{}',%s,true)""",(digest,))
                    conn.execute("""INSERT INTO bot_build(id,model_id,version_id,source_hash)
                        VALUES ('old-build','old','vold',%s)""",(digest,))
                    conn.execute("""INSERT INTO live_entry(session_id,model_id,version_id,service,provider_model,
                        head,candidate_build) VALUES ('old-live','old','vold','mock','mock',%s,'old-build')""",(digest,))
                    conn.execute("INSERT INTO job(id,kind,target,payload) VALUES ('old-job','build','old-build','{}')")
                if previous==12:
                    digest=db.store_blob(conn,db.canonical(project.STARTER))
                    conn.execute("""INSERT INTO event(id,season,name,kind,starts_at)
                        VALUES ('retry-old-event',2026,'旧失败任务','special',clock_timestamp())""")
                    conn.execute("""INSERT INTO live_session(id,event_id,name,status,opens_at,deadline,policy,kit_hash,armed)
                        VALUES ('retry-old-live','retry-old-event','旧失败任务','DEVELOPING',clock_timestamp(),
                          clock_timestamp()+interval '1 hour','{"calls":4,"rates":{"mock":{"input":"2","output":"4"}}}',%s,true)""",(digest,))
                    conn.execute("""INSERT INTO live_entry(session_id,model_id,version_id,service,provider_model,head,
                          state,attempts,error) VALUES ('retry-old-live','old','vold','mock','mock-old',%s,'exhausted',4,'调用次数已达上限')""",(digest,))
                    conn.execute("""INSERT INTO live_call(id,session_id,model_id,number,status,reserved_tokens,deadline,
                          finished_at,input_tokens,output_tokens,dollars) VALUES
                          ('old-ok','retry-old-live','old',1,'completed',120,now()+interval '2 minute',now()+interval '1 minute',100,10,0),
                          ('old-fail','retry-old-live','old',4,'failed',120,now()+interval '2 minute',now()+interval '1 minute',0,0,0)""")
                    conn.execute("""INSERT INTO live_revision(session_id,model_id,source_hash)
                        VALUES ('retry-old-live','old',%s)""",(digest,))
                old_rule=rules.active(conn)
            with TestClient(app) as client:
                login=client.post("/api/admin/login",headers={"Origin":ORIGIN},json={"id":"AdminAA","key":password})
                assert login.status_code==200,login.text
                with db.connect() as conn:
                    db.migrate(conn)
                    assert conn.execute("SELECT count(*) AS n FROM schema_migration").fetchone()["n"]==13
                    assert rules.active(conn)==old_rule
                    assert conn.execute("SELECT position FROM seat WHERE model_id='old'").fetchone()["position"]==12
                    assert conn.execute("SELECT delta FROM score WHERE model_id='old'").fetchone()["delta"]==31
                    assert conn.execute("SELECT operation FROM audit WHERE operation='d1.migration_fixture'").fetchone()
                    if previous==10:
                        assert conn.execute("SELECT archived_at FROM event WHERE id='old-event'").fetchone()["archived_at"]
                        assert conn.execute("SELECT status FROM live_session WHERE id='old-live'").fetchone()["status"]=="CANCELLED"
                        assert conn.execute("SELECT state FROM job WHERE id='old-job'").fetchone()["state"]=="cancelled"
                    if previous==12:
                        row=conn.execute("SELECT attempts,successful_rounds,error FROM live_entry").fetchone()
                        assert row["attempts"]==4 and row["successful_rounds"]==1 and "可手动重试" in row["error"]
                        good=conn.execute("SELECT dollars,pricing,round_no,accepted FROM live_call WHERE id='old-ok'").fetchone()
                        assert good["dollars"]>0 and good["pricing"]["model"]=="mock-old" and good["round_no"]==1 and good["accepted"]
                        failed=conn.execute("SELECT dollars,round_no,accepted FROM live_call WHERE id='old-fail'").fetchone()
                        assert failed=={"dollars":0,"round_no":2,"accepted":False}
                assert client.get("/api/admin/d1").status_code==200
        finally:
            origin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


async def test_sandbox_pid_limits_and_network_flags(monkeypatch):
    captured=[]
    class Process:
        returncode=0
        async def wait(self):
            return 0

    async def start(*argv,**kwargs):
        captured.append(argv)
        return Process()

    monkeypatch.setattr(sandbox.asyncio,"create_subprocess_exec",start)
    for build in (True,False):
        async with sandbox.launch(IMAGE,["/usr/bin/true"],build):
            pass
    assert [args[args.index("--pids-limit")+1] for args in captured]==["128","64"]
    assert all(args[args.index("--network")+1]=="none" and "--read-only" in args for args in captured)
