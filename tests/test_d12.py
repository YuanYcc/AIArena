"""D1.2 多人裁判、固定局数和混合阶段的实际队列验收，不使用付费模型。"""
import asyncio
import json

from arena import d12, db, game_multi, live, live_worker, project, sandbox, scheduler, rules
from test_d1 import event_data, preview
from test_integration import IMAGE, ORIGIN, add_model, api_client, call, result
from test_live import build_node, take, trusted_bot


def claim(client,node,kind="match",workflow=2,slots=None):
    response=client.post("/internal/v1/jobs/claim",headers=node,json={"kinds":[kind],"image":IMAGE,
                         "projects":True,"workflow":workflow,"bot_slots":slots})
    assert response.status_code==200,response.text
    return response.json()["job"]


def create(client,ids,stages,*,confirmed=False,official=False,seed="88921"):
    payload=event_data(ids,auto_start=True,match_parallel=24)
    if official:
        cfg={**rules.DEFAULT,"approved":True,"turns":4,"rank_points":rules.DEFAULT["rank_points"][:15]+[0]*9}
        call(client,"rules.save",{"config":cfg})
        payload.update(test=False,kind="monthly")
        from datetime import datetime
        year=datetime.fromisoformat(payload["starts_at"]).year
        with db.connect() as conn:
            for n,model in enumerate(ids,1):
                for half in (1,2):
                    conn.execute("INSERT INTO seat(season,half,position,model_id) VALUES (%s,%s,%s,%s)",(year,half,n,model))
    payload["stage_plan"]={"seed":seed,"confirmed":confirmed,"stages":stages}
    return call(client,"d1.create",payload)


def submit(client,node,job,rounds,faults=None):
    body={"rounds":rounds,"faults":faults or [],"manifest_hash":db.sha(db.canonical(job["payload"]))}
    response=result(client,node,job,body)
    assert response.status_code==200,response.text
    return response.json()


def prepare(client,node,event,trusted_bot):
    scene=call(client,"d1.start_development",{"id":event["id"]})
    call(client,"live.freeze",{"id":scene["id"]})
    build_node(client,node,trusted_bot.read_bytes(),workflow=2)
    scheduler.tick()
    scheduler.tick()
    return scene


async def run_bots(binary,job):
    count=len(job["payload"]["bots"])
    procs=await asyncio.gather(*(asyncio.create_subprocess_exec(str(binary),stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE) for _ in range(count)))
    try:
        return await sandbox.run_group(procs,job["payload"],{})
    finally:
        await asyncio.gather(*(p.wait() for p in procs))


