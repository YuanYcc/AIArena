"""赛历、对阵、席位与积分。写路径由统一事务版本串行协调。"""
import hashlib
import hmac
import os
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from itertools import combinations

from . import formats, game, rules
from .db import canonical, jsonb, uid
from .errors import ArenaError, require


def find_event(conn,event_id):
    row=conn.execute("SELECT * FROM event WHERE id=%s",(event_id,)).fetchone()
    require(row,"赛事不存在",404)
    return row


def rule_version(conn,event):
    return event["rules_version"] or event["options"].get("d1_rule") or rules.active(conn)["version"]


def config_for(conn,event):
    row=conn.execute("SELECT config FROM rules WHERE version=%s",(rule_version(conn,event),)).fetchone()
    require(row,"赛事引用的规则版本不存在，重新从当前规则创建草稿",409)
    config=row["config"]
    if event["kind"]=="major":
        config={**config,**{k:v for k,v in event["options"].items() if k.startswith("major_")}}
    return config


def default_seat_half(season,cfg):
    now=datetime.now(timezone.utc)
    local_year=now.astimezone(rules.ZoneInfo(cfg["timezone"])).year
    return rules.season_seat_half(now,cfg) if season==local_year else 1


def ranking(conn, season, period=None, *, event_id=None, official=False, tiebreak=None,
            include_half=None, seat_half=None, cutoff=None):
    cfg=rules.active(conn)["config"]
    args=[]
    conditions=["s.season=%s"]
    args.append(season)
    if event_id:
        conditions.append("s.event_id=%s")
        args.append(event_id)
    elif period:
        conditions += ["s.half=%s","s.scope<>'year'"]
        args.append(period)
    elif not (cfg["half_into_year"] if include_half is None else include_half):
        conditions.append("s.scope<>'half'")
    if cutoff:
        conditions.append("s.created_at<%s")
        args.append(cutoff)
    seat_half=seat_half or period or default_seat_half(season,cfg)
    join="JOIN" if official else "LEFT JOIN"
    where="WHERE m.status='active'" if official else ""
    args.extend((season,seat_half))
    tie="m.name, m.id" if (tiebreak or cfg["tiebreak"])=="name" else "m.id"
    query = f"""SELECT m.id,m.name,m.vendor,m.status,t.position AS seat_position,coalesce(sum(s.delta),0) AS points
       FROM model m LEFT JOIN score s ON s.model_id=m.id AND {' AND '.join(conditions)}
       {join} seat t ON t.model_id=m.id AND t.season=%s AND t.half=%s
       {where} GROUP BY m.id,t.position ORDER BY points DESC,{tie}"""
    return [dict(row,rank=i) for i,row in enumerate(conn.execute(query,args),1)]


def qualification(conn,event,cfg):
    override=conn.execute("SELECT direct,qualifying FROM qualification_override WHERE event_id=%s",(event["id"],)).fetchone()
    if override:
        return override
    board=ranking(conn,event["season"],rules.half(event["starts_at"],cfg) if cfg["eligible_ranking"]=="half" else None,
                  official=True,tiebreak=cfg["tiebreak"],include_half=cfg["half_into_year"],
                  seat_half=rules.season_seat_half(event["starts_at"],cfg))
    ids=[r["id"] for r in board if r["seat_position"]<=rules.league_size(cfg)]
    n=cfg["major_direct"]
    return {"direct":ids[:n],"qualifying":ids[n:rules.major_limits(cfg,event["options"])]}


def visible_qualification(conn,event):
    if event["snapshot"]:
        return event["snapshot"].get("qualifying")
    try:
        return qualification(conn,event,config_for(conn,event))
    except ArenaError:
        # 存量草稿可能含旧赛制覆盖，保留其详情供管理员修订后再锁定。
        return None


