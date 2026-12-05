"""验收 24 席迁移、两次自动分配及保留原配置。"""
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import conninfo, sql
from psycopg.rows import dict_row

from arena import admin, allocation, db, rules, scheduler
from arena.api import app
from arena.errors import ArenaError
from test_integration import IMAGE, ORIGIN, add_model, api_client, call, claim, result


def date(value):
    return datetime.fromisoformat(value+"T00:00:00+00:00")


def models_with_builds(conn,count):
    binary=db.store_blob(conn,b"\x7fELF test")
    source=db.store_blob(conn,b"int main(){}")
    models=[]
    for i in range(count):
        model=f"club{i:02}"
        version="ver"+model
        conn.execute("""INSERT INTO model(id,name,vendor,family,tier,current_version)
                        VALUES (%s,%s,'test',%s,'pro',%s)""",(model,model,model,version))
        conn.execute("INSERT INTO model_version(id,model_id,label) VALUES (%s,%s,'v1')",(version,model))
        conn.execute("""INSERT INTO bot_build(id,model_id,version_id,source_hash,binary_hash,sandbox_image,status,finished_at)
                        VALUES (%s,%s,%s,%s,%s,%s,'ready',clock_timestamp())""",
                     (db.uid(),model,version,source,binary,IMAGE))
        models.append(model)
    return models


def score(conn,model,season,half,delta,day):
    conn.execute("""INSERT INTO score(model_id,season,half,scope,delta,actor,reason,created_at)
                    VALUES (%s,%s,%s,'half',%s,'tester','测试数据',%s)""",(model,season,half,delta,day))


def test_seat_capacity_and_initial_manual_assignment(api_client):
    client,_=api_client
    with db.connect() as conn:
        models=models_with_builds(conn,25)
        conn.execute("UPDATE league_rollout SET enabled_at=%s",(date("2026-12-01"),))
    call(client,"rules.save",{"config":{**rules.DEFAULT,"approved":True}})
    scheduler.tick(date("2027-01-01"))
    assert client.get("/api/overview?season=2027").json()["allocations"][0]["status"]=="manual_required"
    assigned=call(client,"seat_allocation.manual",{"season":2027,"half":1,"models":models[:24]})
    assert len(assigned["snapshot"]["expected"]["seats"])==24
    with pytest.raises(psycopg.errors.CheckViolation):
        with db.connect() as conn:
            conn.execute("INSERT INTO seat(season,half,position,model_id) VALUES (2027,1,25,%s)",(models[-1],))
    with pytest.raises(psycopg.errors.CheckViolation):
        with db.connect() as conn:
            conn.execute("INSERT INTO protected_seat(season,half,position) VALUES (2027,1,25)")
    rejected=client.post("/api/admin/preview",headers={"Origin":ORIGIN},
       json={"action":"seat.assign","reason":"边界测试","data":{"season":2027,"half":1,"position":25,"model_id":models[-1]}})
    assert rejected.status_code==422
    call(client,"seat.assign",{"season":2027,"half":2,"position":24,"model_id":models[-1]})
    assert len(client.get("/api/admin/state?season=2027&half=1").json()["seats"])==24
    assert client.get("/api/admin/state?season=2027&half=2").json()["seats"][0]["model_id"]==models[-1]
    call(client,"seat_allocation.undo",{"season":2027,"half":1})
    assert not client.get("/api/admin/state?season=2027&half=1").json()["seats"]
    scheduler.tick(date("2027-01-02"))
    assert client.get("/api/overview?season=2027").json()["allocations"][0]["status"]=="reverted"


