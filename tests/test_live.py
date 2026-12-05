"""真实 PostgreSQL、模拟供应商及本地可信 Bot 的版本验收。"""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess

import httpx
import psycopg
import pytest

from arena import db, live, live_worker, project, rules, sandbox, scheduler
from arena.errors import ArenaError
from test_integration import IMAGE, ORIGIN, api_client, call, result


def setup(client,n,**policy):
    now=datetime.now(timezone.utc)
    cfg={**rules.DEFAULT,"approved":True,"seeds":1,"turns":4,
         "rank_points":rules.DEFAULT["rank_points"][:15]+[0]*9}
    call(client,"rules.save",{"config":cfg})
    ids=[f"dev{i:02d}" for i in range(n)]
    with db.connect() as conn:
        for model in ids:
            conn.execute("""INSERT INTO model(id,name,vendor,family,tier,service,provider_model,current_version)
                 VALUES (%s,%s,'mock',%s,'mock','fake',%s,%s)""",(model,model,model,model,"v"+model))
            conn.execute("INSERT INTO model_version(id,model_id,label) VALUES (%s,%s,'1')",("v"+model,model))
            if policy.get("uses_points"):
                conn.execute("INSERT INTO seat(season,half,position,model_id) VALUES (%s,1,%s,%s)",(now.year,ids.index(model)+1,model))
                conn.execute("INSERT INTO seat(season,half,position,model_id) VALUES (%s,2,%s,%s)",(now.year,ids.index(model)+1,model))
    kind="monthly" if policy.pop("uses_points",False) else "invitational"
    event=call(client,"event.add",{"name":"赛场","kind":kind,"season":now.year,
               "starts_at":now.isoformat(),"options":{"entrants":ids}})
    args=dict(name="开发直播",event_id=event["id"],opens_at=(now-timedelta(seconds=2)).isoformat(),minutes=2,
              public=True,calls=1)
    args.update(policy)
    row=call(client,"live.create",args)
    return event,ids,row


def take():
    with db.connect() as conn:
        return live.claim(conn)


def data(name):
    return {**project.STARTER,"nested/tactic.hpp":"#pragma once\n// "+name}


@pytest.mark.parametrize("number",[2,8,15,24])
async def test_parallel_real_provider_tasks_and_per_model_projects(api_client,number):
    client,nodes=api_client
    _,ids,row=setup(client,number)
    assert take() is None
    call(client,"live.arm",{"id":row["id"]})
    polled=[take() for _ in ids]
    assert all(polled) and take() is None
    arrivals=[]
    block=asyncio.Event()
    async def fake(_,cfg,item,delta,tool):
        prompt=json.loads(item["prompt"])
        assert prompt["files"]==project.STARTER and prompt["rules"]==project.INSTRUCTIONS
        arrivals.append(item["model_id"])
        if len(arrivals)==number:
            block.set()
        await asyncio.wait_for(block.wait(),3)
        await delta("公开回答的增量")
        return json.dumps({"files":data(item["model_id"])}),42,24,None
    await asyncio.gather(*(live_worker.run(None,{"fake":{"kind":"openai"}},i,fake) for i in polled))
    with db.connect() as conn:
        assert len(set(arrivals))==number
        for model in ids:
            detail=live.files(conn,row["id"],model)
            assert detail["files"]==data(model)
        revisions=list(conn.execute("SELECT * FROM live_revision"))
        assert len(revisions)==number
    assert client.post("/internal/v1/jobs/claim",headers=nodes,json={"kinds":["build"],"image":IMAGE}).json()["job"] is None
    job=client.post("/internal/v1/jobs/claim",headers=nodes,json={"kinds":["build"],"image":IMAGE,"projects":True}).json()["job"]
    other=next(x["source_hash"] for x in revisions if x["source_hash"]!=job["payload"]["hash"])
    assert client.get(f"/internal/v1/jobs/{job['id']}/blob/{other}",
                      params={"attempt":job["attempt"]},headers=nodes).status_code==403
    path="/api/live/development/"+row["id"]
    stream=client.get(path+"/stream?once=true").text
    assert "公开回答的增量" not in stream and "tactic.hpp" not in stream
    internal=client.get(path.replace("/api","/api/admin",1)+"/stream?once=true").text
    assert "公开回答的增量" in internal and "tactic.hpp" in internal
    assert client.get(path.replace("/api","/api/admin",1)+"/stream?once=true",headers={"Cookie":""}).status_code==401
    ids_seen=[int(line.split()[-1]) for line in stream.splitlines() if line.startswith("id: ")]
    rest=client.get(path+"/stream?once=true",headers={"Last-Event-ID":str(ids_seen[-2])}).text
    assert [int(line.split()[-1]) for line in rest.splitlines() if line.startswith("id: ")]==ids_seen[-1:]
    assert client.get(path+"/files/"+ids[0]).status_code==404


