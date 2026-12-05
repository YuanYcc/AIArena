"""半年度席位决议。候选池独立于正式席位容量，所有写入受全局修订事务保护。"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import competition, db, rules
from .errors import ArenaError, require


def get(conn,season,half):
    return conn.execute("SELECT * FROM seat_allocation WHERE season=%s AND half=%s",(season,half)).fetchone()


def roster(conn,season,half):
    return {
        "seats":list(conn.execute("SELECT position,model_id FROM seat WHERE season=%s AND half=%s ORDER BY position",
                                  (season,half))),
        "protected":[r["position"] for r in conn.execute(
            "SELECT position FROM protected_seat WHERE season=%s AND half=%s ORDER BY position",(season,half))],
    }


def set_roster(conn,season,half,value):
    conn.execute("DELETE FROM seat WHERE season=%s AND half=%s",(season,half))
    conn.execute("DELETE FROM protected_seat WHERE season=%s AND half=%s",(season,half))
    with conn.cursor() as cursor:
        cursor.executemany("INSERT INTO seat(season,half,position,model_id) VALUES (%s,%s,%s,%s)",
                           [(season,half,item["position"],item["model_id"]) for item in value["seats"]])
        cursor.executemany("INSERT INTO protected_seat(season,half,position) VALUES (%s,%s,%s)",
                           [(season,half,pos) for pos in value["protected"]])


def numbered(models):
    return {"seats":[{"position":i,"model_id":model} for i,model in enumerate(models,1)],"protected":[]}


def ranking_source(season,half,cfg):
    # 继承已有资格榜模式，选取本轮分配前最近一个已过去的积分区间。
    if cfg["eligible_ranking"]=="year":
        return season-1 if half==1 else season,None
    return (season-1,2) if half==1 else (season,1)


def store(conn,season,half,starts,version,status,snapshot,event_id=None):
    return conn.execute("""INSERT INTO seat_allocation(season,half,starts_at,rules_version,status,snapshot,event_id)
       VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(season,half) DO UPDATE SET
       starts_at=excluded.starts_at,rules_version=excluded.rules_version,status=excluded.status,
       snapshot=excluded.snapshot,event_id=excluded.event_id RETURNING *""",
                        (season,half,starts,version,status,db.jsonb(snapshot),event_id)).fetchone()


def update(conn,row,status,*,snapshot=None,event_id=None,version=None):
    return store(conn,row["season"],row["half"],row["starts_at"],version or row["rules_version"],
                 status,row["snapshot"] if snapshot is None else snapshot,event_id or row["event_id"])


def plan(conn,season,half,*,manual=False,candidate_ids=None):
    rule=rules.active(conn)
    cfg=rule["config"]
    policy=cfg["league"]
    starts=rules.seat_cutoff(season,half,cfg)
    source_year,source_half=ranking_source(season,half,cfg)
    if source_half:
        scope="half=%s AND scope<>'year'"
        args=(source_half,)
    elif not cfg["half_into_year"]:
        scope="scope<>'half'"
        args=()
    else:
        scope="true"
        args=()
    history=conn.execute(f"SELECT 1 FROM score WHERE season=%s AND created_at<%s AND {scope} LIMIT 1",
                         (source_year,starts,*args)).fetchone()
    ranked=competition.ranking(conn,source_year,source_half,tiebreak=cfg["tiebreak"],cutoff=starts,
                               include_half=cfg["half_into_year"])
    active=[item["id"] for item in ranked if item["status"]=="active"]
    direct=active[:policy["direct"]] if history else []
    candidates=active[len(direct):]
    if candidate_ids is not None:
        require(isinstance(candidate_ids,list) and all(isinstance(x,str) for x in candidate_ids),"候选名单无效")
        require(len(set(candidate_ids))==len(candidate_ids) and set(candidate_ids)<=set(candidates),
                "候选名单有重复、停用或已经直邀的模型")
        chosen=set(candidate_ids)
        candidates=[model for model in candidates if model in chosen]
    before=roster(conn,season,half)
    snapshot={"before":before,"expected":before,"direct":direct,"candidates":candidates,"winners":[],
              "source":{"season":source_year,"half":source_half,"before":starts},
              "policy":policy,"note":None}
    if not cfg["approved"]:
        snapshot["note"]="规则尚未启用"
    elif not history:
        snapshot["note"]="缺少历史积分，请手动分配初始席位"
    elif len(direct)<policy["direct"]:
        snapshot["note"]="有效模型不足以填满直邀"
    elif (before["seats"] or before["protected"]) and not manual:
        snapshot["note"]="已有人工或迁移席位，请预览后明确重新分配"
    if snapshot["note"]:
        return store(conn,season,half,starts,rule["version"],"manual_required",snapshot)

    snapshot["expected"]=numbered(direct)
    set_roster(conn,season,half,snapshot["expected"])
    pending="awaiting_builds" if policy["play_in_format"] else "awaiting_rules"
    return store(conn,season,half,starts,rule["version"],pending,snapshot)


def progress(conn,row):
    if row["status"] not in ("awaiting_rules","awaiting_builds"):
        return row
    season,half=row["season"],row["half"]
    snap=row["snapshot"]
    if roster(conn,season,half)!=snap["expected"]:
        return update(conn,row,"review",snapshot={**snap,"note":"席位已人工变更，需要重新确认"})

    active=rules.active(conn)
    fmt=snap["policy"]["play_in_format"] or active["config"]["league"]["play_in_format"]
    if not fmt or not active["config"]["approved"]:
        return row
    pool=snap["candidates"]
    target=snap["policy"]["play_in"]
    if len(pool)<target:
        return update(conn,row,"review",snapshot={**snap,"note":"候选不足，需要补充名单或人工分配"})
    try:
        builds=competition.available_builds(conn,pool)
    except ArenaError:
        return update(conn,row,"awaiting_builds") if row["status"]!="awaiting_builds" else row

    event=conn.execute("""INSERT INTO event(id,season,name,kind,starts_at,options)
       VALUES (%s,%s,%s,'play_in',%s,%s) RETURNING *""",
                       (db.uid(),season,f"{season} 年{'上' if half==1 else '下'}半年联赛 Play-In",
                        row["starts_at"],db.jsonb({"format":fmt,"target":target}))).fetchone()
    from . import cost
    event=competition.locked(conn,cost.freeze_event(conn,event),active["version"],
                             {"builds":builds,"entrants":pool,"qualifying":None,"quarter_ranking":{}})
    competition.start(conn,event)
    return update(conn,row,"playing",version=active["version"],event_id=event["id"])


def finalize(conn,event,order):
    row=conn.execute("SELECT * FROM seat_allocation WHERE event_id=%s AND status='playing'",(event["id"],)).fetchone()
    if not row:
        return
    snap=row["snapshot"]
    target=snap["policy"]["play_in"]
    winners=order[:target]
    before=roster(conn,row["season"],row["half"])
    if before!=snap["expected"] or len(winners)!=target:
        after=update(conn,row,"review",snapshot={**snap,"winners":winners,"note":"席位已变更或赛果不足"})
    else:
        active={r["id"] for r in conn.execute("SELECT id FROM model WHERE status='active'")}
        ids=snap["direct"]+winners
        if not set(ids)<=active:
            after=update(conn,row,"review",snapshot={**snap,"winners":winners,"note":"参赛模型状态已改变"})
        else:
            expected=numbered(ids)
            set_roster(conn,row["season"],row["half"],expected)
            after=update(conn,row,"complete",snapshot={**snap,"expected":expected,"winners":winners,"note":None})
    db.audit(conn,"scheduler","seat_allocation.finish","Play-In 赛果结算",row,after)


def cancel_event(conn,row,actor):
    if not row or not row["event_id"]:
        return
    event=competition.find_event(conn,row["event_id"])
    if event["status"] in ("running","paused","locked","draft"):
        from .admin import execute_event
        before,after=execute_event(conn,"event.cancel",{"id":event["id"]},actor)
        db.audit(conn,actor,"event.cancel","半年度席位决议变更",before,after)


def review_cancelled(conn,event_id,actor):
    row=conn.execute("SELECT * FROM seat_allocation WHERE event_id=%s AND status='playing'",(event_id,)).fetchone()
    if row:
        after=update(conn,row,"review",snapshot={**row["snapshot"],"note":"资格赛已取消或终止，请复核席位"})
        db.audit(conn,actor,"seat_allocation.review","Play-In 停止",row,after)


def operation(conn,action,p,actor):
    season=rules.integer(p.get("season"),2000,2200)
    half=rules.integer(p.get("half"),1,2)
    current=get(conn,season,half)
    if action=="seat_allocation.reallocate":
        cancel_event(conn,current,actor)
        row=plan(conn,season,half,manual=True,candidate_ids=p.get("candidates"))
        return current,progress(conn,row)
    if action=="seat_allocation.undo":
        require(current and current["status"]!="reverted","没有可撤销的分配",409)
        snap=current["snapshot"]
        require(roster(conn,season,half)==snap["expected"],"席位后来已修改，请手动调整以免覆盖",409)
        cancel_event(conn,current,actor)
        set_roster(conn,season,half,snap["before"])
        return current,update(conn,current,"reverted",snapshot={**snap,"expected":snap["before"]})
    if action=="seat_allocation.manual":
        version=rules.active(conn)
        cfg=version["config"]
        models=p.get("models")
        require(isinstance(models,list) and all(isinstance(x,str) for x in models)
                and 1<=len(models)<=rules.league_size(cfg) and len(set(models))==len(models),"手动名单无效")
        active={r["id"] for r in conn.execute("SELECT id FROM model WHERE status='active'")}
        require(set(models)<=active,"名单含无效模型")
        before=roster(conn,season,half)
        cancel_event(conn,current,actor)
        expected=numbered(models)
        set_roster(conn,season,half,expected)
        snap={"before":before,"expected":expected,"direct":[],"candidates":[],"winners":[],
              "policy":cfg["league"],"note":"管理员手动分配"}
        return current,store(conn,season,half,rules.seat_cutoff(season,half,cfg),version["version"],"complete",snap)
    raise ArenaError("未知联赛席位操作",404)


def scheduled(conn,now=None):
    now=now or datetime.now(timezone.utc)
    rule=rules.active(conn)
    if not rule:
        return []
    cfg=rule["config"]
    zone=ZoneInfo(cfg["timezone"])
    since=conn.execute("SELECT enabled_at FROM league_rollout").fetchone()["enabled_at"]
    result=[]
    for season in range(since.astimezone(zone).year,now.astimezone(zone).year+1):
        for half in (1,2):
            starts=rules.seat_cutoff(season,half,cfg)
            if since<=starts<=now and not get(conn,season,half):
                result.append((season,half))
    return result


def tick(now=None):
    with db.connect() as conn:
        due=scheduled(conn,now)
        pending=[(r["season"],r["half"]) for r in conn.execute(
            "SELECT season,half FROM seat_allocation WHERE status IN ('awaiting_rules','awaiting_builds')")]
    for season,half in sorted(set(due+pending)):
        with db.connect() as conn:
            db.revision(conn,write=True)
            before=get(conn,season,half)
            if not before and (season,half) not in scheduled(conn,now):
                continue
            after=progress(conn,before or plan(conn,season,half))
            if after!=before:
                db.audit(conn,"scheduler","seat_allocation.automatic","半年度到期分配或启动 Play-In",before,after)
                db.bump(conn)


def public(row):
    if not row:
        return None
    snap=row["snapshot"]
    return {**{k:row[k] for k in ("season","half","starts_at","status","event_id")},
            **{k:snap[k] for k in ("direct","candidates","winners","policy","note")}}