def test_semiannual_automatic_play_in_without_candidate_cap(api_client):
    client,headers=api_client
    with db.connect() as conn:
        models=models_with_builds(conn,44)
        conn.execute("UPDATE league_rollout SET enabled_at=%s",(date("2026-12-01"),))
        for i,model in enumerate(models):
            score(conn,model,2026,2,100-i,date("2026-12-15"))
        score(conn,models[-1],2026,2,500,date("2027-01-02"))
        score(conn,models[-1],2027,1,700,date("2027-06-27"))
    cfg={**rules.DEFAULT,"approved":True,"seeds":1,"turns":4}
    call(client,"rules.save",{"config":cfg})
    scheduler.tick(date("2026-12-31"))
    assert not client.get("/api/overview?season=2027").json()["allocations"]
    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(scheduler.tick,[date("2027-01-01")]*2))
    a=client.get("/api/overview?season=2027&period=1").json()["allocations"][0]
    assert a["status"]=="awaiting_rules" and a["direct"]==models[:18] and len(a["candidates"])==26
    assert len(client.get("/api/admin/state?season=2027&half=1").json()["seats"])==18
    cfg["league"]={**rules.LEAGUE_DEFAULT,"play_in_format":"knockout"}
    call(client,"rules.save",{"config":cfg})
    scheduler.tick(date("2027-01-02"))
    a=client.get("/api/overview?season=2027").json()["allocations"][0]
    assert a["status"]=="playing" and a["event_id"]
    for _ in range(6):
        while (job:=claim(client,headers,"match")):
            body={"rounds":[["wait","wait"]]*4,"faults":[],"manifest_hash":db.sha(db.canonical(job["payload"]))}
            reply=result(client,headers,job,body)
            assert reply.status_code==200,reply.text
        scheduler.tick(date("2027-01-03"))
    overview=client.get("/api/overview?season=2027&period=1").json()
    done=overview["allocations"][0]
    assert done["status"]=="complete" and len(done["winners"])==6
    expected=set(models[:18]+done["winners"])
    assert {row["id"] for row in overview["ranking"] if row["seat_position"]}==expected
    event_id=done["event_id"]
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM score WHERE event_id=%s",(event_id,)).fetchone()["n"]==0
        assert conn.execute("SELECT count(*) AS n FROM event WHERE kind='play_in'").fetchone()["n"]==1
    scheduler.tick(date("2027-06-30"))
    assert len(client.get("/api/overview?season=2027").json()["allocations"])==1
    scheduler.tick(date("2027-07-01"))
    scheduler.tick(date("2027-07-01"))
    january,july=client.get("/api/overview?season=2027").json()["allocations"]
    assert january==done and july["half"]==2 and july["direct"][0]==models[-1]
    assert july["event_id"]!=event_id
    call(client,"seat_allocation.undo",{"season":2027,"half":2})
    assert client.get("/api/events/"+july["event_id"]).json()["event"]["status"]=="cancelled"
    second=call(client,"seat_allocation.reallocate",{"season":2027,"half":2})
    assert second["status"]=="playing" and second["event_id"]!=july["event_id"]


def test_pending_scoring_and_admin_major_configuration(api_client):
    client,_=api_client
    with db.connect() as conn:
        ids=models_with_builds(conn,24)
    cfg={**rules.DEFAULT,"approved":True}
    call(client,"rules.save",{"config":cfg})
    call(client,"seat_allocation.manual",{"season":2028,"half":1,"models":ids})
    event=call(client,"event.add",{"season":2028,"starts_at":"2028-06-01T00:00:00Z","kind":"major","name":"积分待确认"})
    blocked=client.post("/api/admin/preview",headers={"Origin":ORIGIN},
                        json={"action":"event.lock","reason":"积分未批准","data":{"id":event["id"]}})
    assert blocked.status_code==409
    assert "名次积分" in blocked.json()["detail"]
    narrower={**cfg,"major_entrants":12,"major_direct":4,"major_qualifying":4,"major_playoff_format":"round_robin"}
    call(client,"rules.save",{"config":narrower})
    again=client.get("/api/events/"+event["id"]).json()["qualification"]
    assert again=={"direct":ids[:4],"qualifying":ids[4:12]}
    call(client,"event.lock",{"id":event["id"]})
    call(client,"event.start",{"id":event["id"]})