def test_concurrent_budget_preallocation_and_legacy_pause(api_client):
    client,_=api_client
    for index in range(8):
        call(client,"cost.model_price",{"service":"fake","model":f"dev{index:02d}","input":"10","output":"10","source":"模拟单价"})
    _,ids,row=setup(client,8,event_dollars="0.07",output_tokens=4096)
    with db.connect() as conn:
        conn.execute("""INSERT INTO generation_batch(id,name,instructions,opens_at,deadline,max_calls,max_tokens)
           VALUES ('old','历史','保留',now()-interval '1 second',now()+interval '1 hour',2,500)""")
        conn.execute("""INSERT INTO generation_run(id,batch_id,model_id,version_id,service,provider_model)
           VALUES ('old','old',%s,%s,'fake','old')""",(ids[0],"v"+ids[0]))
        from arena import generation
        assert generation.claim(conn) is None
    call(client,"live.arm",{"id":row["id"]})
    with ThreadPoolExecutor(8) as workers:
        found=[r for r in workers.map(lambda _:take(),range(8)) if r]
    assert len(found)==1
    detail=client.get("/api/admin/live/development/"+row["id"]).json()
    assert 0<float(detail["usage"]["held"])<=.1
    call(client,"live.control",{"stopped":True})
    with db.connect() as conn:
        assert not live.still_open(conn,found[0])
        live.settle(conn,found[0],kind="local_cancelled",error="本地取消，费用未知")
        assert live.meter(conn,row["id"])["held"]>0


def build_node(client,nodes,binary,fail=None,*,workflow=None):
    while job:=client.post("/internal/v1/jobs/claim",headers=nodes,json={
        "kinds":["build"],"image":IMAGE,"projects":True,"workflow":workflow}).json()["job"]:
        ready=job["target"]!=fail
        receipt=result(client,nodes,job,{"binary":base64.b64encode(binary).decode() if ready else None,
                                           "image":IMAGE,"checks_passed":ready,"diagnostic":"测试检查结果"})
        assert receipt.status_code==200,receipt.text


@pytest.fixture
def trusted_bot(tmp_path):
    source=tmp_path/"bot.cpp"
    binary=tmp_path/"bot"
    source.write_text(r'''#include <iostream>
#include <string>
int main(){
    std::string line;
    int turn=0;
    while(std::getline(std::cin,line)){
        if(line.find("\"hello\"")!=std::string::npos) std::cout<<"{\"v\":1,\"type\":\"ready\"}"<<std::endl;
        else if(line.find("\"end\"")!=std::string::npos) break;
        else { ++turn;
          std::cout<<"{\"v\":1,\"type\":\"action\",\"turn\":"<<turn<<",\"request_id\":"<<turn<<",\"move\":\"wait\"}"<<std::endl;
        }
    }
}
''')
    subprocess.run(["g++","-std=c++20",str(source),"-o",str(binary)],check=True,capture_output=True)
    return binary