def tally(conn, event, stage):
    cfg=config_for(conn,event)
    participants=stage["config"]["entrants"]
    scores={model:{"id":model,"wins":0,"draws":0,"losses":0,"points":0,"seed":i}
            for i,model in enumerate(participants)}
    fixtures=conn.execute("""SELECT f.manifest,
      CASE WHEN correction.id IS NULL THEN res.winner ELSE correction.winner END winner
      FROM fixture f JOIN result res ON res.fixture_id=f.id
      LEFT JOIN LATERAL (SELECT id,winner FROM result_revision rr WHERE rr.fixture_id=f.id ORDER BY id DESC LIMIT 1)
       correction ON true
      WHERE f.event_id=%s AND f.stage_name=%s AND f.execution=%s AND f.status='completed'
      """,(event["id"],stage["name"],event["execution"]))
    for row in fixtures:
        for i,bot in enumerate(row["manifest"]["bots"]):
            entry=scores[bot["model"]]
            if row["winner"] is None:
                entry["draws"]+=1
                entry["points"]+=1
            elif row["winner"]==i:
                entry["wins"]+=1
                entry["points"]+=3
            else:
                entry["losses"]+=1
    tie=(lambda row: row["seed"]) if cfg["tiebreak"]=="name" else (lambda row: row["id"])
    return sorted(scores.values(),key=lambda row:(-row["points"],-row["wins"],tie(row)))


def selection(conn,event):
    cfg=config_for(conn,event)
    explicit=event["options"].get("entrants")
    require(cfg["approved"] or event["options"].get("d1_test"),"请在规则工作台审批并启用规则")
    require(event["status"]=="draft" and not event["archived_at"],"只有未归档的草稿赛事可锁定",409)
    board=ranking(conn,event["season"],rules.half(event["starts_at"],cfg),official=True,
                  tiebreak=cfg["tiebreak"],seat_half=rules.season_seat_half(event["starts_at"],cfg))
    if event["options"].get("d1"):
        board=[dict(r,rank=i) for i,r in enumerate((r for r in board if r["seat_position"]<=rules.league_size(cfg)),1)]
    qualifying=None
    if event["kind"]=="major":
        qualifying=qualification(conn,event,cfg)
        count=rules.major_limits(cfg,event["options"])
        models=qualifying["direct"]+qualifying["qualifying"]
        require(len(qualifying["direct"])==cfg["major_direct"],"直通名单数量错误")
        require(cfg["major_qualifying"]<=len(qualifying["qualifying"])<=count-cfg["major_direct"],
                "Major 资格组人数超出规则，请检查历史手动名单")
        require(set(models)<={r["id"] for r in board},"Major 参赛名单须具备当期正式席位")
        require(cfg["missing_policy"]!="block" or len(models)==count,"Major 缺少所需有效席位")
        if event["options"].get("d1_selected") is not None:
            require(set(models)==set(event["options"]["d1_selected"]),"勾选名单与 Major 当期直通和资格名单不一致",409)
    elif explicit is not None:
        models=explicit
    else:
        count=event["options"].get("entrant_count",rules.league_size(cfg))
        models=[r["id"] for r in board][:count]
        if event["kind"] in ("monthly","quarterly") and cfg["missing_policy"]=="block":
            require(len(models)==count,"正式赛缺少所需有效席位")
    maximum=rules.league_size(cfg) if event["kind"] in ("monthly","quarterly","major") else rules.MAX_SEATS
    require(len(models)==len(set(models)) and 2<=len(models)<=maximum,f"参赛名单应有 2–{maximum} 个不同模型")
    if event["kind"] in ("monthly","quarterly"):
        require(set(models)<={r["id"] for r in board},"正式赛名单须具备正式席位")
    if event["kind"]=="challenge":
        require(explicit is not None,"挑战赛需要指定挑战者及被挑战者")
    quarter={r["id"]:r["rank"] for r in board}
    if event["kind"] in cfg["score_kinds"] and not event["options"].get("d1_test"):
        rules.require_ranks(rules.points_for(cfg,event["kind"]),len(models),"赛事名次积分")
        if event["kind"]=="quarterly":
            needed=max([len(models),*(quarter.get(model,1) for model in models)]) if cfg["quarter_basis"]=="pre_event" else len(models)
            rules.require_ranks(cfg["quarter_multipliers"],needed,"季度倍率")
    return models,{"entrants":models,"qualifying":qualifying,"quarter_ranking":quarter}


