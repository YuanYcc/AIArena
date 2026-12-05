"""使用实际 PostgreSQL，验证管理、远程任务、赛历和裁判接入。"""
import base64
import os
import secrets
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import conninfo,sql

from arena import admin,db,jobs,rules,scheduler
from arena.api import app

ORIGIN="http://testserver"
IMAGE="sha256:"+"a"*64


@pytest.fixture
def api_client(monkeypatch):
    target=os.getenv("ARENA_TEST_DB")
    if not target:
        pytest.skip("需设置 ARENA_TEST_DB")
    name="arena_test_"+secrets.token_hex(8)
    with psycopg.connect(target,autocommit=True) as primary:
        primary.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            monkeypatch.setenv("ARENA_DATABASE_URL",conninfo.make_conninfo(target,dbname=name))
            monkeypatch.setenv("ARENA_ADMIN_ORIGIN",ORIGIN)
            monkeypatch.setenv("ARENA_SEED_KEY","integration-seed")
            with TestClient(app) as client:
                password,node_key=secrets.token_urlsafe(32),secrets.token_urlsafe(32)
                otp="JBSWY3DPEHPK3PXP"
                with db.connect() as conn:
                    conn.execute("INSERT INTO admin_user(id,key_hash,totp_secret,enabled) VALUES (%s,%s,%s,true)",("ops",admin.key(password),otp))
                    conn.execute("INSERT INTO worker(id,token_hash) VALUES (%s,%s)",("compute",admin.key(node_key)))
                login={"id":"ops","key":password,"otp":admin.totp(otp)}
                assert client.post("/api/admin/login",json=login).status_code==403
                response=client.post("/api/admin/login",json=login,headers={"Origin":ORIGIN})
                assert response.status_code==200,response.text
                assert "HttpOnly" in response.headers["set-cookie"]
                yield client,{"X-Arena-Worker":"compute","Authorization":"Bearer "+node_key}
        finally:
            primary.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def call(client,action,data,reason="自动化验收"):
    request=client.post("/api/admin/preview",json={"action":action,"reason":reason,"data":data},headers={"Origin":ORIGIN})
    assert request.status_code==200,(action,request.text)
    preview=request.json()
    commit=client.post("/api/admin/commit/"+preview["id"],json={"confirm":"确认"},headers={"Origin":ORIGIN})
    assert commit.status_code==200,(action,commit.text)
    return commit.json()["after"]


def add_model(client,model):
    return call(client,"model.add",{"id":model,"name":model,"vendor":"vendor","family":model,
                                    "tier":"pro","version":"v1","service":"mock","provider_model":model})


def claim(client,headers,kind):
    response=client.post("/internal/v1/jobs/claim",json={"kinds":[kind],"image":IMAGE},headers=headers)
    assert response.status_code==200,response.text
    return response.json()["job"]


def result(client,headers,job,body):
    return client.post(f"/internal/v1/jobs/{job['id']}/result",json={"attempt":job["attempt"],**body},headers=headers)


def complete_build(client,head,name):
    submitted=call(client,"bot.submit",{"id":name,"source":"int main(){}"})
    job=claim(client,head,"build")
    assert job["target"]==submitted["id"]
    response=result(client,head,job,{"binary":base64.b64encode(b"\x7fELF mock").decode(),"image":IMAGE})
    assert response.status_code==200,response.text