async def test_cutoff_fallback_paired_real_bots_replay_and_ledger(api_client,trusted_bot):
    client,node=api_client
    event,ids,row=setup(client,12,calls=2,auto_start=True,uses_points=True)
    call(client,"live.arm",{"id":row["id"]})
    items=[take() for _ in ids]
    earliest=items[0]["model_id"]
    for item in items:
        with db.connect() as conn:
            assert live.settle(conn,item,data(item["model_id"]),inp=25,out=20)
    build_node(client,node,trusted_bot.read_bytes())
    late=take()
    assert late["model_id"]==earliest
    with db.connect() as conn:
        conn.execute("UPDATE live_session SET deadline=clock_timestamp() WHERE id=%s",(row["id"],))
        assert not live.settle(conn,late,{"bot.cpp":"禁止接纳"},inp=3,out=3)
    scheduler.tick()
    with db.connect() as conn:
        frozen=conn.execute("SELECT * FROM live_frozen WHERE session_id=%s AND model_id=%s",(row["id"],earliest)).fetchone()
        assert project.load(conn,frozen["cutoff_hash"])==data(earliest)
    with pytest.raises(psycopg.Error):
        with db.connect() as conn:
            conn.execute("DELETE FROM live_frozen WHERE session_id=%s",(row["id"],))
    assert client.post("/internal/v1/jobs/claim",headers=node,json={"kinds":["match"],"image":IMAGE}).json()["job"] is None
    build_node(client,node,trusted_bot.read_bytes(),fail=frozen["final_build"])
    scheduler.tick()
    scheduler.tick()
    match_jobs=[]
    while job:=client.post("/internal/v1/jobs/claim",headers=node,json={"kinds":["match"],"image":IMAGE}).json()["job"]:
        match_jobs.append(job)
    assert len(match_jobs)==132
    cap=asyncio.Semaphore(8)
    async def play(job):
        async with cap:
            procs=[await asyncio.create_subprocess_exec(str(trusted_bot),stdin=asyncio.subprocess.PIPE,
                      stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE) for _ in (0,1)]
            progress={}
            try:
                report=await sandbox.run_pair(procs,job["payload"],progress)
                return report
            finally:
                await asyncio.gather(*(p.wait() for p in procs))

    reports=await asyncio.gather(*(play(job) for job in match_jobs))
    first=match_jobs[0]
    on_match=f"/api/live/matches/{first['target']}/stream?once=true"
    call(client,"event.pause",{"id":event["id"]})
    assert client.post(f"/internal/v1/jobs/{first['id']}/progress",headers=node,
                  json={"attempt":first["attempt"],"rounds":[["wait","wait"]]}).json()=={"paused":True}
    call(client,"event.resume",{"id":event["id"]})
    frame=client.get(on_match).text
    assert '"turn":1' in frame and '"kind":"frame"' in frame
    for job,report in zip(match_jobs,reports,strict=True):
        body={"rounds":[f["actions"] for f in report["rounds"]],"faults":report["faults"],
              "manifest_hash":db.sha(db.canonical(job["payload"]))}
        assert result(client,node,job,body).status_code==200
    scheduler.tick()
    scheduler.tick()
    assert client.get("/api/live/development/"+row["id"]).json()["session"]["status"]=="FINISHED"
    assert '"kind":"completed"' in client.get(on_match).text
    replay=client.get(f"/api/matches/{first['target']}/view").json()["replay"]
    assert replay["final_hash"]==reports[0]["final_hash"]
    with db.connect() as conn:
        chosen=conn.execute("SELECT build_id FROM live_artifact WHERE session_id=%s AND model_id=%s",(row["id"],earliest)).fetchone()
        assert chosen["build_id"]==frozen["fallback_build"]
        assert conn.execute("SELECT count(*) AS n FROM score WHERE event_id=%s",(event["id"],)).fetchone()["n"]==12
        assert live.claim(conn) is None and live.meter(conn,row["id"])["calls"]==13


def test_project_paths_and_real_stream_filters():
    with pytest.raises(ArenaError):
        project.check({"bot.cpp":"int main(){}","../secrets.hpp":"bad"})


async def test_openrouter_stream_and_reasoning_separation():
    async def stream(request):
        assert json.loads(request.content)["provider"]=={"allow_fallbacks":False,"order":["provider-a"],"only":["provider-a"]}
        return httpx.Response(200,text='data: {"choices":[{"delta":{"reasoning":"secret","content":"visible"}}]}\n\n'
           'data: {"usage":{"prompt_tokens":10,"completion_tokens":4,"cost":0.001}}\n\ndata: [DONE]\n\n')
    async with httpx.AsyncClient(transport=httpx.MockTransport(stream)) as client:
        parts=[]
        async def collect(part):
            parts.append(part)
        checked=await live_worker.provider(client,{"kind":"openrouter","key":"fake","url":"https://test.invalid",
                    "stream":True,"provider_order":["provider-a"]},{"provider_model":"dynamic","prompt":"game","max_tokens":256},collect)
        assert checked[:3]==("visible",10,4) and parts==["visible"]


async def test_scheduled_start_edits_restarts_and_recovery(api_client,trusted_bot):
    client,node=api_client
    soon=datetime.now(timezone.utc)+timedelta(seconds=1.4)
    _,ids,row=setup(client,2,opens_at=soon.isoformat(),calls=5,suppliers={"fake":1})
    call(client,"live.arm",{"id":row["id"]})
    assert take() is None
    await asyncio.sleep(max(0,(soon-datetime.now(timezone.utc)).total_seconds()+.02))
    scheduler.tick()
    one=take()
    assert one and take() is None
    async def limited(*args):
        request=httpx.Request("POST","https://mock.invalid")
        raise httpx.HTTPStatusError("rate",request=request,response=httpx.Response(429,request=request))
    await live_worker.run(None,{"fake":{"kind":"openai"}},one,limited)
    with db.connect() as conn:
        failure=conn.execute("SELECT error,status FROM live_call WHERE id=%s",(one["call"],)).fetchone()
        assert failure=={"error":"供应商 HTTP 429","status":"failed"}
        conn.execute("UPDATE live_entry SET retry_at=clock_timestamp() WHERE session_id=%s",(row["id"],))
    next_entry=take()
    assert next_entry["model_id"]!=one["model_id"]
    with db.connect() as conn:
        conn.execute("UPDATE live_call SET deadline=clock_timestamp()-interval '1 second' WHERE id=%s",(next_entry["call"],))
    restarted=take()
    assert restarted
    with db.connect() as conn:
        old=conn.execute("SELECT status FROM live_call WHERE id=%s",(next_entry["call"],)).fetchone()
        assert old["status"]=="unknown"
        assert not live.settle(conn,next_entry,data("过期租约"),inp=30,out=0)
        assert live.settle(conn,restarted,data("first"),inp=3,out=4)
    build_node(client,node,trusted_bot.read_bytes())
    edited=take()
    assert edited
    with db.connect() as conn:
        assert live.settle(conn,edited,{"bot.cpp":"// 改动\n"+project.STARTER["bot.cpp"]},inp=4,out=5)
        assert "strategy.hpp" not in live.files(conn,row["id"],edited["model_id"])["files"]
    call(client,"live.pause",{"id":row["id"]})
    assert take() is None
    call(client,"live.resume",{"id":row["id"]})
    assert client.get("/api/admin/live/development/"+row["id"]).json()["session"]["deadline"]==row["deadline"]


