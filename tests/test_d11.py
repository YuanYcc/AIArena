"""D1.1 赛事清理、归档和开发聚合，使用真实测试数据库及模拟供应商。"""
from datetime import datetime, timedelta, timezone
import json

import pytest

from arena import db, live, live_worker, project, scheduler
from test_d1 import event_data, lease, preview
from test_integration import add_model, api_client, call, result
from test_live import build_node, setup, take, trusted_bot


def make_test(client,name,ids,**development):
    data=event_data(ids,**development)
    data["name"]=name
    return call(client,"d1.create",data)


def ids_of(client,season,query=""):
    return [r["id"] for r in client.get(f"/api/admin/events?season={season}"+query).json()["items"]]


def test_delete_drafts_and_cancelled_with_confirmation(api_client):
    client,_=api_client
    models=["clear1","clear2"]
    for ident in models:
        add_model(client,ident)
    first=make_test(client,"可删除草稿",models)
    second=make_test(client,"先取消再删除",models)
    season=first["season"]
    call(client,"event.cancel",{"id":second["id"]})
    assert second["id"] in ids_of(client,season,"&status=cancelled")
    response=preview(client,"event.delete",{"ids":[first["id"],second["id"]]})
    assert response.status_code==200,response.text
    assert all(row["outcome"]=="deleted" for row in response.json()["after"]["items"])
    assert set(ids_of(client,season))>={first["id"],second["id"]}
    removed=call(client,"event.delete",{"ids":[first["id"],second["id"]]})
    assert len(removed["items"])==2
    assert client.get('/api/events/'+first["id"]).status_code==404
    assert client.get('/api/events/'+second["id"]).status_code==404
    assert ids_of(client,season)==[]
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM event").fetchone()["n"]==0
        assert conn.execute("SELECT count(*) AS n FROM event_deletion").fetchone()["n"]==2
        assert conn.execute("SELECT count(*) AS n FROM audit WHERE operation='event.delete'").fetchone()["n"]==1


def test_cancels_real_queue_and_detaches_running_bill(api_client):
    client,node=api_client
    ids=["pending1","pending2"]
    for ident in ids:
        add_model(client,ident)
    event=make_test(client,"构建与运行队列",ids)
    scene=call(client,"d1.start_development",{"id":event["id"]})
    submitted,inflight=take(),take()
    with db.connect() as conn:
        assert live.settle(conn,submitted,project.STARTER,inp=10,out=5,dollars="0.025",confirmed=True)
    call(client,"live.freeze",{"id":scene["id"]})
    build=lease(client,node,"build")
    assert build
    with db.connect() as conn:
        queue=conn.execute("SELECT count(*) AS n FROM job WHERE state='queued'").fetchone()["n"]
        assert queue>=1
    call(client,"event.cancel",{"id":event["id"]})
    assert not take() and lease(client,node,"build") is None
    with db.connect() as conn:
        assert not live.still_open(conn,inflight)
        assert conn.execute("SELECT count(*) AS n FROM job WHERE state='cancelled'").fetchone()["n"]==queue+1
    assert call(client,"event.delete",{"id":event["id"]})["items"][0]["outcome"]=="deleted"
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM job").fetchone()["n"]==0
        assert conn.execute("SELECT count(*) AS n FROM attempt_log").fetchone()["n"]==0
        assert conn.execute("SELECT count(*) AS n FROM bot_build").fetchone()["n"]==0
        assert conn.execute("SELECT count(*) AS n FROM live_session").fetchone()["n"]==0
        assert not live.settle(conn,inflight,project.STARTER,inp=12,out=8,dollars="0.031",confirmed=True)
        assert str(live.meter(conn)["reported"])=="0.056000"
        assert conn.execute("SELECT count(*) AS n FROM live_call WHERE session_id IS NULL AND deleted_event_id=%s",
                            (event["id"],)).fetchone()["n"]==2
    assert client.get('/api/admin/live/development/'+scene["id"]).status_code==404
    assert not client.get('/api/admin/live/development?group=history').json()["sessions"]


def test_archiving_scored_event_preserves_actual_results_and_ranking(api_client,trusted_bot):
    client,node=api_client
    event,ids,scene=setup(client,2,auto_start=True,uses_points=True)
    call(client,"live.arm",{"id":scene["id"]})
    call(client,"live.freeze",{"id":scene["id"]})
    build_node(client,node,trusted_bot.read_bytes())
    scheduler.tick()
    scheduler.tick()
    fixture_ids=[]
    while job:=lease(client,node,"match"):
        r=result(client,node,job,{"rounds":[["east","wait"]]*4,"faults":[],
                           "manifest_hash":db.sha(db.canonical(job["payload"]))})
        assert r.status_code==200,r.text
        fixture_ids.append(job["target"])
    assert len(fixture_ids)==2
    scheduler.tick()
    scheduler.tick()
    season=event["season"]
    rank=client.get(f"/api/overview?season={season}").json()["ranking"]
    assert any(float(x["points"])>0 for x in rank)
    assert call(client,"event.archive",{"ids":[event["id"]]})["items"][0]["outcome"]=="archived"
    assert event["id"] not in ids_of(client,season)
    assert event["id"] in ids_of(client,season,"&status=archived")
    assert client.get(f"/api/overview?season={season}").json()["ranking"]==rank
    assert client.get('/api/events/'+event["id"]).json()["total"]==2
    assert client.get('/api/matches/'+fixture_ids[0]+'/view').json()["replay"]
    assert not client.get('/api/admin/live/development?group=history').json()["sessions"]
    assert client.get('/api/admin/live/development?group=archived').json()["sessions"][0]["id"]==scene["id"]