def freeze(conn,event):
    require(not conn.execute("SELECT 1 FROM live_session WHERE event_id=%s",(event["id"],)).fetchone(),
            "关联场次必须使用冻结开发制品",409)
    models,snapshot=selection(conn,event)
    return locked(conn,event,rule_version(conn,event),{**snapshot,"builds":available_builds(conn,models)})


def available_builds(conn,models):
    builds={}
    for model_id in models:
        bot=conn.execute("""SELECT b.id AS build,b.version_id,b.binary_hash,b.sandbox_image,m.id AS model
             FROM model m JOIN bot_build b ON b.model_id=m.id AND b.version_id=m.current_version
             WHERE m.id=%s AND m.status='active' AND b.status='ready'
               AND (NOT EXISTS(SELECT 1 FROM job j WHERE j.kind='build' AND j.target=b.id AND j.payload ? 'project')
                    OR EXISTS(SELECT 1 FROM live_artifact a WHERE a.build_id=b.id))
             ORDER BY b.finished_at DESC,b.id LIMIT 1""",(model_id,)).fetchone()
        require(bot,f"模型 {model_id} 缺少当前版本的可用构建")
        builds[model_id]=bot
    require(len({bot["sandbox_image"] for bot in builds.values()})==1,"赛事构建须使用同一沙箱镜像")
    return builds


def locked(conn,event,version,snapshot):
    return conn.execute("""UPDATE event SET status='locked',sealed=true,snapshot=%s,rules_version=%s,
                         execution=execution+1 WHERE id=%s RETURNING *""",
                        (jsonb(snapshot),version,event["id"])).fetchone()


def _seed(event,cfg,stage,group,k):
    value=canonical([event["id"],event["execution"],stage,group,k])
    return str(int.from_bytes(hmac.digest(os.environ["ARENA_SEED_KEY"].encode(),value,"sha256")[:8],"big"))