async def test_fixed_108_real_bot_matches_and_mixed_three_stage_settlement(api_client,trusted_bot):
    client,node=api_client
    ids=["multi0","multi1","multi2","multi3"]
    for name in ids:
        add_model(client,name)
    lineup=[{"name":"北队","members":ids[:2]},{"name":"南队","members":ids[2:]}]
    plan=[{"title":"双人循环","series":{"games":18},"advance":4},
          {"title":"四人混战","mode":"ffa","entry":"previous","series":{"games":5},"advance":4},
          {"title":"手动双人队伍","mode":"team","teams":lineup,"series":{"games":3},"weight":3}]
    event=create(client,ids,plan,official=True)
    scene=call(client,"d1.start_development",{"id":event["id"]})
    task=take()
    seen=[]
    async def fake(_,cfg,item,delta,tool):
        bundle=json.loads(item["prompt"])
        seen.extend(bundle["stages"])
        return json.dumps({"files":project.STARTER}),30,20,None
    await live_worker.run(None,{"mock":{}},task,fake)
    assert seen[2]["team"] in ("北队","南队") and len(seen[2]["teammates"])==1
    call(client,"live.freeze",{"id":scene["id"]})
    build_node(client,node,trusted_bot.read_bytes(),workflow=2)
    scheduler.tick()
    scheduler.tick()
    assert claim(client,node,workflow=1) is None
    counts=[]
    sample=None
    for expected in (108,5,3):
        total=0
        while True:
            pending=[]
            for _ in range(12):
                if job:=claim(client,node):
                    pending.append(job)
            if not pending:
                break
            outputs=await asyncio.gather(*(run_bots(trusted_bot,j) for j in pending))
            for job,output in zip(pending,outputs,strict=True):
                rounds=[r["actions"] for r in output["rounds"]]
                if expected==5 and sample is None:
                    progress=client.post(f"/internal/v1/jobs/{job['id']}/progress",headers=node,
                          json={"attempt":job["attempt"],"rounds":rounds[:1],"faults":output["faults"]})
                    assert progress.status_code==200,progress.text
                    assert '"kind":"frame"' in client.get('/api/live/matches/'+job["target"]+'/stream?once=true').text
                    assert len(client.get('/api/matches/'+job["target"]+'/view').json()["progress"]["positions"])==4
                    sample=job["target"]
                submit(client,node,job,rounds,output["faults"])
                if expected==3:
                    assert len(output["standings"])==2 and all(len(t["members"])==2 for t in output["standings"])
                total+=1
        counts.append(total)
        scheduler.tick()
    scheduler.tick()
    assert counts==[108,5,3]
    assert take() is None
    detail=client.get('/api/events/'+event["id"]).json()
    assert detail["event"]["status"]=="complete" and detail["total"]==116
    assert len(detail["matches"])==50 and len(client.get('/api/events/'+event["id"]+'?offset=100').json()["matches"])==16
    phase=detail["phase"]
    assert phase["mode"]=="team" and phase["total"]==3
    assert len(detail["final_ranking"])==4
    assert client.get('/api/events/'+event["id"]+'?phase=d12-01').json()["phase"]["completed"]==108
    assert len([r for r in phase["statistics"] if r["kind"]=="team"])==2
    assert {s["name"] for s in phase["sides"]}=={"北队","南队"}
    replay=client.get('/api/matches/'+sample+'/view').json()
    assert replay["game"]==game_multi.VERSION and len(replay["replay"]["rounds"][0]["state"]["positions"])==4
    assert client.get('/api/models/'+ids[0]).json()["record"]["played"]==62
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM score WHERE event_id=%s",(event["id"],)).fetchone()["n"]==4
        assert live.meter(conn,scene["id"])["calls"]==1
        assert conn.execute("""SELECT count(DISTINCT bot->>'build') AS n FROM fixture f
           CROSS JOIN LATERAL jsonb_array_elements(f.manifest->'bots') bot WHERE event_id=%s""",
           (event["id"],)).fetchone()["n"]==4


def test_even_bo_early_finish_and_paired_seeds(api_client,trusted_bot):
    client,node=api_client
    for m in ("boa","bob"):
        add_model(client,m)
    e=create(client,["boa","bob"],[{"series":{"mode":"bo","games":6,"wins":4}}])
    prepare(client,node,e,trusted_bot)
    manifests=[]
    for _ in range(4):
        job=claim(client,node)
        assert job and claim(client,node) is None
        manifests.append(job["payload"])
        lose=next(i for i,b in enumerate(job["payload"]["bots"]) if b["model"]=="bob")
        submit(client,node,job,[],[[0,lose,"protocol"]])
        scheduler.tick()
    assert claim(client,node) is None
    assert manifests[0]["seed"]==manifests[1]["seed"] and manifests[2]["seed"]!=manifests[1]["seed"]
    assert manifests[0]["bots"]==list(reversed(manifests[1]["bots"]))
    p=client.get('/api/events/'+e["id"]).json()["phase"]
    assert p["total"]==p["completed"]==4
    assert next(r for r in p["statistics"] if r["entity"]=="boa")["wins"]==4