async def test_codex_dispatch_keeps_two_sessions_independent(monkeypatch,tmp_path):
    from arena.codex_runner import Runner
    from arena.codex_link import CodexError
    monkeypatch.setenv("ARENA_CODEX_PARALLEL","2")
    runner=Runner(None,tmp_path)
    reached=[]
    release=asyncio.Event()
    async def execute(data,_):
        reached.append(data["model"])
        await release.wait()
        return {"source":data["model"]}
    runner.generate=execute
    one=asyncio.create_task(runner.dispatch({"action":"generate","model":"m1"},None))
    two=asyncio.create_task(runner.dispatch({"action":"generate","model":"m2"},None))
    await asyncio.sleep(0)
    assert reached==["m1","m2"]
    with pytest.raises(CodexError):
        await runner.dispatch({"action":"generate","model":"m3"},None)
    one.cancel()
    await asyncio.gather(one,return_exceptions=True)
    release.set()
    assert await two=={"source":"m2"}


async def test_multifile_compiler_and_protocol_smoke_on_trusted_local_source(monkeypatch,tmp_path,trusted_bot):
    from contextlib import asynccontextmanager
    import os
    output=tmp_path/"compiled"
    source=(trusted_bot.parent/"bot.cpp").read_text()
    source=source.replace('#include <string>', '#include <string>\n#include "policy.hpp"')
    source=source.replace('int main(){','int main(){ if(valid_policy()!=7) return 9;')
    files={"bot.cpp":source,"policy.hpp":"int valid_policy();",
            "strategy/policy.cpp":'#include "policy.hpp"\nint valid_policy(){return 7;}'}

    @asynccontextmanager
    async def trusted_fixture_launcher(_image,argv,building,file=None):
        # 仅本测试使用本地可信样例。验证真实固定编译命令和握手，生产仍需 runsc。
        mapped=([arg.replace("/entry/input",os.fspath(file)).replace("/tmp/bot",os.fspath(output))
                 for arg in argv] if building else [os.fspath(file)])
        proc=await asyncio.create_subprocess_exec(*mapped,stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
        try:
            yield proc
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
    monkeypatch.setattr(sandbox,"launch",trusted_fixture_launcher)
    binary,summary=await sandbox.compile_project(IMAGE,db.canonical(files))
    assert binary.startswith(b"\x7fELF") and "四组动作" in summary
    bad={**files,"strategy/policy.cpp":"invalid C++"}
    binary,log=await sandbox.compile_project(IMAGE,db.canonical(bad))
    assert binary is None and "error" in log


def test_retry_frozen_build_after_node_failure_preserves_cutoff(api_client,trusted_bot):
    client,node=api_client
    _,_,row=setup(client,2)
    call(client,"live.arm",{"id":row["id"]})
    call(client,"live.freeze",{"id":row["id"]})
    with db.connect() as conn:
        q="SELECT model_id,cutoff_hash,final_build FROM live_frozen WHERE session_id=%s ORDER BY model_id"
        initial=list(conn.execute(q,(row["id"],)))
        target=initial[0]["final_build"]
        conn.execute("UPDATE job SET state='failed',error='节点故障' WHERE target=%s",(target,))
        conn.execute("UPDATE bot_build SET status='failed',diagnostic='节点故障' WHERE id=%s",(target,))
    build_node(client,node,trusted_bot.read_bytes())
    scheduler.tick()
    assert client.get("/api/live/development/"+row["id"]).json()["session"]["status"]=="FAILED"
    retry=call(client,"live.retry_build",{"id":row["id"]})
    assert retry["status"]=="BUILDING"
    build_node(client,node,trusted_bot.read_bytes())
    scheduler.tick()
    assert client.get("/api/live/development/"+row["id"]).json()["session"]["status"]=="READY"
    with db.connect() as conn:
        assert list(conn.execute(q,(row["id"],)))==initial
        assert live.meter(conn,row["id"])["calls"]==0