def test_delete_terminated_official_result_becomes_archive(api_client,trusted_bot):
    client,node=api_client
    event,_,scene=setup(client,2,auto_start=True,uses_points=True)
    call(client,"live.arm",{"id":scene["id"]})
    call(client,"live.freeze",{"id":scene["id"]})
    build_node(client,node,trusted_bot.read_bytes())
    scheduler.tick()
    scheduler.tick()
    match=lease(client,node,"match")
    reply=result(client,node,match,{"rounds":[["east","wait"]]*4,"faults":[],
                 "manifest_hash":db.sha(db.canonical(match["payload"]))})
    assert reply.status_code==200,reply.text
    call(client,"event.terminate",{"id":event["id"]})
    removal=call(client,"event.delete",{"id":event["id"]})["items"][0]
    assert removal["outcome"]=="archived" and removal["reason"]=="已有正式赛果"
    assert client.get('/api/matches/'+match["target"]+'/view').json()["replay"]


def test_aggregate_queue_history_pagination_and_archive(api_client):
    client,_=api_client
    ids=[f"queue{i:02d}" for i in range(24)]
    for ident in ids:
        add_model(client,ident)
    scenes=[]
    for n in (12,24):
        event=make_test(client,f"聚合 {n} 模型",ids[:n],event_dollars="1")
        scenes.append(call(client,"d1.start_development",{"id":event["id"]}))
    response=client.get('/api/admin/live/development')
    assert response.status_code==200,response.text
    cards=response.json()["sessions"]
    assert len(cards)==2 and {r["total"] for r in cards}=={12,24}
    assert all(row["total"]==row["queued"] and row["budget"]=="1" for row in cards)
    assert all("models" not in row and "policy" not in row for row in cards)
    for scene in scenes:
        detail=client.get('/api/admin/live/development/'+scene["id"]).json()
        assert len(detail["models"]) in (12,24)
        call(client,"event.cancel",{"id":scene["event_id"]})
    with db.connect() as conn:
        for n in range(16):
            event=db.uid()
            conn.execute("INSERT INTO event(id,season,name,kind,starts_at,status) VALUES (%s,2026,%s,'special',clock_timestamp(),'cancelled')",
                         (event,f"批量历史 {n:02d}"))
            conn.execute("""INSERT INTO live_session(id,event_id,name,opens_at,deadline,status,policy,kit_hash)
                SELECT %s,%s,%s,clock_timestamp(),clock_timestamp()+interval '1 hour','CANCELLED','{}',kit_hash
                FROM live_session WHERE id=%s""",(db.uid(),event,f"批量历史 {n:02d}",scenes[0]["id"]))
    assert not client.get('/api/admin/live/development').json()["sessions"]
    base='/api/admin/live/development?group=history&status=CANCELLED&search=批量历史'
    first=client.get(base+"&page=1").json()
    second=client.get(base+"&page=2").json()
    assert first["total"]==second["total"]==16
    assert len(first["sessions"])==12 and len(second["sessions"])==4
    ids=[r["id"] for r in first["sessions"][:2]]
    assert len(call(client,"live.archive",{"ids":ids})["items"])==2
    assert client.get(base).json()["total"]==14
    archived=client.get('/api/admin/live/development?group=archived').json()["sessions"]
    assert {r["id"] for r in archived}==set(ids)


async def test_docs_allowlist_runtime_and_network_denial(api_client):
    client,_=api_client
    ids=["doc1","doc2"]
    for ident in ids:
        add_model(client,ident)
    for unsupported in ("internet","network_allowlist","web_search"):
        assert preview(client,"d1.create",event_data(ids,tools={unsupported:True})).status_code==422
    assert preview(client,"d1.create",event_data(ids,tools={"docs":True},documents=["/etc/passwd"])).status_code==422
    event=make_test(client,"白名单资料",ids,tools={"docs":True},documents=["map"])
    scene=call(client,"d1.start_development",{"id":event["id"]})
    task=take()
    found=[]
    async def fake(_,config,item,delta,tool):
        docs=json.loads(item["prompt"])["documents"]
        found.extend(doc["title"] for doc in docs)
        from arena.d11_docs import search
        assert search(docs,"/etc/passwd")==[]
        assert search(docs,"晶体")[0]["title"]=="星域争夺地图与计分"
        return json.dumps({"files":project.STARTER}),12,6,None
    await live_worker.run(None,{"mock":{}},task,fake)
    assert found==["星域争夺地图与计分"]
    assert client.get('/api/admin/live/development/'+scene["id"]).status_code==200


def test_completed_test_results_can_be_removed(api_client,trusted_bot):
    client,node=api_client
    ids=["testclear1","testclear2"]
    for ident in ids:
        add_model(client,ident)
    event=make_test(client,"已完成但无正式积分",ids,auto_start=True)
    scene=call(client,"d1.start_development",{"id":event["id"]})
    call(client,"live.freeze",{"id":scene["id"]})
    build_node(client,node,trusted_bot.read_bytes(),workflow=1)
    scheduler.tick()
    scheduler.tick()
    fixture=lease(client,node,"match")
    reply=result(client,node,fixture,{"rounds":[["east","wait"]]*4,"faults":[],
                 "manifest_hash":db.sha(db.canonical(fixture["payload"]))})
    assert reply.status_code==200,reply.text
    scheduler.tick()
    scheduler.tick()
    with db.connect() as conn:
        assert conn.execute("SELECT status FROM event WHERE id=%s",(event["id"],)).fetchone()["status"]=="complete"
    assert call(client,"event.delete",{"id":event["id"]})["items"][0]["outcome"]=="deleted"
    assert client.get('/api/matches/'+fixture["target"]+'/view').status_code==404
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM result").fetchone()["n"]==0
        assert conn.execute("SELECT count(*) AS n FROM live_frozen").fetchone()["n"]==0