def test_old_database_migrates_without_touching_login_or_history(monkeypatch):
    import os

    test_url=os.getenv("ARENA_TEST_DB")
    if not test_url:
        pytest.skip("需要 PostgreSQL 测试实例")
    database="arena_legacy_"+secrets.token_hex(6)
    password=secrets.token_urlsafe(32)
    old_session=secrets.token_urlsafe(32)
    otp="JBSWY3DPEHPK3PXP"
    cfg={k:v for k,v in rules.DEFAULT.items() if k not in ("league","major_entrants")}
    cfg.update(approved=True,major_direct=5,major_qualifying=3)
    for k in ("rank_points","quarter_multipliers"):
        cfg[k]=cfg[k][:15]
    # 确认迁移保留一个运营方自定义值。
    cfg["rank_points"][0]=61
    with psycopg.connect(test_url,autocommit=True) as root:
        root.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        target=conninfo.make_conninfo(test_url,dbname=database)
        try:
            with psycopg.connect(target,row_factory=dict_row) as conn:
                conn.execute("CREATE TABLE schema_migration(name text PRIMARY KEY)")
                for path in sorted(Path("sql").glob("00[1-5]_*.sql")):
                    conn.execute(path.read_text())
                    conn.execute("INSERT INTO schema_migration VALUES (%s)",(path.name,))
                conn.execute("INSERT INTO admin_user(id,key_hash,totp_secret) VALUES ('legacy',%s,%s)",(admin.key(password),otp))
                conn.execute("INSERT INTO admin_session VALUES (%s,'legacy',now()+interval '1 day')",(admin.key(old_session),))
                conn.execute("INSERT INTO rules(config,actor) VALUES (%s,'legacy')",(db.jsonb(cfg),))
                conn.execute("INSERT INTO active_rules(singleton,version) VALUES (true,1)")
                conn.execute("INSERT INTO model(id,name,vendor,family,tier,current_version) VALUES ('sample','sample','x','x','x','v1')")
                conn.execute("INSERT INTO model_version(id,model_id,label) VALUES ('v1','sample','v1')")
                conn.execute("INSERT INTO seat(season,position,model_id) VALUES (2027,15,'sample')")
                conn.execute("INSERT INTO protected_seat(season,position) VALUES (2027,15)")
                score(conn,"sample",2027,1,42,date("2027-05-01"))
                db.audit(conn,"legacy","record","历史记录",None,{"keep":True})
                conn.execute("""INSERT INTO event(id,season,name,kind,starts_at,status,sealed,rules_version,snapshot)
                  VALUES ('legacy-major',2027,'旧 Major','major','2027-06-01','locked',true,1,%s)""",
                             (db.jsonb({"qualifying":{"direct":["sample"],"qualifying":[]}}),))
                conn.execute("""INSERT INTO stage(event_id,name,config,state,complete)
                    VALUES ('legacy-major','playoffs','{"format":"knockout","entrants":["sample"]}',
                            '{"ranking":["sample"]}',true)""")
                conn.execute("""INSERT INTO fixture VALUES ('legacy-match','legacy-major','playoffs',1,'0:0',0,
                    '{"bots":[{"model":"sample"},{"model":"sample"}]}','completed')""")
                conn.execute("INSERT INTO job(id,kind,target,state,payload) VALUES ('legacy-job','match','legacy-match','done','{}')")
                replay=db.store_blob(conn,b'{"winner":0,"rounds":[]}')
                conn.execute("INSERT INTO result(fixture_id,winner,replay_hash,reason) VALUES ('legacy-match',0,%s,'旧结果')",(replay,))
            with psycopg.connect(target,row_factory=dict_row) as conn:
                # 模拟库结构漂移，确认失败后的 DDL 与编号都没有提交。
                conn.execute("ALTER TABLE seat RENAME CONSTRAINT seat_position_check TO drifted_position_check")
                with pytest.raises(psycopg.errors.UndefinedObject):
                    db.migrate(conn)
                assert not conn.execute("SELECT 1 FROM schema_migration WHERE name LIKE '006_%'").fetchone()
                assert not conn.execute("""SELECT 1 FROM information_schema.columns
                    WHERE table_name='seat' AND column_name='half'""").fetchone()
                conn.execute("ALTER TABLE seat RENAME CONSTRAINT drifted_position_check TO seat_position_check")
            monkeypatch.setenv("ARENA_DATABASE_URL",target)
            monkeypatch.setenv("ARENA_ADMIN_ORIGIN",ORIGIN)
            with TestClient(app) as client:
                old_auth=client.get("/api/admin/state",headers={"Cookie":"arena_session="+old_session})
                assert old_auth.status_code==200 and old_auth.json()["actor"]=="legacy"
                login={"id":"legacy","key":password,"otp":admin.totp(otp)}
                assert client.post("/api/admin/login",json=login).status_code==403
                assert client.post("/api/admin/login",headers={"Origin":ORIGIN},json={**login,"otp":"invalid"}).status_code==401
                assert client.post("/api/admin/login",headers={"Origin":ORIGIN},json=login).status_code==200
                assert client.get("/api/admin/state?season=2027&half=2").json()["seats"][0]["position"]==15
                before=client.get("/api/events/legacy-major").json()["qualification"]
                assert before=={"direct":["sample"],"qualifying":[]}
                assert client.get("/api/matches/legacy-match/view").json()["replay"]=={"winner":0,"rounds":[]}
                with db.connect() as conn:
                    db.migrate(conn)
                    active=rules.active(conn)
                    assert active["version"]==2 and active["config"]["rank_points"]==cfg["rank_points"]+[None]*9
                    assert (active["config"]["major_direct"],active["config"]["major_qualifying"])==(10,6)
                    assert conn.execute("SELECT config FROM rules WHERE version=1").fetchone()["config"]==cfg
                    assert conn.execute("SELECT delta FROM score").fetchone()["delta"]==42
                    assert conn.execute("SELECT count(*) AS n FROM protected_seat").fetchone()["n"]==2
                    assert conn.execute("SELECT count(*) AS n FROM audit WHERE operation='rules.migrate'").fetchone()["n"]==1
                    assert conn.execute("SELECT after FROM audit WHERE operation='record'").fetchone()["after"]=={"keep":True}
                    assert conn.execute("SELECT totp_required FROM admin_user WHERE id='legacy'").fetchone()["totp_required"]
        finally:
            root.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database)))


