"""D1 可视化赛事配置与开始开发。仍使用原权限、预览和审计事务。"""
from . import admin, codex_link, competition, db, d11_docs, d12, formats, game_multi, live, policy, rules
from .errors import ArenaError, require

DEVELOPMENT={"minutes":30,"prepare_seconds":180,"calls":4,"output_tokens":4096,
             "parallel":12,"build_parallel":3,"match_parallel":4,"effort":"default",
             "iterate":True,"early_submit":False,"auto_start":False,"public":False,
             "tools":policy.defaults(),"documents":[]}
EXTRA={"opens_at","deadline","model_tokens","event_tokens","model_dollars","event_dollars","suppliers","instructions"}


def dev_options(value):
    require(isinstance(value,dict) and set(value)<=DEVELOPMENT.keys()|EXTRA,"开发配置字段无效")
    p={**DEVELOPMENT,**value}
    for k,lo,hi in (("minutes",1,360),("prepare_seconds",1,3600),("calls",1,30),("output_tokens",128,30000),
                    ("parallel",1,24),("build_parallel",1,24),("match_parallel",1,1024)):
        try:
            rules.integer(p[k],lo,hi)
        except ArenaError:
            raise ArenaError(f"{k}：请输入 {lo} 至 {hi} 的整数") from None
    for k in ("iterate","early_submit","auto_start","public"):
        require(type(p[k]) is bool,f"{k}：请选择开关")
    require(p["effort"] in ("default","minimal","low","medium","high","xhigh"),"无效推理等级")
    limits=p.get("suppliers",{})
    require(isinstance(limits,dict) and len(limits)<=24,"单供应商并发配置无效")
    p["suppliers"]={admin.identifier(k):rules.integer(v,1,24) for k,v in limits.items()}
    p["tools"]=policy.tools(p["tools"])
    p["documents"]=policy.documents(p["documents"],p["tools"])
    for k in ("model_tokens","event_tokens"):
        if k in p:
            p[k]=live.optional_tokens(p[k])
    for k in ("model_dollars","event_dollars"):
        if k in p:
            p[k]=live.amount(p[k])
    for k in ("opens_at","deadline"):
        if p.get(k):
            admin.timestamp(p[k])
    if p.get("opens_at") and p.get("deadline"):
        span=(admin.timestamp(p["deadline"])-admin.timestamp(p["opens_at"])).total_seconds()
        require(0<span<=21600,"统一截止必须晚于开发开始，且开发窗口最长六小时")
    if p.get("instructions"):
        p["instructions"]=admin.text(p["instructions"],12000)
    return p


def write(conn,data,actor,old=None):
    test=data.get("test",True)
    require(type(test) is bool,"请选择测试赛或正式赛")
    kind=data.get("kind","invitational")
    require(not test or kind in ("invitational","special"),"测试赛请选择邀请赛或特别赛")
    require(data.get("game","starfield-1")=="starfield-1","当前节点仅支持星域争夺")
    p=formats.validate(data.get("format",{}) if data.get("stage_plan") is None else {})
    dev=dev_options(data.get("development",{}))
    require(dev.get("opens_at"),"请选择开发开始时间")
    ids=data.get("models",[])
    require(isinstance(ids,list) and all(isinstance(m,str) for m in ids) and 2<=len(set(ids))==len(ids)<=rules.MAX_SEATS,
            "请从名单勾选 2 至 24 个不同模型")
    for m in ids:
        require(admin.get_model(conn,m)["status"]=="active","名单中有已停用的模型")
    options={"d1":p,"d1_test":test,"d1_dev":dev,"d1_game":"starfield-1"}
    if data.get("stage_plan") is not None:
        require(kind not in ("major","play_in","challenge"),"此类赛事沿用原资格流程，请选择月度、季度、邀请或特别赛")
        options["d12"],_=d12.plan(data["stage_plan"],ids)
    if kind=="major":
        opts=data.get("major",{})
        require(isinstance(opts,dict) and set(opts)<={"major_direct","major_qualifying","major_qualifying_format",
                    "major_playoff_format"},"Major 字段无效")
        for key,minimum in (("major_direct",0),("major_qualifying",1)):
            if key in opts:
                rules.integer(opts[key],minimum,rules.MAX_SEATS)
        options.update(opts,entrant_count=len(ids))
        options["d1_selected"]=ids
    else:
        options["entrants"]=ids
    if data.get("turns") is not None:
        options["turns"]=rules.match_turns(data["turns"],"turns（每局回合上限）")
    cfg=rules.active(conn)["config"]
    season=admin.timestamp(data.get("starts_at")).astimezone(rules.ZoneInfo(cfg["timezone"])).year
    final_count=len(ids)
    if kind=="major":
        rules.major_limits({**cfg,**{k:options[k] for k in ("major_direct","major_qualifying") if k in options}},options)
        final_count=opts.get("major_direct",cfg["major_direct"])+opts.get("major_qualifying",cfg["major_qualifying"])
    if "d12" not in options:
        formats.validate_size(p,final_count)
    event=admin.event_write(conn,{"kind":kind,"name":data.get("name"),"starts_at":data["starts_at"],"season":season,
                            "options":options,"automatically_start":False},actor,old)
    return event