def enqueue_pairs(conn,event,stage,pairs,round_no,series=None):
    cfg=config_for(conn,event)
    seeds=event["options"].get("seeds",cfg["seeds"])
    for i,(first,second) in enumerate(pairs):
        group=f"{round_no}:{i}"
        length=series[i] if series is not None else 2*seeds
        for leg in range(length):
                seed=_seed(event,cfg,stage,group,leg//2)
                side=(leg+round_no+i)%2 if series is not None else leg%2
                matchup=(first,second) if side==0 else (second,first)
                fixture=uid()
                bots=[event["snapshot"]["builds"][m] for m in matchup]
                manifest={"fixture":fixture,"game":game.VERSION,"seed":seed,"bots":bots,
                          "turns":event["options"].get("turns",cfg["turns"]),"turn_ms":cfg["turn_ms"],
                          "image":bots[0]["sandbox_image"]}
                if event["options"].get("d1_dev"):
                    manifest.update(d1_scope=event["id"],d1_limit=event["options"]["d1_dev"]["match_parallel"])
                conn.execute("""INSERT INTO fixture(id,event_id,stage_name,execution,grouping,leg,manifest)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                             (fixture,event["id"],stage,event["execution"],group,leg,jsonb(manifest)))
                conn.execute("INSERT INTO job(id,kind,target,payload) VALUES (%s,'match',%s,%s)",
                             (uid(),fixture,jsonb(manifest)))


def round_pairs(entrants,target=1):
    if target==1:
        return list(zip(entrants[::2],entrants[1::2])), entrants[-1:] if len(entrants)%2 else []
    games=min(len(entrants)//2,len(entrants)-target)
    split=len(entrants)-2*games
    field=entrants[split:]
    return list(zip(field[::2],field[1::2])),entrants[:split]


def record_round(state,entrants):
    state.setdefault("bracket",[]).append({
        "round":state["round"],"count":len(entrants),"byes":state["byes"],
        "pairs":[{"models":list(pair),"winner":None} for pair in state["pairs"]],
    })


def open_stage(conn,event,name,fmt,entrants,target=1):
    if fmt=="knockout":
        pairs, byes=round_pairs(entrants,target)
    else:
        pairs, byes=list(combinations(entrants,2)),[]
    state={"round":0,"pairs":pairs,"byes":byes,"eliminated":[]}
    if fmt=="knockout":
        record_round(state,entrants)
    conn.execute("INSERT INTO stage(event_id,name,config,state) VALUES (%s,%s,%s,%s)",
                (event["id"],name,jsonb({"format":fmt,"entrants":entrants,"target":target}),jsonb(state)))
    enqueue_pairs(conn,event,name,pairs,0)


def start(conn,event,live_release=False):
    from . import live
    require(live_release or not conn.execute("SELECT 1 FROM live_session WHERE event_id=%s",(event["id"],)).fetchone(),
            "请通过统一开赛屏障启动赛事",409)
    require(event["status"]=="locked" and event["sealed"],"赛事须先锁定",409)
    cfg=config_for(conn,event)
    snap=event["snapshot"]
    conn.execute("SELECT * FROM live_control FOR UPDATE")
    require(not live.busy(conn,snap["entrants"]),"参赛模型仍有开发请求，赛事待启动",409)
    if event["kind"]=="major":
        pool=snap["qualifying"]["qualifying"]
        open_stage(conn,event,"qualifying",cfg["major_qualifying_format"],pool)
    elif event["kind"]=="play_in":
        open_stage(conn,event,"play_in",event["options"]["format"],snap["entrants"],event["options"]["target"])
    elif event["options"].get("d12"):
        from . import d12
        d12.start(conn,event)
    elif event["options"].get("d1"):
        formats.make(conn,event,"main",snap["entrants"],event["options"]["d1"])
    else:
        open_stage(conn,event,"main",event["options"].get("format",cfg["formats"][event["kind"]]),snap["entrants"])
    return conn.execute("UPDATE event SET status='running' WHERE id=%s RETURNING *",(event["id"],)).fetchone()


def _knockout(conn,event,stage):
    state=stage["state"]
    pairs=state["pairs"]
    points=[dict.fromkeys(pair,0) for pair in pairs]
    rows=conn.execute("""SELECT f.grouping,f.manifest,r.winner FROM fixture f JOIN result r ON r.fixture_id=f.id
        WHERE f.event_id=%s AND f.stage_name=%s AND f.execution=%s AND f.grouping LIKE %s""",
                     (event["id"],stage["name"],event["execution"],str(state["round"])+":%"))
    for row in rows:
        if row["winner"] is not None:
            index=int(row["grouping"].split(":")[-1])
            points[index][row["manifest"]["bots"][row["winner"]]["model"]]+=1
    winners=list(state["byes"])
    eliminated=[]
    bracket=state.get("bracket")
    for i,((first,second),point) in enumerate(zip(pairs,points,strict=True)):
        win, lose=(first,second) if point[first]>=point[second] else (second,first)
        winners.append(win)
        eliminated.append(lose)
        if bracket:
            bracket[-1]["pairs"][i]["winner"]=win
    target=stage["config"].get("target",1)
    if len(winners)>target:
        state["round"]+=1
        state["pairs"],state["byes"]=round_pairs(winners,target)
        state["eliminated"]+=eliminated
        record_round(state,winners)
        enqueue_pairs(conn,event,stage["name"],state["pairs"],state["round"])
        conn.execute("UPDATE stage SET state=%s WHERE event_id=%s AND name=%s",
                     (jsonb(state),event["id"],stage["name"]))
        return None
    return winners+eliminated+list(reversed(state["eliminated"]))


def credit(conn,model,season,half,scope,event_id,delta,actor,reason,origin=None,reverses=None):
    return conn.execute("""INSERT INTO score(model_id,season,half,scope,event_id,delta,origin,reverses,actor,reason)
       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(origin) DO NOTHING RETURNING *""",
       (model,season,half,scope,event_id,delta,origin,reverses,actor,reason)).fetchone()


def apply_points(conn,event,order,*,prior=None,correction=None,actor="scheduler"):
    cfg=config_for(conn,event)
    if event["kind"] not in cfg["score_kinds"] or event["options"].get("d1_test"):
        return
    def value(model,rank):
        points=Decimal(str(rules.points_for(cfg,event["kind"])[rank-1]))
        if event["kind"]=="quarterly":
            index=(event["snapshot"]["quarter_ranking"].get(model,rank) if cfg["quarter_basis"]=="pre_event" else rank)
            points*=Decimal(str(cfg["quarter_multipliers"][index-1]))
        return points.quantize(Decimal(".001"),rounding=ROUND_HALF_UP)
    for rank,model in enumerate(order,1):
        points=value(model,rank)-(value(model,prior.index(model)+1) if prior else 0)
        if points or not correction:
            origin=f"event:{event['id']}:{model}" if not correction else f"correction:{event['id']}:{correction}:{model}"
            credit(conn,model,event["season"],rules.half(event["starts_at"],cfg),"event",event["id"],
                   points,actor,"赛果更正" if correction else "赛事结算",origin)



def advance_event(conn,event):
    if event["status"]!="running":
        return False
    stage=conn.execute("SELECT * FROM stage WHERE event_id=%s AND NOT complete ORDER BY name LIMIT 1",
                       (event["id"],)).fetchone()
    if not stage:
        return False
    if stage["config"]["format"]=="d12":
        from . import d12
        return d12.advance(conn,event,stage)
    pending=conn.execute("""SELECT 1 FROM fixture WHERE event_id=%s AND stage_name=%s
                            AND execution=%s AND status='queued' LIMIT 1""",
                         (event["id"],stage["name"],event["execution"])).fetchone()
    if pending:
        return False
    cfg=config_for(conn,event)
    if stage["config"]["format"]=="d1":
        order,changed=formats.advance(conn,event,stage)
        if order is None:
            return changed
        stage["state"]=conn.execute("SELECT state FROM stage WHERE event_id=%s AND name=%s",(event["id"],stage["name"])).fetchone()["state"]
    elif stage["config"]["format"]=="knockout":
        order=_knockout(conn,event,stage)
        if order is None:
            return True
    else:
        order=[item["id"] for item in tally(conn,event,stage)]
    stage["state"]["ranking"]=order
    conn.execute("UPDATE stage SET complete=true,state=%s WHERE event_id=%s AND name=%s",
                 (jsonb(stage["state"]),event["id"],stage["name"]))
    if stage["name"]=="qualifying":
        line=event["snapshot"]["qualifying"]["direct"]+order[:cfg["major_qualifying"]]
        if event["options"].get("d1"):
            formats.make(conn,event,"playoffs",line,event["options"]["d1"])
        else:
            open_stage(conn,event,"playoffs",cfg["major_playoff_format"],line)
        return True
    if stage["name"]=="playoffs":
        qualifying=conn.execute("SELECT state FROM stage WHERE event_id=%s AND name='qualifying'",
                               (event["id"],)).fetchone()["state"]["ranking"]
        order+=qualifying[cfg["major_qualifying"]:]
    if event["kind"]=="play_in":
        from . import allocation
        allocation.finalize(conn,event,order)
    apply_points(conn,event,order)
    if event["kind"]=="challenge" and cfg["challenge_swap"]:
        seat_half=rules.season_seat_half(event["starts_at"],cfg)
        slots={r["model_id"]:r["position"] for r in conn.execute(
            "SELECT * FROM seat WHERE season=%s AND half=%s",(event["season"],seat_half))}
        winners=[m for m in order[:cfg["challenge_promotions"]] if m not in slots]
        guarded={r["position"] for r in conn.execute("SELECT position FROM protected_seat WHERE season=%s AND half=%s",(event["season"],seat_half))}
        losers=[m for m in reversed(order[cfg["challenge_promotions"]:]) if m in slots and slots[m] not in guarded]
        for winner,loser in zip(winners,losers):
            conn.execute("DELETE FROM challenger WHERE season=%s AND model_id=%s",(event["season"],winner))

            conn.execute("UPDATE seat SET model_id=%s WHERE season=%s AND half=%s AND position=%s AND model_id=%s",
                         (winner,event["season"],seat_half,slots[loser],loser))
    conn.execute("UPDATE event SET status='complete' WHERE id=%s",(event["id"],))
    return True