def test_password_only_superadmin_is_opt_in_and_keeps_origin_and_rate_limit(api_client):
    client,_=api_client
    password=secrets.token_urlsafe(18)
    with db.connect() as conn:
        admin.initialize_password_admin(conn,"AdminAA",password,"",totp_required=False)
        with pytest.raises(ArenaError,match="已存在"):
            admin.initialize_password_admin(conn,"AdminAA","another-test-value","",totp_required=False)
        row=conn.execute("SELECT key_hash,totp_required FROM admin_user WHERE id='AdminAA'").fetchone()
        assert row["key_hash"].startswith("scrypt$") and password not in row["key_hash"]
        assert not row["totp_required"]
        assert conn.execute("SELECT totp_required FROM admin_user WHERE id='ops'").fetchone()["totp_required"]
    headers={"Origin":ORIGIN}
    data={"id":"AdminAA","key":password}
    assert client.post("/api/admin/login",json=data).status_code==403
    assert client.post("/api/admin/login",json=data,headers=headers).status_code==200
    assert client.get("/api/admin/state").json()["actor"]=="AdminAA"
    for _ in range(8):
        assert client.post("/api/admin/login",json={**data,"key":"incorrect-password"},headers=headers).status_code==401
    assert client.post("/api/admin/login",json=data,headers=headers).status_code==429
