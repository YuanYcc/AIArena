"""超级管理员指令。预览按同一业务函数演算，提交绑定数据库修订号。"""
import base64
import hashlib
import hmac
import json
import re
import secrets
import struct
import time
from datetime import datetime, timezone

from . import codex_link, competition as league, rules
from .db import audit, bump, canonical, jsonb, revision, sha, store_blob, uid
from .errors import ArenaError, require

NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}\Z")
EVENT_NAMES = {"monthly":"月度赛","quarterly":"季度赛","major":"Major",
               "challenge":"挑战赛","special":"特别赛","invitational":"邀请赛"}


def key(value):
    return sha(value.encode())


def password_hash(value, salt=None):
    salt=secrets.token_bytes(16) if salt is None else salt
    digest=hashlib.scrypt(value.encode(),salt=salt,n=2**14,r=8,p=1,dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def login_key_matches(value, stored):
    if stored.startswith("scrypt$"):
        _,salt,_=stored.split("$")
        return hmac.compare_digest(stored,password_hash(value,bytes.fromhex(salt)))
    return len(value)==43 and hmac.compare_digest(stored,key(value))


def initialize_password_admin(conn,ident,password,otp,*,totp_required):
    require(isinstance(password,str) and 8<=len(password)<=256,"密码需要 8–256 个字符")
    created=conn.execute("""INSERT INTO admin_user(id,key_hash,totp_secret,totp_required) VALUES (%s,%s,%s,%s)
                            ON CONFLICT(id) DO NOTHING RETURNING id""",
                         (ident,password_hash(password),otp,totp_required)).fetchone()
    require(created,"该管理员已存在，原账户和凭据已保留",409)
    audit(conn,"operator","admin.initialize","初始化密码管理账户",None,{"id":ident,"totp_required":totp_required})


def totp(secret, when=None):
    counter=int(time.time() if when is None else when)//30
    raw=base64.b32decode(secret+"="*(-len(secret)%8))
    digest=hmac.digest(raw,struct.pack(">Q",counter),"sha1")
    offset=digest[-1]&15
    return f"{(int.from_bytes(digest[offset:offset+4],'big')&0x7fffffff)%1_000_000:06d}"


def check_otp(secret, value):
    now=time.time()
    return isinstance(value,str) and any(hmac.compare_digest(totp(secret,now+30*shift),value)
                                         for shift in (-1,0,1))


def text(value,max_length=160):
    require(isinstance(value,str) and 1<=len(value.strip())<=max_length,"文字长度无效")
    return value.strip()


def identifier(value):
    require(isinstance(value,str) and NAME.fullmatch(value),"标识无效")
    return value


def timestamp(value):
    try:
        when=datetime.fromisoformat(value)
        require(when.tzinfo is not None,"时间必须包含时区")
        return when
    except (ValueError,TypeError):
        raise ArenaError("日期无效") from None


def get_model(conn,model_id):
    row=conn.execute("SELECT * FROM model WHERE id=%s",(identifier(model_id),)).fetchone()
    require(row,"模型不存在",404)
    return row


def actor_event(conn,event,actor):
    conn.execute("INSERT INTO event_history(event_id,document,actor) VALUES (%s,%s,%s)",
                 (event["id"],jsonb(event),actor))
    return event


def enqueue_build(conn,model,source,prompt_hash=None,started_at=None,version_id=None):
    require(isinstance(source,str) and 0<len(source.encode())<=128*1024,"源码须为不超过 128 KiB 的单文件 C++")
    body=store_blob(conn,source.encode())
    build_id=uid()
    conn.execute("""INSERT INTO bot_build(id,model_id,version_id,source_hash,prompt_hash,started_at)
         VALUES (%s,%s,%s,%s,%s,COALESCE(%s,clock_timestamp()))""",
         (build_id,model["id"],version_id or model["current_version"],body,prompt_hash,started_at))
    conn.execute("INSERT INTO job(id,kind,target,payload) VALUES (%s,'build',%s,%s)",
                 (uid(),build_id,jsonb({"hash":body})))
    return {"id":build_id,"source_hash":body,"model_id":model["id"],"status":"queued"}


def register_codex_model(conn,p,actor,reason):
    provider=text(p.get("provider_model"),160)
    existing=conn.execute("""SELECT * FROM model WHERE service=%s AND provider_model=%s
                            ORDER BY id LIMIT 2""",(codex_link.SERVICE,provider)).fetchall()
    require(len(existing)<=1,"该 Codex 模型已有多条参赛记录，请在模型管理中核对",409)
    if existing:
        return existing[0],existing[0]
    name=text(p.get("name"))
    slug=re.sub(r"[^a-z0-9]+","-",provider.lower()).strip("-")[:40]
    ident=f"codex-{slug+'-' if slug else ''}{sha(provider.encode())[:12]}"
    require(not conn.execute("SELECT 1 FROM model WHERE id=%s",(ident,)).fetchone(),"生成的参赛标识已被使用",409)
    return model_action(conn,"model.add",{"id":ident,"name":name,"vendor":"OpenAI","family":name,
                       "tier":"Codex","version":provider,"service":codex_link.SERVICE,"provider_model":provider},actor,reason)


def model_action(conn,action,p,actor,reason):
    model_id=identifier(p.get("id"))
    if action=="model.add":
        before=None
        version=uid()
        service=p.get("service") or None
        provider=text(p.get("provider_model"),200) if service else None
        if service:
            identifier(service)
        conn.execute("""INSERT INTO model(id,name,vendor,family,tier,service,provider_model,current_version)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                     (model_id,text(p.get("name")),text(p.get("vendor")),text(p.get("family")),
                      text(p.get("tier")),service,provider,version))
        conn.execute("INSERT INTO model_version(id,model_id,label) VALUES (%s,%s,%s)",
                     (version,model_id,text(p.get("version"))))
    else:
        before=get_model(conn,model_id)
        if action=="model.status":
            require(p.get("status") in ("active","banned","retired"),"无效模型状态")
            conn.execute("UPDATE model SET status=%s WHERE id=%s",(p["status"],model_id))
        elif action=="model.profile":
            bio=p.get("bio","")
            require(isinstance(bio,str) and len(bio)<=1500,"公开简介最多 1500 字")
            conn.execute("UPDATE model SET bio=%s WHERE id=%s",(bio.strip(),model_id))
        elif action=="model.provider":
            service=p.get("service") or None
            effort=p.get("provider_effort") or None
            require(effort is None or service==codex_link.SERVICE,"推理等级适用于 Codex 连接")
            conn.execute("UPDATE model SET service=%s,provider_model=%s,provider_effort=%s WHERE id=%s",
                         (identifier(service) if service else None,text(p.get("provider_model"),200) if service else None,
                          identifier(effort) if effort else None,model_id))
        elif action=="model.upgrade":
            ver=uid()
            conn.execute("INSERT INTO model_version(id,model_id,label) VALUES (%s,%s,%s)",
                         (ver,model_id,text(p.get("version"))))
            provider=text(p["provider_model"],200) if p.get("provider_model") else None
            conn.execute("""UPDATE model SET current_version=%s,provider_model=coalesce(%s,provider_model),
                            provider_effort=CASE WHEN %s::text IS NULL OR %s=provider_model THEN provider_effort END WHERE id=%s""",
                         (ver,provider,provider,provider,model_id))
            cfg=rules.active(conn)["config"]
            require(type(p.get("waived",False)) is bool,"豁免标志无效")
            if not p.get("waived") and rules.number(cfg["upgrade_penalty"]):
                local=datetime.now(timezone.utc)
                season=rules.integer(p.get("season",local.year),2000,2200)
                period=rules.integer(p.get("half",rules.half(local,cfg)),1,2)
                league.credit(conn,model_id,season,period,cfg["upgrade_scope"],None,
                              -rules.number(cfg["upgrade_penalty"]),actor,reason,"upgrade:"+ver)
        else:
            raise ArenaError("未知模型操作",404)
    return before,get_model(conn,model_id)


def save_rules(conn,cfg,actor):
    version=conn.execute("INSERT INTO rules(config,actor) VALUES (%s,%s) RETURNING version",
                         (jsonb(rules.validate(cfg)),actor)).fetchone()["version"]
    conn.execute("""INSERT INTO active_rules(singleton,version) VALUES (true,%s)
      ON CONFLICT(singleton) DO UPDATE SET version=excluded.version""",(version,))
    return rules.active(conn)


def event_options(p):
    require(isinstance(p,dict) and set(p)<={"entrants","format","seeds","turns","entrant_count",
             "major_direct","major_qualifying","major_qualifying_format","major_playoff_format",
             "d1","d1_test","d1_dev","d1_game","d1_rule","d1_selected","d12"},"赛事选项无效")
    if any(k.startswith("d1") for k in p):
        from . import d1,formats
        require(isinstance(p.get("d1"),dict) and p.get("d1_game")=="starfield-1" and type(p.get("d1_test")) is bool,"D1 赛事字段无效")
        p={**p,"d1":formats.validate(p["d1"]),"d1_dev":d1.dev_options(p.get("d1_dev",{}))}
        if "d1_rule" in p:
            rules.integer(p["d1_rule"],1,2**63-1)
        if "d1_selected" in p:
            require(isinstance(p["d1_selected"],list),"Major 勾选名单无效")
            for m in p["d1_selected"]:
                identifier(m)
    if "entrants" in p:
        require(isinstance(p["entrants"],list) and 2<=len(p["entrants"])<=rules.MAX_SEATS,"名单数量无效")
        for item in p["entrants"]:
            identifier(item)
        require(len(set(p["entrants"]))==len(p["entrants"]),"名单重复")
    if "d12" in p:
        from . import d12
        p={**p,"d12":d12.plan(p["d12"],p.get("entrants"))[0]}
    for key in ("format","major_qualifying_format","major_playoff_format"):
        if key in p:
            require(p[key] in ("round_robin","knockout"),"赛制无效")
    for key,low,high in (("entrant_count",2,rules.MAX_SEATS),("major_direct",0,rules.MAX_SEATS-1),("major_qualifying",1,rules.MAX_SEATS)):
        if key in p:
            rules.integer(p[key],low,high)
    require("entrants" not in p or "entrant_count" not in p or len(p["entrants"])==p["entrant_count"],
            "名单与参赛数不同")
    if "seeds" in p:
        rules.field_integer(p["seeds"],1,10,"options.seeds（种子数）")
    if "turns" in p:
        rules.match_turns(p["turns"],"options.turns（每局回合上限）")
    return p


def event_write(conn,p,actor,event=None,parent=None):
    kind=p.get("kind",event["kind"] if event else None)
    require(kind in rules.KINDS,"赛事类型无效")
    name=text(p.get("name",event["name"] if event else None))
    starts=timestamp(p["starts_at"]) if "starts_at" in p else event["starts_at"] if event else timestamp(None)
    season=rules.integer(p.get("season",event["season"] if event else starts.year),2000,2200)
    options=event_options(p.get("options",event["options"] if event else {}))
    require("d12" not in options or kind in ("monthly","quarterly","invitational","special"),"此赛事类型不支持自定义阶段")
    require(not options.get("d1_test") or kind in ("invitational","special"),"测试赛只能使用邀请或特别赛")
    auto=p.get("automatically_start",event["automatically_start"] if event else False)
    require(type(auto) is bool,"自动开赛标志无效")
    if kind=="major":
        require("entrants" not in options and "format" not in options,
                "Major 请配置资格或使用 Major 赛制字段")
        config=rules.active(conn)["config"]
        rules.major_limits(config,options)
    else:
        require(not any(k.startswith("major_") for k in options),"Major 专用选项不可用于其他赛制")
    if event:
        require(not event["archived_at"],"已归档赛事不可编辑",409)
        require(event["status"]=="draft","请先解锁草稿，已赛赛事可以重办",409)
        require(not conn.execute("SELECT 1 FROM live_session WHERE event_id=%s",(event["id"],)).fetchone(),"开发已确认，赛事配置已冻结",409)
        row=conn.execute("""UPDATE event SET name=%s,kind=%s,season=%s,starts_at=%s,options=%s,
                             automatically_start=%s WHERE id=%s RETURNING *""",
                         (name,kind,season,starts,jsonb(options),auto,event["id"])).fetchone()
    else:
        row=conn.execute("""INSERT INTO event(id,name,kind,season,starts_at,options,parent_id,automatically_start)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                         (uid(),name,kind,season,starts,jsonb(options),parent,auto)).fetchone()
        from . import cost
        row=cost.freeze_event(conn,row)
    return actor_event(conn,row,actor)


def execute_event(conn,action,p,actor):
    if action=="event.add":
        return None,event_write(conn,p,actor)
    if action=="event.calendar":
        cfg=rules.active(conn)["config"]
        year=rules.integer(p.get("season"),2000,2200)
        rows=[]
        for kind in ("monthly","quarterly","major"):
            for month in cfg["calendar"][kind]:
                row=conn.execute("""INSERT INTO event(id,natural_key,season,name,kind,starts_at)
                     SELECT %s,%s,%s,%s,%s,%s WHERE NOT EXISTS
                       (SELECT 1 FROM event_deletion WHERE natural_key=%s)
                     ON CONFLICT(natural_key) DO NOTHING RETURNING *""",
                     (uid(),f"{year}:{kind}:{month}",year,f"{year}年{month}月{EVENT_NAMES[kind]}",
                      kind,rules.date_in_zone(year,month,kind,cfg),f"{year}:{kind}:{month}")).fetchone()
                if row:
                    from . import cost
                    rows.append(actor_event(conn,cost.freeze_event(conn,row),actor))
        return None,rows
    event=league.find_event(conn,identifier(p.get("id")))
    event_id=event["id"]
    if action=="event.edit":
        return event,event_write(conn,p,actor,event)
    if action=="event.restore":
        version=rules.integer(p.get("version"),1,2**63-1)
        history=conn.execute("SELECT document FROM event_history WHERE event_id=%s AND id=%s",
                             (event_id,version)).fetchone()
        require(history and history["document"]["status"]=="draft","仅能还原指定草稿版本",409)
        document=history["document"]
        data={field:document[field] for field in ("name","kind","season","starts_at","options","automatically_start")}
        return event,event_write(conn,data,actor,event)
    if action=="event.rerun":
        require(event["status"] in ("complete","cancelled","terminated"),"仅能重办结束的赛事")
        fields={name:event[name] for name in ("season","kind","name","options")}
        return event,event_write(conn,{**fields,"name":event["name"]+" · 重办",**p},actor,parent=event_id)
    status=event["status"]
    if action=="event.lock" and status=="draft":
        require(not event["options"].get("d1_dev"),"D1 赛事须先在赛事向导确认开发",409)
        row=league.freeze(conn,event)
    elif action=="event.start":
        row=league.start(conn,event)
    elif action=="event.unlock" and status in ("locked","complete","cancelled","terminated") and event["sealed"]:
        require(status!="locked" or not event["options"].get("d1") or event["options"].get("d1_test"),"D1 正式赛锁定后不可改赛制，请取消后另建",409)
        row=conn.execute("""UPDATE event SET sealed=false,status=%s,
           rules_version=CASE WHEN status='locked' THEN NULL ELSE rules_version END,
           snapshot=CASE WHEN status='locked' THEN NULL ELSE snapshot END WHERE id=%s RETURNING *""",
           ("draft" if status=="locked" else status,event_id)).fetchone()
    elif action=="event.lock" and status in ("complete","cancelled","terminated") and not event["sealed"]:
        row=conn.execute("UPDATE event SET sealed=true WHERE id=%s RETURNING *",(event_id,)).fetchone()
    elif action=="event.pause" and status=="running":
        row=conn.execute("UPDATE event SET status='paused' WHERE id=%s RETURNING *",(event_id,)).fetchone()
    elif action=="event.resume" and status=="paused":
        row=conn.execute("UPDATE event SET status='running' WHERE id=%s RETURNING *",(event_id,)).fetchone()
    elif action in ("event.cancel","event.terminate"):
        allowed={"event.cancel":("draft","locked","running","paused"),
                 "event.terminate":("running","paused")}[action]
        require(status in allowed,"当前状态无法执行该操作",409)
        from .event_management import stop_tasks
        stop_tasks(conn,event_id)
        row=conn.execute("UPDATE event SET status=%s,execution=execution+1 WHERE id=%s RETURNING *",
                         ("terminated" if action=="event.terminate" else "cancelled",event_id)).fetchone()
        if event["kind"]=="play_in":
            from . import allocation
            allocation.review_cancelled(conn,event_id,actor)
    else:
        raise ArenaError("当前赛事状态无法执行该操作",409)
    return event,actor_event(conn,row,actor)


def score_key(conn,row):
    model=identifier(row.get("model_id"))
    get_model(conn,model)
    scope=row.get("scope")
    require(scope in ("event","half","year","season"),"积分范围无效")
    event_id=row.get("event_id") if scope=="event" else None
    if event_id:
        event=league.find_event(conn,identifier(event_id))
        require(not event["sealed"],"请先主动解锁历史赛事",409)
        return model,event["season"],rules.half(event["starts_at"],league.config_for(conn,event)),scope,event_id
    require(scope!="event","请选择赛事")
    return model,rules.integer(row.get("season"),2000,2200),rules.integer(row.get("half",1),1,2),scope,None


def balance(conn,k):
    model,season,half,scope,event_id=k
    cfg=rules.active(conn)["config"]
    if scope=="event":
        query="AND event_id=%s"
        args=[event_id]
    elif scope=="half":
        query="AND half=%s AND scope<>'year'"
        args=[half]
    elif scope=="year":
        query="" if cfg["half_into_year"] else "AND scope<>'half'"
        args=[]
    else:
        query="AND scope='season'"
        args=[]
    return conn.execute("SELECT coalesce(sum(delta),0) AS n FROM score WHERE model_id=%s AND season=%s "+query,
                        (model,season,*args)).fetchone()["n"]


def score_adjust(conn,p,actor,reason):
    entries=p.get("entries")
    require(isinstance(entries,list) and 1<=len(entries)<=100,"批量须含 1–100 项")
    before=[]
    after=[]
    for entry in entries:
        k=score_key(conn,entry)
        now=balance(conn,k)
        amount=rules.number(entry.get("amount"))
        mode=entry.get("mode")
        require(mode in ("add","subtract","set"),"积分操作无效")
        if mode=="subtract":
            require(amount>=0,"扣分量须为非负")
        delta=amount-now if mode=="set" else -amount if mode=="subtract" else amount
        before.append({"model_id":k[0],"balance":now})
        ledger=league.credit(conn,*k,delta,actor,reason)
        after.append({"ledger":ledger,"balance":balance(conn,k)})
    return before,after


def preview_impact(conn,season):
    if not season:
        return None
    ranks={name:[(r["id"],r["rank"],str(r["points"])) for r in league.ranking(conn,season,half)]
           for name,half in (("年度",None),("上半年度",1),("下半年度",2))}
    major=list(conn.execute("SELECT id,name,status,sealed,starts_at,snapshot,season,kind,options,rules_version FROM event WHERE season=%s AND kind='major' AND status NOT IN ('cancelled','terminated')",(season,)))
    majors=[{"id":e["id"],"name":e["name"],"sealed":e["sealed"],
             "qualification":league.visible_qualification(conn,e)}
            for e in major]
    return {"ranks":ranks,"major":majors}


def operation(conn,action,p,actor,reason):
    if action in ("event.delete","event.archive","live.archive"):
        from . import event_management
        return event_management.operate(conn,action,p,actor)
    if action.startswith("rule_draft."):
        from . import d1_rules
        return d1_rules.operate(conn,action,p,actor)
    if action.startswith("d1."):
        from . import d1
        return d1.operate(conn,action,p,actor)
    if action.startswith("live."):
        from . import live
        return live.operation(conn,action,p)
    if action=="model.register_codex":
        return register_codex_model(conn,p,actor,reason)
    if action=="model.release":
        model=get_model(conn,p.get("id"))
        label=text(p.get("version"))
        when=timestamp(p.get("activates_at"))
        require(not conn.execute("SELECT 1 FROM model_version WHERE model_id=%s AND label=%s",(model["id"],label)).fetchone(),"版本已存在",409)
        waived=p.get("waived",False)
        require(type(waived) is bool,"扣分豁免无效")
        row=conn.execute("""INSERT INTO model_release(id,model_id,label,provider_model,activates_at,season,waived)
            VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (uid(),model["id"],label,text(p["provider_model"],200) if p.get("provider_model") else None,
             when,rules.integer(p.get("season"),2000,2200),waived)).fetchone()
        return None,row
    if action=="model.cancel_release":
        row=conn.execute("SELECT * FROM model_release WHERE id=%s",(identifier(p.get("id")),)).fetchone()
        require(row and row["status"] in ("scheduled","review"),"该升级无法取消",409)
        after=conn.execute("UPDATE model_release SET status='cancelled' WHERE id=%s RETURNING *",(row["id"],)).fetchone()
        return row,after
    if action.startswith("model."):
        return model_action(conn,action,p,actor,reason)
    if action.startswith("event."):
        return execute_event(conn,action,p,actor)
    if action=="rules.save":
        from . import d1_rules
        d1_rules.guard_legacy(actor)
        before=rules.active(conn)
        return before,save_rules(conn,p.get("config"),actor)
    if action=="rules.restore":
        from . import d1_rules
        d1_rules.guard_legacy(actor)
        version=rules.integer(p.get("version"),1,2**63-1)
        row=conn.execute("SELECT config FROM rules WHERE version=%s",(version,)).fetchone()
        require(row,"规则版本不存在",404)
        return rules.active(conn),save_rules(conn,rules.legacy_to_current(row["config"]),actor)
    if action.startswith("seat_allocation."):
        from . import allocation
        return allocation.operation(conn,action,p,actor)
    if action=="seat.assign":
        cfg=rules.active(conn)["config"]
        season=rules.integer(p.get("season"),2000,2200)
        half=rules.integer(p.get("half",league.default_seat_half(season,cfg)),1,2)
        pos=rules.integer(p.get("position"),1,rules.league_size(cfg))
        before=conn.execute("SELECT * FROM seat WHERE season=%s AND half=%s AND position=%s",
                            (season,half,pos)).fetchone()
        model=p.get("model_id")
        conn.execute("DELETE FROM seat WHERE season=%s AND half=%s AND position=%s",(season,half,pos))
        if model:
            require(get_model(conn,model)["status"]=="active","仅可分配有效模型")
            conn.execute("DELETE FROM seat WHERE season=%s AND half=%s AND model_id=%s",(season,half,model))
            conn.execute("INSERT INTO seat(season,half,position,model_id) VALUES (%s,%s,%s,%s)",
                         (season,half,pos,model))
        protect=p.get("protect",False)
        require(type(protect) is bool,"席位保护无效")
        if protect:
            conn.execute("INSERT INTO protected_seat(season,half,position) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                         (season,half,pos))
        else:
            conn.execute("DELETE FROM protected_seat WHERE season=%s AND half=%s AND position=%s",(season,half,pos))
        return before,{"season":season,"half":half,"position":pos,"model_id":model,"protected":protect}
    if action=="seat.challenger":
        season=rules.integer(p.get("season"),2000,2200)
        model=get_model(conn,p.get("model_id"))
        before=conn.execute("SELECT * FROM challenger WHERE season=%s AND model_id=%s",(season,model["id"])).fetchone()
        if p.get("remove") is True:
            conn.execute("DELETE FROM challenger WHERE season=%s AND model_id=%s",(season,model["id"]))
            return before,None
        half=league.default_seat_half(season,rules.active(conn)["config"])
        require(model["status"]=="active" and not conn.execute(
            "SELECT 1 FROM seat WHERE season=%s AND half=%s AND model_id=%s",
            (season,half,model["id"])).fetchone(),"挑战者须为有效的当期非正式席位模型")
        rank=rules.integer(p.get("rank"),1,10000)
        row=conn.execute("""INSERT INTO challenger VALUES (%s,%s,%s)
          ON CONFLICT(season,model_id) DO UPDATE SET ranking=excluded.ranking RETURNING *""",
          (season,model["id"],rank)).fetchone()
        return before,row
    if action=="score.adjust":
        return score_adjust(conn,p,actor,reason)
    if action=="score.reverse":
        ident=rules.integer(p.get("id"),1,2**63-1)
        row=conn.execute("SELECT * FROM score WHERE id=%s",(ident,)).fetchone()
        require(row,"积分流水不存在",404)
        if row["event_id"]:
            require(not league.find_event(conn,row["event_id"])["sealed"],"请先解锁赛事",409)
        require(not conn.execute("SELECT 1 FROM score WHERE reverses=%s",(ident,)).fetchone(),"该流水已撤销",409)
        new=league.credit(conn,*(row[k] for k in ("model_id","season","half","scope","event_id")),
                          -row["delta"],actor,reason,reverses=ident)
        return row,new
    if action=="qualification.override":
        event=league.find_event(conn,identifier(p.get("id")))
        require(event["kind"]=="major" and event["status"]=="draft","仅能修改未锁定 Major 的资格")
        before=league.qualification(conn,event,league.config_for(conn,event))
        if p.get("clear") is True:
            conn.execute("DELETE FROM qualification_override WHERE event_id=%s",(event["id"],))
            return before,league.qualification(conn,event,league.config_for(conn,event))
        direct,group=p.get("direct"),p.get("qualifying")
        cfg=league.config_for(conn,event)
        require(isinstance(direct,list) and isinstance(group,list) and len(direct)==cfg["major_direct"]
                and cfg["major_qualifying"]<=len(group)<=rules.major_limits(cfg,event["options"])-len(direct),"晋级数量无效")
        half=rules.season_seat_half(event["starts_at"],cfg)
        official={r["id"] for r in league.ranking(conn,event["season"],official=True,seat_half=half)}
        for model in direct+group:
            require(isinstance(model,str) and model in official,"名单含停用或无当期正式席位的模型")
        require(len(set(direct+group))==len(direct)+len(group),"晋级名单重复")
        conn.execute("""INSERT INTO qualification_override(event_id,direct,qualifying,actor) VALUES (%s,%s,%s,%s)
          ON CONFLICT(event_id) DO UPDATE SET direct=excluded.direct,qualifying=excluded.qualifying,actor=excluded.actor,
          updated_at=clock_timestamp()""",(event["id"],jsonb(direct),jsonb(group),actor))
        return before,{"direct":direct,"qualifying":group}
    if action=="bot.submit":
        return None,enqueue_build(conn,get_model(conn,p.get("id")),p.get("source"))
    if action=="result.correct":
        fixture=identifier(p.get("id"))
        match=conn.execute("SELECT * FROM fixture WHERE id=%s",(fixture,)).fetchone()
        require(match,"比赛不存在",404)
        require(not match["series_id"],"D1.2 原始多人赛果不可用 1v1 胜方覆盖，请通过审计积分调整",409)
        event=league.find_event(conn,match["event_id"])
        require(not event["sealed"] and event["status"]=="complete","请先解锁已完成赛事",409)
        before=conn.execute("SELECT * FROM result WHERE fixture_id=%s",(fixture,)).fetchone()
        require(before,"原始赛果不存在",404)
        winner=p.get("winner")
        require(winner is None or type(winner) is int and winner in (0,1),"有效胜方为 0、1 或空值")
        after=conn.execute("""INSERT INTO result_revision(fixture_id,winner,reason,actor)
                        VALUES (%s,%s,%s,%s) RETURNING *""",(fixture,winner,reason,actor)).fetchone()
        stages=conn.execute("SELECT * FROM stage WHERE event_id=%s AND name=%s",(event["id"],match["stage_name"])).fetchone()
        if (stages["config"]["format"]=="round_robin" and match["stage_name"]=="main"):
            order=[r["id"] for r in league.tally(conn,event,stages)]
            prior=stages["state"]["ranking"]
            stages["state"]["ranking"]=order
            conn.execute("UPDATE stage SET state=%s WHERE event_id=%s AND name='main'",(jsonb(stages["state"]),event["id"]))
            league.apply_points(conn,event,order,prior=prior,correction=after["id"],actor=actor)
        return before,after
    if action=="job.retry":
        ident=identifier(p.get("id"))
        before=conn.execute("SELECT id,kind,target,state,attempt,error FROM job WHERE id=%s",(ident,)).fetchone()
        require(before and before["state"]=="failed","没有可重试的失败任务",409)
        conn.execute("UPDATE job SET state='queued',owner=NULL,lease_until=NULL,not_before=clock_timestamp(),error=NULL WHERE id=%s",(ident,))
        return before,{"id":ident,"state":"queued"}
    if action=="cost.rates":
        from . import cost
        return cost.update(conn,p.get("config"))
    if action=="cost.model_price":
        from . import cost
        return cost.publish_price(conn,p)
    if action=="cost.backfill":
        return None,conn.execute("SELECT arena_backfill_costs() AS updated").fetchone()
    if action=="worker.revoke":
        ident=identifier(p.get("id"))
        before=conn.execute("SELECT id,enabled,last_seen,environment FROM worker WHERE id=%s",(ident,)).fetchone()
        require(before and before["enabled"],"节点不存在或已撤销",409)
        conn.execute("UPDATE worker SET enabled=false WHERE id=%s",(ident,))
        changed=list(conn.execute("""UPDATE job SET state='queued',owner=NULL,lease_until=NULL,progress=NULL
             WHERE owner=%s AND state='leased' RETURNING id,attempt""",(ident,)))
        from .jobs import note
        for job in changed:
            note(conn,job,ident,"revoked")
        return before,{"id":ident,"enabled":False,"requeued":len(changed)}
    if action.startswith("generation."):
        from .generation import admin_batch
        return admin_batch(conn,action,p)
    raise ArenaError("未知管理操作",404)


class PreviewRollback(Exception):
    pass


def make_preview(conn,actor,request):
    action=text(request.get("action"),60)
    reason=text(request.get("reason"),500)
    data=request.get("data")
    require(isinstance(data,dict),"管理参数需为对象")
    if action=="score.adjust" and isinstance(data.get("entries"),list):
        require(all(isinstance(e,dict) for e in data["entries"]),"批量积分项无效")
    version=revision(conn,write=True)
    season=data.get("season")
    if action=="score.adjust" and data.get("entries"):
        season=score_key(conn,data["entries"][0])[1]
    elif action=="score.reverse":
        item=conn.execute("SELECT season FROM score WHERE id=%s",(rules.integer(data.get("id"),1,2**63-1),)).fetchone()
        season=item["season"] if item else None
    if type(season) is not int:
        season=None
    try:
        with conn.transaction():
            impact_before=preview_impact(conn,season)
            before,after=operation(conn,action,data,actor,reason)
            impact_after=preview_impact(conn,season)
            raise PreviewRollback
    except PreviewRollback:
        pass
    ident=uid()
    conn.execute("""INSERT INTO admin_preview(id,actor,revision,payload,expires_at)
                   VALUES (%s,%s,%s,%s,clock_timestamp()+interval '4 minutes')""",
                 (ident,actor,version,jsonb({"action":action,"reason":reason,"data":data})))
    return {"id":ident,"revision":version,"before":before,"after":after,
            "impact_before":impact_before,"impact_after":impact_after,"confirm":"确认"}


def commit_preview(conn,actor,ident,confirm):
    require(confirm=="确认","请输入「确认」")
    version=revision(conn,write=True)
    preview=conn.execute("SELECT *,expires_at>clock_timestamp() AS alive FROM admin_preview WHERE id=%s AND actor=%s",
                         (identifier(ident),actor)).fetchone()
    require(preview,"预览不存在",404)
    if preview["committed"] is not None:
        return preview["committed"]
    require(preview["alive"] and preview["revision"]==version,"预览过期或数据已变化，请重新预览",409)
    req=preview["payload"]
    before,after=operation(conn,req["action"],req["data"],actor,req["reason"])
    audit_id=audit(conn,actor,req["action"],req["reason"],before,after)
    response=json.loads(canonical({"audit_id":audit_id,"after":after}))
    conn.execute("UPDATE admin_preview SET committed=%s WHERE id=%s",(jsonb(response),ident))
    bump(conn)
    return response