def readiness(conn,data,actor):
    """只在保存点内校验赛事，返回具体问题并回滚预检写入。"""
    class Checked(Exception):
        pass
    issues=[]
    try:
        with conn.transaction():
            old=competition.find_event(conn,admin.identifier(data["id"])) if data.get("id") else None
            event=write(conn,data,actor,old)
            try:
                competition.selection(conn,event)
            except ArenaError as exc:
                issues.append(str(exc))
            raise Checked
    except Checked:
        return {"issues":issues}
    except ArenaError as exc:
        return {"issues":[str(exc)]}


def operate(conn,action,p,actor):
    if action in ("d1.create","d1.edit"):
        old=competition.find_event(conn,admin.identifier(p.get("id"))) if action.endswith("edit") else None
        return old,write(conn,p,actor,old)
    event=competition.find_event(conn,admin.identifier(p.get("id")))
    if action=="d1.start_development":
        require(event["options"].get("d1_dev") and event["status"]=="draft","请先保存赛事草稿",409)
        require(not conn.execute("SELECT 1 FROM live_session WHERE event_id=%s",(event["id"],)).fetchone(),
                "该赛事已经安排开发场次",409)
        version=rules.active(conn)["version"]
        options={**event["options"],"d1_rule":version}
        event=conn.execute("UPDATE event SET options=%s WHERE id=%s RETURNING *",(db.jsonb(options),event["id"])).fetchone()
        admin.actor_event(conn,event,actor)
        dev={**options["d1_dev"],"event_id":event["id"],"name":event["name"]}
        scene=live.create(conn,dev,wizard=True)
        return None,live.operation(conn,"live.arm",{"id":scene["id"]})[1]
    if action=="d1.promote":
        require(event["status"]=="running","只有结算中的赛事可选晋级者",409)
        stage=conn.execute("""SELECT * FROM stage WHERE event_id=%s AND NOT complete AND config->>'format'='d1'
             AND state->>'awaiting_selection'='true' FOR UPDATE""",(event["id"],)).fetchone()
        require(stage and "advanced" not in stage["state"],"赛事暂未等待人工晋级",409)
        state=stage["state"]
        ids=p.get("models")
        require(isinstance(ids,list) and all(isinstance(m,str) for m in ids) and len(set(ids))==len(ids)==state["policy"]["advance"]
                and set(ids)<=set(state["ranking"]),"晋级名单或人数无效")
        updated={**state,"advanced":[m for m in state["ranking"] if m in ids]}
        formats.save(conn,event,stage["name"],updated)
        require(competition.advance_event(conn,event),"无法结算赛事",409)
        admin.actor_event(conn,competition.find_event(conn,event["id"]),actor)
        return {"ranking":state["ranking"]},{"advanced":updated["advanced"]}
    raise ArenaError("未知 D1 操作",404)


def metadata(conn):
    from .d1_rules import mode
    from . import project
    return {"formats":formats.FORMATS,"format_defaults":formats.DEFAULT,"development_defaults":DEVELOPMENT,
            "codex_service":codex_link.SERVICE,
            "approval_mode":mode(),"tools":policy.capabilities(),
            "documents":[{"id":k,"title":v["title"]} for k,v in d11_docs.CATALOG.items()],"games":[{"id":"starfield-1","name":"星域争夺","instructions":project.INSTRUCTIONS}],
            "d12":{"engine":game_multi.VERSION,"max_players":game_multi.MAX_PLAYERS,"max_games":d12.MAX_GAMES},
            "providers":list(conn.execute("""SELECT service,protocol,updated_at,
                       updated_at>clock_timestamp()-interval '45 seconds' AS loaded FROM d1_provider_status ORDER BY service""")),
            "drafts":list(conn.execute("SELECT * FROM rule_draft ORDER BY updated_at DESC LIMIT 100")),
            "promotions":list(conn.execute("""SELECT e.id,e.name,s.state->'ranking' AS ranking,s.state->'records' AS records,
                   s.state->'policy'->'advance' AS count FROM stage s JOIN event e ON e.id=s.event_id
                   WHERE e.status='running' AND NOT s.complete AND s.state->>'awaiting_selection'='true' AND NOT s.state ? 'advanced'
                   ORDER BY e.starts_at,e.id"""))}