def test_phase1_lease_recovery_idempotency_and_artifacts(api_client):
    client,head=api_client
    add_model(client,"a")
    call(client,"bot.submit",{"id":"a","source":"int main(){}"})
    first=claim(client,head,"build")
    sha=first["payload"]["hash"]
    path=f"/internal/v1/jobs/{first['id']}/blob/"
    assert client.get(path+sha,params={"attempt":first["attempt"]}).status_code==401
    assert client.get(path+"1"*64,params={"attempt":first["attempt"]},headers=head).status_code==403
    assert client.get(path+sha,params={"attempt":first["attempt"]},headers=head).text=="int main(){}"
    with db.connect() as conn:
        conn.execute("UPDATE job SET lease_until=clock_timestamp()-interval '1 second'")
    scheduler.tick()
    second=claim(client,head,"build")
    assert first["id"]==second["id"] and first["attempt"]+1==second["attempt"]
    assert result(client,head,first,{"image":IMAGE}).status_code==409
    body={"binary":base64.b64encode(b"\x7fELF test").decode(),"image":IMAGE}
    original=result(client,head,second,body)
    duplicate=result(client,head,second,body)
    assert original.status_code==200 and original.json()==duplicate.json()
    assert result(client,head,second,{"binary":None,"image":IMAGE}).status_code==409
    assert "arena_jobs" in client.get("/internal/v1/metrics",headers=head).text