def test_large_estimate_confirmation_batch_and_node_capacity(api_client,trusted_bot):
    client,node=api_client
    ids=[f"fa{i:02d}" for i in range(12)]
    for m in ids:
        add_model(client,m)
    stages=[{"mode":"ffa","series":{"games":1000},"group_size":0}]
    request=event_data(ids)
    request["stage_plan"]={"stages":stages,"seed":"21"}
    assert preview(client,"d1.create",request).status_code==422
    check=client.post("/api/admin/d12/estimate",json=request,headers={"Origin":ORIGIN})
    assert check.status_code==200,check.text
    assert check.json()["matches"]==1000 and check.json()["confirm"]
    evt=create(client,ids,stages,confirmed=True,seed=None)
    prepare(client,node,evt,trusted_bot)
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM fixture WHERE event_id=%s",(evt["id"],)).fetchone()["n"]==d12.BATCH
        root=conn.execute("SELECT snapshot->>'d12_seed' AS seed FROM event WHERE id=%s",(evt["id"],)).fetchone()["seed"]
        assert 0<=int(root)<2**64
    assert claim(client,node,slots=11) is None
    j=claim(client,node,slots=12)
    manifest=j["payload"]
    assert manifest["seed"]==d12.seed(root,0,0,0,0)
    assert len(game_multi.initial(manifest)["positions"])==12
    frames=[["wait"]*12]*manifest["turns"]
    assert game_multi.replay(manifest,frames,[])==game_multi.replay(manifest,frames,[])
    submit(client,node,j,frames)
    scheduler.tick()
    p=client.get('/api/events/'+evt["id"]).json()["phase"]
    assert p["total"]==1000 and p["completed"]==1 and p["unissued"]>0
    assert all(float(r["draw_rate"])==1 for r in p["statistics"])
    call(client,"event.pause",{"id":evt["id"]})
    assert claim(client,node) is None
    call(client,"event.resume",{"id":evt["id"]})
    assert claim(client,node)
    bad=event_data(ids[:4])
    bad["stage_plan"]={"stages":[{"mode":"team","teams":[{"name":"甲","members":ids[:2]},
                                                                {"name":"乙","members":ids[1:3]}]}]}
    assert preview(client,"d1.create",bad).status_code==422


def test_shared_collision_and_controlled_team_observation():
    bots=[{"model":str(i)} for i in range(4)]
    manifest={"bots":bots,"seed":"11",
              "sides":[{"id":"n","members":["0","1"]},{"id":"s","members":["2","3"]}]}
    board=game_multi.initial(manifest)
    board["positions"]=((2,2),(4,2),(3,3),(9,9))
    board["crystals"]={(3,2):3,(9,10):4}
    game_multi.advance(board,["east","west","north","south"])
    assert board["positions"]==((2,2),(4,2),(3,3),(9,10))
    assert board["scores"]==[0,0,0,4]
    obs=game_multi.observe(board,0)
    assert obs["teammates"]==[1] and obs["team_scores"]==[0,4]


async def test_native_24_bots_in_one_round(trusted_bot):
    for count in (8,12,24):
        all_ids=[str(i) for i in range(count)]
        spec={"fixture":"native-many","seed":"7412","bots":[{"model":k} for k in all_ids],
              "sides":[{"id":k,"name":k,"members":[k]} for k in all_ids],"turns":4,"turn_ms":3000}
        report=await run_bots(trusted_bot,{"payload":spec})
        assert len(report["standings"])==count and len(report["rounds"])==4
        assert all(len(frame["actions"])==count for frame in report["rounds"])


def test_knockout_distinct_elimination_and_final_lengths(api_client,trusted_bot):
    client,node=api_client
    ids=[f"ko{i}" for i in range(4)]
    for m in ids:
        add_model(client,m)
    event=create(client,ids,[{"style":"knockout","elimination":{"games":2},"final":{"games":5}}])
    prepare(client,node,event,trusted_bot)
    for expected in (4,5):
        n=0
        while job:=claim(client,node):
            submit(client,node,job,[["wait","wait"]]*4)
            n+=1
        assert n==expected
        scheduler.tick()
    detail=client.get('/api/events/'+event["id"]).json()
    assert detail["event"]["status"]=="complete" and detail["phase"]["completed"]==9
    card=client.get('/api/admin/live/development?group=history').json()["sessions"][0]
    assert card["competition"]["event_completed"]==9