def test_phase2_calendar_awards_qualifications_and_manual_locks(api_client):
    client,head=api_client
    created=call(client,"event.calendar",{"season":2027})
    assert len(created)==16 and sum(e["kind"]=="monthly" for e in created)==10
    assert sum(e["kind"]=="quarterly" for e in created)==4
    assert sum(e["kind"]=="major" for e in created)==2
    assert not call(client,"event.calendar",{"season":2027})
    config={**rules.DEFAULT,"approved":True,"seeds":1,"turns":4}
    assert config["quarter_multipliers"]==["1"]*3+["1.5"]*4+["2"]*8+[None]*9
    # 仅在测试库为未确认席位填固定样例数值。
    config["rank_points"]=config["rank_points"][:15]+[0]*9
    call(client,"rules.save",{"config":config})
    models=[f"m{i:02}" for i in range(24)]
    for i,m in enumerate(models,1):
        add_model(client,m)
        call(client,"seat.assign",{"season":2027,"position":i,"model_id":m,"protect":i==1})
        complete_build(client,head,m)
    major=next(e for e in created if e["kind"]=="major")
    initial=client.get("/api/events/"+major["id"]).json()["qualification"]
    assert initial=={"direct":models[:10],"qualifying":models[10:]}
    # 解锁前后，各榜只能影响尚未锁定的名单。
    call(client,"event.lock",{"id":major["id"]})
    scored=call(client,"score.adjust",{"entries":[{"model_id":models[-1],"scope":"half","season":2027,
                           "half":1,"mode":"set","amount":30}]})
    assert float(scored[0]["balance"])==30.0
    assert client.get("/api/events/"+major["id"]).json()["qualification"]==initial
    call(client,"event.unlock",{"id":major["id"]})
    assert client.get("/api/events/"+major["id"]).json()["qualification"]["direct"][0]==models[-1]
    call(client,"score.reverse",{"id":scored[0]["ledger"]["id"]})
    assert client.get("/api/events/"+major["id"]).json()["qualification"]==initial
    call(client,"event.lock",{"id":major["id"]})
    call(client,"event.start",{"id":major["id"]})
    detail=client.get("/api/events/"+major["id"]).json()
    assert detail["total"]==182 and detail["stages"][0]["name"]=="qualifying"
    assert len(detail["matches"])==50
    assert client.get("/api/events/"+major["id"]+"?offset=150").json()["total"]==182
    # 14 个资格组选手产生六名晋级，与 10 个直邀选手组成完整签表。
    for _ in range(5):
        while (job:=claim(client,head,"match")):
            body={"rounds":[["wait","wait"]]*4,"faults":[],"manifest_hash":db.sha(db.canonical(job["payload"]))}
            reply=result(client,head,job,body)
            assert reply.status_code==200,reply.text
        scheduler.tick()
    detail=client.get("/api/events/"+major["id"]).json()
    assert detail["event"]["status"]=="complete"
    qualifying,playoffs=detail["stages"]
    assert len(qualifying["ranking"])==14
    assert playoffs["entrants"]==models[:10]+qualifying["ranking"][:6]
    assert [r["count"] for r in playoffs["bracket"]]==[16,8,4,2]
    assert [len(r["pairs"]) for r in playoffs["bracket"]]==[8,4,2,1]
    assert playoffs["bracket"][-1]["pairs"][0]["winner"]==playoffs["ranking"][0]
    assert detail["total"]==212
    scheduler.tick()
    scheduler.tick()
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM score WHERE event_id=%s",(major["id"],)).fetchone()["n"]==24
    call(client,"model.upgrade",{"id":models[0],"version":"v2","season":2027,"half":1})
    call(client,"model.upgrade",{"id":models[0],"version":"v3","season":2027,"half":1,"waived":True})
    call(client,"model.release",{"id":models[1],"version":"v2","season":2027,
                                "activates_at":(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat()})
    scheduler.activate_releases()
    scheduler.activate_releases()
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM score WHERE delta=-80").fetchone()["n"]==2


def test_phase3_replays_raw_record_and_compensating_points(api_client):
    client,head=api_client
    for m in ("alpha","beta"):
        add_model(client,m)
        complete_build(client,head,m)
    call(client,"rules.save",{"config":{**rules.DEFAULT,"approved":True,"seeds":1,
                                       "turns":4,"score_kinds":["invitational"]}})
    event=call(client,"event.add",{"season":2028,"starts_at":"2028-01-01T12:00:00Z","name":"测试邀请赛",
                                  "kind":"invitational","options":{"entrants":["alpha","beta"]}})
    pending=client.post("/api/admin/preview",json={"action":"event.lock","reason":"检查变更冲突","data":{"id":event["id"]}},
                         headers={"Origin":ORIGIN}).json()
    call(client,"event.edit",{"id":event["id"],"name":"改期前名称"})
    assert client.post("/api/admin/commit/"+pending["id"],json={"confirm":"确认"},headers={"Origin":ORIGIN}).status_code==409
    call(client,"event.lock",{"id":event["id"]})
    call(client,"event.start",{"id":event["id"]})
    jobs_run=[]
    while (job:=claim(client,head,"match")):
        jobs_run.append(job)
        post=result(client,head,job,{"rounds":[["wait","wait"]]*4,"faults":[],
                                     "manifest_hash":db.sha(db.canonical(job["payload"]))})
        assert post.status_code==200,post.text
    scheduler.tick()
    assert len(jobs_run)==2 and jobs_run[0]["payload"]["seed"]==jobs_run[1]["payload"]["seed"]
    match=jobs_run[0]["target"]
    base=client.get(f"/api/matches/{match}/view").json()
    assert len(base["replay"]["rounds"])==4
    call(client,"event.unlock",{"id":event["id"]})
    call(client,"result.correct",{"id":match,"winner":1})
    after=client.get(f"/api/matches/{match}/view").json()
    assert after["replay"]==base["replay"] and after["winner"]==1 and after["result_revision"]
    with pytest.raises(psycopg.Error,match="immutable record"):
        with db.connect() as conn:
            conn.execute("UPDATE result SET winner=1 WHERE fixture_id=%s",(match,))
    left,right=[b["model"] for b in jobs_run[0]["payload"]["bots"]]
    winner=client.get(f"/api/models/{right}?season=2028").json()
    loser=client.get(f"/api/models/{left}?season=2028").json()
    assert winner["record"]=={"played":2,"wins":1,"draws":1,"losses":0}
    assert loser["record"]=={"played":2,"wins":0,"draws":1,"losses":1}
    highlighted=next(m for m in winner["recent"] if m["id"]==match)
    assert highlighted["opponent_id"]==left and highlighted["outcome"]=="win"


def test_admin_validation_rejects_invalid_input(api_client):
    client,_=api_client
    for payload in ({"action":"rules.save","data":{"config":{}},"reason":"invalid"},
                    {"action":"score.adjust","data":{"entries":["bad"]},"reason":"invalid"},
                    {"action":"event.add","data":{"name":"bad"},"reason":"invalid"}):
        assert client.post("/api/admin/preview",json=payload,headers={"Origin":ORIGIN}).status_code==422


@pytest.mark.asyncio
async def test_phase4_batch_claim_deadline_and_supplier_isolation(api_client):
    import httpx
    from arena import generation

    client,headers=api_client
    add_model(client,"unavailable")
    add_model(client,"working")
    call(client,"model.provider",{"id":"unavailable","service":"down","provider_model":"unavailable"})
    call(client,"cost.model_price",{"service":"mock","model":"working","input":"20","output":"100","source":"模拟报价"})
    batch=call(client,"generation.add",{"name":"同窗开发","minutes":60,"max_calls":1,"max_tokens":512,
                                  "models":["unavailable","working"],"instructions":"测试编译提交"})
    assert (datetime.fromisoformat(batch["deadline"])-datetime.fromisoformat(batch["opens_at"])).total_seconds()==3600
    with db.connect() as conn:
        first=generation.claim(conn)
        second=generation.claim(conn)
        assert first["model_id"]=="unavailable" and second["model_id"]=="working"
        assert generation.claim(conn) is None
    def handler(request):
        if request.url.host=="down.example":
            return httpx.Response(503,json={"error":"test"})
        return httpx.Response(200,json={"choices":[{"message":{"content":"int main(){}"}}],
                                        "usage":{"prompt_tokens":36,"completion_tokens":4}})
    configs={name:{"kind":"openai","key":"test-key","url":url}
             for name,url in (("down","https://down.example"),("mock","https://mock.example"))}
    from asyncio import create_task,sleep,gather
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as transport:
        tasks=[create_task(generation.run_session(transport,configs,row)) for row in (first,second)]
        for _ in range(60):
            if job:=claim(client,headers,"build"):
                break
            await sleep(.1)
        assert job and job["kind"]=="build"
        data={"binary":base64.b64encode(b"\x7fELF test").decode(),"image":IMAGE}
        assert result(client,headers,job,data).status_code==200
        await gather(*tasks)
    with db.connect() as conn:
        assert conn.execute("SELECT status FROM generation_run WHERE model_id='unavailable'").fetchone()["status"]=="failed"
        good=conn.execute("SELECT status,input_tokens,output_tokens FROM generation_run WHERE model_id='working'").fetchone()
        assert good=={"status":"complete","input_tokens":36,"output_tokens":4}
        assert conn.execute("SELECT count(*) AS n FROM generation_call").fetchone()["n"]==2
    call(client,"cost.rates",{"config":{"slot_hour":"1","services":{"mock":{"input":"20","output":"100"}}}})
    metrics=client.get("/api/admin/state").json()["cost"]
    assert any(x["service"]=="mock" and x["input"]==36 and x["usd"] for x in metrics["providers"])



def test_model_profile_exposes_only_public_data_and_admin_can_edit_bio(api_client):
    client,_=api_client
    add_model(client,"profile-one")
    call(client,"model.provider",{"id":"profile-one","service":"internal-gateway","provider_model":"not-for-public"})
    call(client,"seat.assign",{"season":2028,"position":7,"model_id":"profile-one"})
    call(client,"model.profile",{"id":"profile-one","bio":"擅长确定性搜索。"})
    response=client.get("/api/models/profile-one?season=2028")
    assert response.status_code==200,response.text
    page=response.json()
    assert page["model"]["bio"]=="擅长确定性搜索。"
    assert page["model"]["version"]=="v1"
    assert page["seat"]==7 and page["seasons"]==[2028]
    assert page["record"]=={"played":0,"wins":0,"draws":0,"losses":0}
    assert "internal-gateway" not in response.text and "not-for-public" not in response.text
    assert client.get("/api/models/unknown").status_code==404
    call(client,"model.profile",{"id":"profile-one"})
    assert client.get("/api/models/profile-one").json()["model"]["bio"]==""
