"""按阶段组织系列赛，分批投递冻结清单，并对原始回执独立统计。"""
from collections import defaultdict
from decimal import Decimal
from itertools import combinations
import hashlib
import os
import secrets

from . import db, game_multi, rules
from .errors import require

BATCH=128
MAX_GAMES=1_000_000
INSTRUCTIONS="""星域争夺 v2。使用 C++20 与 <arena.hpp>，通过 arena::run 提交策略。
地图为 13×13。所有 Bot 同时选择 north/south/east/west/wait；只使用观察中的 legal。
同一目标冲突或双方交换位置时，相关移动失败。每个单位采集它到达的晶体。团队共享累计得分。
观察包括 size、positions、scores、crystals、team、teams、teammates、team_scores、out。
队友可基于裁判提供的队伍与棋盘数据协作。禁止外网或赛外通信。
输出 JSON 对象 {"files":{"bot.cpp":"完整文本"}}；可同时包含其他 C++ 源文件和头文件。
"""


def series(value,field="series"):
    require(isinstance(value,dict) and set(value)<={"mode","games","wins"},"比赛局数设置无效")
    mode=value.get("mode","fixed")
    require(mode in ("fixed","bo"),"请选择固定局数或 BO")
    games=rules.field_integer(value.get("games",1),1,MAX_GAMES,field+".games（系列赛总局数）")
    wins=None
    if mode=="bo":
        wins=rules.field_integer(value.get("wins",games//2+1),games//2+1,games,
                                 field+".wins（提前结束胜场，须超过总局数的一半）")
    return {"mode":mode,"games":games,"wins":wins}


def roster(value,entrants,*,minimum=2):
    require(isinstance(value,list) and all(isinstance(x,str) for x in value)
            and minimum<=len(value)<=len(entrants) and len(set(value))==len(value)
            and set(value)<=set(entrants),"阶段名单必须来自赛事参赛模型，且不能重复")
    return value


def teams(value,pool):
    require(isinstance(value,list) and 2<=len(value)<=12,"团队赛至少需要两支队伍")
    output=[]
    for item in value:
        require(isinstance(item,dict) and set(item)=={"name","members"},"队伍设置无效")
        name=item["name"]
        require(isinstance(name,str) and 1<=len(name.strip())<=42,"队名须在 1 至 42 个字符之间")
        members=roster(item["members"],pool)
        require(len(members)<=12,"每支队伍最多 12 个模型")
        output.append({"name":name.strip(),"members":members})
    all_members=[m for item in output for m in item["members"]]
    require(len(all_members)==len(set(all_members)) and set(all_members)==set(pool),"每个参赛模型须恰好加入一支队伍")
    require(len({len(x["members"]) for x in output})==1 and len({x["name"] for x in output})==len(output),
            "团队赛的队伍人数必须相同，队名须唯一")
    return output


def sizes(count,wanted,minimum,field="group_size"):
    group_limit=min(wanted or count,count)
    groups=(count+group_limit-1)//group_limit
    require(count//groups>=minimum,
            f"{field}（每组人数或队伍数）当前值 {wanted}，允许 0–{game_multi.MAX_PLAYERS} 的整数。"
            f"当前 {count} 个参赛方将分成 {groups} 组，每组须至少 {minimum} 个参赛方；填 0 可全员同场")
    return [count//groups+(i<count%groups) for i in range(groups)]


def estimated_stage(stage,count,group_field="group_size"):
    style=stage["style"]
    if style=="round_robin":
        return count*(count-1)//2*stage["series"]["games"]
    if style=="knockout":
        return max(0,count-2)*stage["elimination"]["games"]+stage["final"]["games"]
    return len(sizes(count,stage["group_size"],3 if stage["mode"]=="ffa" else 2,group_field))*stage["series"]["games"]


def plan(value,entrants):
    require(isinstance(entrants,list) and 2<=len(entrants)<=game_multi.MAX_PLAYERS,"D1.2 参赛人数不在裁判支持范围内")
    require(isinstance(value,dict) and set(value)<={"stages","seed","confirmed"},"D1.2 配置无效")
    root=value.get("seed")
    if root not in (None,""):
        require(isinstance(root,str) and root.isascii() and root.isdigit() and len(root)<=20 and int(root)<2**64,
                "固定种子须为 0 至 18446744073709551615 的十进制整数")
        root=str(int(root))
    else:
        root=None
    source=value.get("stages")
    require(isinstance(source,list) and 1<=len(source)<=32,"请选择 1 至 32 个比赛阶段")
    output=[]
    previous_count=len(entrants)
    previous_teams=None
    upper=0
    for i,s in enumerate(source):
        keys={"title","mode","style","entry","models","teams","advance","weight","judge","points",
              "series","elimination","final","group_size"}
        require(isinstance(s,dict) and set(s)<=keys,f"阶段 {i+1} 的字段无效")
        title=s.get("title",f"第 {i+1} 阶段")
        require(isinstance(title,str) and 1<=len(title.strip())<=60,"阶段标题须在 1 至 60 个字符之间")
        mode=s.get("mode","duel")
        style=s.get("style","brawl" if mode=="ffa" else "round_robin")
        permitted={"duel":("round_robin","knockout"),"ffa":("brawl",),"team":("round_robin","knockout","brawl")}
        require(isinstance(mode,str) and style in permitted.get(mode,()),"此比赛模式不支持该赛制")
        entry=s.get("entry","all")
        require(entry in ("all","selected","previous") and (entry!="previous" or i>0),"首阶段不能使用上阶段晋级名单")
        pool=roster(s.get("models"),entrants) if entry=="selected" else list(entrants)
        count=previous_count if entry=="previous" else len(pool)
        side_count=count
        team_list=[]
        if mode=="team":
            if entry=="previous":
                require(previous_teams is not None,"按上一轮晋级进入团队阶段时，上一阶段须按完整队伍晋级")
                team_list=previous_teams
                side_count=count//len(team_list[0]["members"])
            else:
                team_list=teams(s.get("teams"),pool)
                side_count=len(team_list)
        minimum=3 if mode=="ffa" else 2
        require(minimum<=side_count<=game_multi.MAX_PLAYERS,"阶段没有足够的参赛方")
        prefix=f"stages[{i+1}]"
        normal=series(s.get("series",{}),prefix+".series")
        elimination=series(s.get("elimination",s.get("series",{})),prefix+".elimination")
        final=series(s.get("final",s.get("series",{})),prefix+".final")
        if style=="brawl":
            require(normal["mode"]=="fixed","多人混战使用固定局数与排名积分")
        group_size=rules.field_integer(s.get("group_size",0),0,game_multi.MAX_PLAYERS,prefix+".group_size（每组人数或队伍数）") if style=="brawl" else 0
        judge=s.get("judge","score")
        require(judge in ("score","survival"),"请选择比赛胜负判定规则")
        points=s.get("points",[5,3,1])
        require(isinstance(points,list) and 1<=len(points)<=game_multi.MAX_PLAYERS,"排名积分表需有 1 至 24 项")
        points=[rules.integer(x,0,1_000_000) for x in points]
        require(points==sorted(points,reverse=True),"排名积分应按名次从高到低排列")
        advance=rules.field_integer(s.get("advance",side_count),1,side_count,prefix+".advance（晋级人数或队伍数）")
        stage={"title":title.strip(),"mode":mode,"style":style,"entry":entry,"models":pool if entry=="selected" else [],
               "teams":team_list,"advance":advance,"series":normal,"elimination":elimination,"final":final,
               "group_size":group_size,"judge":judge,"points":points,"weight":rules.field_integer(s.get("weight",1),0,1000,prefix+".weight（阶段权重）")}
        upper+=estimated_stage(stage,side_count,prefix+".group_size")
        previous_count=advance*(len(team_list[0]["members"]) if team_list else 1)
        previous_teams=team_list if mode=="team" else None
        output.append(stage)
    cap=int(os.getenv("ARENA_D12_MAX_GAMES","2000000"))
    require(upper<=cap,f"预计上限 {upper:,} 局超过部署上限 {cap:,}，请减少阶段或在服务端调整容量")
    confirmed=value.get("confirmed",False)
    require(type(confirmed) is bool,"大规模任务确认无效")
    require(upper<=500 or confirmed,"预计超过 500 局，请先确认计算规模")
    return {"stages":output,"seed":root,"confirmed":confirmed},upper


def seed(root,*parts):
    return str(int.from_bytes(hashlib.sha256(db.canonical([str(root),*parts])).digest()[:8],"big"))


def estimate_bot_turns(plan,entrants,turns):
    previous=len(entrants)
    bot_games=0
    for stage in plan["stages"]:
        members=(previous if stage["entry"]=="previous" else len(stage["models"]) if stage["entry"]=="selected"
                 else len(entrants))
        size=len(stage["teams"][0]["members"]) if stage["teams"] else 1
        if stage["style"]=="brawl":
            bot_games+=members*stage["series"]["games"]
        else:
            bot_games+=2*size*estimated_stage(stage,members//size)
        previous=stage["advance"]*size
    return bot_games*turns


def stage_players(event,index,previous):
    cfg=event["options"]["d12"]["stages"][index]
    members=(previous if cfg["entry"]=="previous" else cfg["models"] if cfg["entry"]=="selected"
             else event["snapshot"]["entrants"])
    if cfg["teams"]:
        return [{"id":"team-"+str(i+1),**team} for i,team in enumerate(cfg["teams"]) if set(team["members"])<=set(members)]
    return [{"id":m,"name":m,"members":[m]} for m in members]


def schedule(conn,event,stage,sides,round_no):
    p=stage["config"]
    if p["style"]=="knockout":
        bye_count=2**((len(sides)-1).bit_length())-len(sides)
        byes=sides[:bye_count]
        remaining=sides[bye_count:]
        middle=len(remaining)//2
        groups=list(zip(remaining[:middle],reversed(remaining[middle:])))
        spec=p["final"] if len(sides)==2 else p["elimination"]
    elif p["style"]=="round_robin":
        groups=list(combinations(sides,2))
        byes=[]
        spec=p["series"]
    else:
        byes=[]
        spec=p["series"]
        # 对固定种子稳定地分组，不按模型提交或调用速度分组。
        sizes_for_groups=sizes(len(sides),p["group_size"],3 if p["mode"]=="ffa" else 2)
        ordered=sorted(sides,key=lambda side:seed(event["snapshot"]["d12_seed"],p["index"],side["id"]))
        groups=[]
        for size in sizes_for_groups:
            groups.append(ordered[:size])
            ordered=ordered[size:]
    with conn.cursor() as cursor:
        cursor.executemany("""INSERT INTO d12_series(id,event_id,stage_name,execution,round,number,sides,legs,wins_needed)
              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
          [(db.uid(),event["id"],stage["name"],event["execution"],round_no,i,db.jsonb(group),spec["games"],spec["wins"])
           for i,group in enumerate(groups)])
    stage["state"].update(round=round_no,byes=byes)
    conn.execute("UPDATE stage SET state=%s WHERE event_id=%s AND name=%s",
                 (db.jsonb(stage["state"]),event["id"],stage["name"]))


def open_stage(conn,event,index,previous=None):
    cfg=event["options"]["d12"]["stages"][index]
    sides=stage_players(event,index,previous)
    require(len(sides)>=2,"本阶段没有足够的完整参赛队伍")
    stage={"name":f"d12-{index+1:02d}","config":{**cfg,"format":"d12","index":index,
            "entrants":[model for side in sides for model in side["members"]],"sides":sides},
           "state":{"eliminated":[],"started_at":conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"],
                    "budget":estimated_stage(cfg,len(sides))}}
    conn.execute("INSERT INTO stage(event_id,name,config,state) VALUES (%s,%s,%s,%s)",
                 (event["id"],stage["name"],db.jsonb(stage["config"]),db.jsonb(stage["state"])))
    schedule(conn,event,stage,sides,0)
    fill(conn,event,stage)


def start(conn,event):
    root=event["options"]["d12"]["seed"]
    _,budget=plan(event["options"]["d12"],event["snapshot"]["entrants"])
    snapshot={**event["snapshot"],"d12_budget":budget,
              "d12_seed":root if root is not None else str(secrets.randbits(64))}
    event=conn.execute("UPDATE event SET snapshot=%s WHERE id=%s RETURNING *",(db.jsonb(snapshot),event["id"])).fetchone()
    open_stage(conn,event,0)


def manifest(event,stage,family,leg,ident,cfg):
    sides=family["sides"]
    ring=[m for group in zip(*(side["members"] for side in sides),strict=True) for m in group]
    count=len(ring)
    shift=leg%count
    if len(sides)==2 and count>2:
        # 成对地图交换相邻阵营，下一对地图轮换每队内部成员。
        block=leg//2
    else:
        block=leg//count
    ring=ring[shift:]+ring[:shift]
    bots=[event["snapshot"]["builds"][m] for m in ring]
    game_seed=seed(event["snapshot"]["d12_seed"],stage["config"]["index"],family["round"],family["number"],block)
    return {"fixture":ident,"game":game_multi.VERSION,"seed":game_seed,"bots":bots,"sides":sides,
            "judge":stage["config"]["judge"],"turns":event["options"].get("turns",cfg["turns"]),
            "turn_ms":cfg["turn_ms"],"image":bots[0]["sandbox_image"],"d1_scope":event["id"],
            "d1_limit":event["options"]["d1_dev"]["match_parallel"],"d12_series":family["id"]}


def fill(conn,event,stage):
    from .competition import config_for
    pending=conn.execute("""SELECT count(*) AS n FROM fixture
        WHERE event_id=%s AND stage_name=%s AND status='queued' AND series_id IS NOT NULL""",
        (event["id"],stage["name"])).fetchone()["n"]
    window=rules.integer(int(os.getenv("ARENA_D12_BATCH_SIZE",BATCH)),16,4096)
    limit=window-pending
    if limit<=0:
        return False
    families=list(conn.execute("""SELECT * FROM d12_series WHERE event_id=%s AND stage_name=%s AND NOT done
             AND issued<legs AND (wins_needed IS NULL OR issued=played) ORDER BY issued,round,number LIMIT %s FOR UPDATE""",
             (event["id"],stage["name"],limit)))
    if not families:
        return False
    cfg=config_for(conn,event)
    fixtures=[]
    jobs=[]
    changed=[]
    for index,family in enumerate(families):
        share=max(1,limit//(len(families)-index))
        count=1 if family["wins_needed"] is not None else min(share,family["legs"]-family["issued"])
        for leg in range(family["issued"],family["issued"]+count):
            ident=db.uid()
            payload=db.jsonb(manifest(event,stage,family,leg,ident,cfg))
            fixtures.append((ident,event["id"],stage["name"],event["execution"],
                             f"{family['round']}:{family['number']}",leg,payload,family["id"]))
            jobs.append((db.uid(),ident,payload))
        changed.append((count,family["id"]))
        limit-=count
    with conn.cursor() as cursor:
        cursor.executemany("""INSERT INTO fixture(id,event_id,stage_name,execution,grouping,leg,manifest,series_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",fixtures)
        cursor.executemany("INSERT INTO job(id,kind,target,payload) VALUES (%s,'match',%s,%s)",jobs)
        cursor.executemany("UPDATE d12_series SET issued=issued+%s WHERE id=%s",changed)
    return True


def score_points(order,table):
    rank_sizes=defaultdict(int)
    for side in order:
        rank_sizes[side["rank"]]+=1
    return {side["id"]:sum((Decimal(table[i]) if i<len(table) else Decimal(0)
                  for i in range(side["rank"]-1,side["rank"]-1+rank_sizes[side["rank"]])),Decimal(0))
                  /rank_sizes[side["rank"]] for side in order}


def record(conn,event_id,stage_name,series_id,report,manifest):
    family=conn.execute("SELECT * FROM d12_series WHERE id=%s FOR UPDATE",(series_id,)).fetchone()
    p=conn.execute("SELECT config FROM stage WHERE event_id=%s AND name=%s",(event_id,stage_name)).fetchone()["config"]
    standings=report["standings"]
    awarded=score_points(standings,p["points"])
    winners=sum(side["rank"]==1 for side in standings)
    wins=family["wins"]
    points=family["points"]
    scores={m:s for m,s in zip((bot["model"] for bot in manifest["bots"]),report["final"]["scores"],strict=True)}
    rows=[]
    for side in standings:
        first=side["rank"]==1
        win=int(first and winners==1)
        draw=int(first and winners>1)
        ident=side["id"]
        wins[ident]=wins.get(ident,0)+win
        points[ident]=str(Decimal(points.get(ident,"0"))+awarded[ident])
        items=[("model",m,m,scores[m]) for m in side["members"]]
        if p["mode"]=="team":
            items.append(("team",ident,side["name"],side["score"]))
        for kind,entity,name,score in items:
            rows.append((event_id,stage_name,kind,entity,name,win,draw,side["rank"],score,score*score,awarded[ident]))
    played=family["played"]+1
    done=played==family["legs"] or (family["wins_needed"] is not None and max(wins.values())>=family["wins_needed"])
    conn.execute("UPDATE d12_series SET played=%s,wins=%s,points=%s,done=%s WHERE id=%s",
                 (played,db.jsonb(wins),db.jsonb(points),done,series_id))
    with conn.cursor() as cursor:
        cursor.executemany("""INSERT INTO d12_stat(event_id,stage_name,kind,entity,label,matches,wins,draws,
                  rank_sum,score_sum,squared_sum,points)
            VALUES (%s,%s,%s,%s,%s,1,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(event_id,stage_name,kind,entity) DO UPDATE SET matches=d12_stat.matches+1,
            wins=d12_stat.wins+EXCLUDED.wins,draws=d12_stat.draws+EXCLUDED.draws,
            rank_sum=d12_stat.rank_sum+EXCLUDED.rank_sum,score_sum=d12_stat.score_sum+EXCLUDED.score_sum,
            squared_sum=d12_stat.squared_sum+EXCLUDED.squared_sum,points=d12_stat.points+EXCLUDED.points""",rows)


def statistics(conn,event_id,name,kind=None):
    return list(conn.execute("""SELECT entity,label,kind,matches,wins,draws,points,score_sum AS score,
        round(wins::numeric/matches,4) AS win_rate,round(draws::numeric/matches,4) AS draw_rate,
        round(rank_sum::numeric/matches,3) AS mean_rank,
        round(sqrt(greatest(0,squared_sum::numeric/matches-(score_sum::numeric/matches)^2)),3) AS deviation
        FROM d12_stat WHERE event_id=%s AND stage_name=%s AND (%s::text IS NULL OR kind=%s)
        ORDER BY kind,points/matches DESC,rank_sum::numeric/matches,wins::numeric/matches DESC,entity""",
        (event_id,name,kind,kind)))


def advance(conn,event,stage):
    event_id=event["id"]
    stage_name=stage["name"]
    if fill(conn,event,stage):
        return True
    if conn.execute("SELECT 1 FROM d12_series WHERE event_id=%s AND stage_name=%s AND NOT done LIMIT 1",
                    (event_id,stage_name)).fetchone():
        return False
    p=stage["config"]
    state=stage["state"]
    if p["style"]=="knockout":
        winners=list(state["byes"])
        losers=[]
        for family in conn.execute("""SELECT sides,wins,points FROM d12_series WHERE event_id=%s AND stage_name=%s
                                     AND round=%s ORDER BY number""",(event_id,stage_name,state["round"])):
            pair=sorted(family["sides"],key=lambda side:(-family["wins"].get(side["id"],0),
                                -Decimal(family["points"].get(side["id"],"0"))))
            winners.append(pair[0])
            losers.append(pair[1])
        state["eliminated"]+=losers
        if len(winners)>1:
            schedule(conn,event,stage,winners,state["round"]+1)
            fill(conn,event,stage)
            return True
        ranking=winners+list(reversed(state["eliminated"]))
    else:
        sides={s["id"]:s for s in p["sides"]}
        ranking=[sides[r["entity"]] for r in statistics(conn,event_id,stage_name,"team" if p["mode"]=="team" else "model")]
    state["ranking"]=[m for s in ranking for m in s["members"]]
    state["entities"]=ranking
    state["advanced"]=[m for s in ranking[:p["advance"]] for m in s["members"]]
    conn.execute("UPDATE stage SET complete=true,state=%s WHERE event_id=%s AND name=%s",
                 (db.jsonb(state),event_id,stage_name))
    next_index=p["index"]+1
    if next_index<len(event["options"]["d12"]["stages"]):
        open_stage(conn,event,next_index,state["advanced"])
    else:
        finish(conn,event)
    return True


def finish(conn,event):
    from .competition import apply_points
    models=event["snapshot"]["entrants"]
    tally=dict.fromkeys(models,Decimal(0))
    for s in conn.execute("SELECT config,state FROM stage WHERE event_id=%s ORDER BY name",(event["id"],)):
        entities=s["state"]["entities"]
        for i,side in enumerate(entities):
            for model in side["members"]:
                tally[model]+=Decimal(s["config"]["weight"])*(len(entities)-i)/len(entities)
    ordered=sorted(models,key=tally.__getitem__,reverse=True)
    apply_points(conn,event,ordered)
    snap={**event["snapshot"],"d12_final":ordered}
    conn.execute("UPDATE event SET status='complete',snapshot=%s WHERE id=%s",(db.jsonb(snap),event["id"]))


def context(plan,model):
    return [{"title":s["title"],"mode":s["mode"],"judge":s["judge"],
             "team":next((t["name"] for t in s["teams"] if model in t["members"]),None),
             "teammates":next(([m for m in t["members"] if m!=model] for t in s["teams"] if model in t["members"]),[])}
            for s in plan["stages"]]


def summary(conn,event_id,name=None):
    stage=conn.execute("""SELECT s.*,e.status,e.execution,e.snapshot->>'d12_budget' AS event_budget FROM stage s JOIN event e ON e.id=s.event_id
        WHERE s.event_id=%s AND s.config->>'format'='d12' AND (%s::text IS NULL OR s.name=%s)
        ORDER BY s.complete,s.name DESC LIMIT 1""",(event_id,name,name)).fetchone()
    if not stage:
        return None
    p=stage["config"]
    state=stage["state"]
    result=conn.execute("""SELECT coalesce(sum(played),0) AS completed,
        coalesce(sum(legs-played) FILTER(WHERE done),0) AS omitted FROM d12_series
        WHERE event_id=%s AND stage_name=%s AND execution=%s""",(event_id,stage["name"],stage["execution"])).fetchone()
    workload=conn.execute("""SELECT count(*) FILTER(WHERE j.state='leased') AS running,
        count(*) FILTER(WHERE j.state='queued') AS queued,count(*) FILTER(WHERE j.state='failed') AS failed
        FROM fixture f JOIN job j ON j.target=f.id AND j.kind='match'
        WHERE f.event_id=%s AND f.stage_name=%s AND f.execution=%s AND f.status='queued'""",
        (event_id,stage["name"],stage["execution"])).fetchone()
    completed=int(result["completed"])
    planned=completed if stage["complete"] else state["budget"]-int(result["omitted"])
    whole=conn.execute("""SELECT coalesce(sum(played),0) AS completed,
          coalesce(sum(legs-played) FILTER(WHERE done),0) AS omitted
          FROM d12_series WHERE event_id=%s AND execution=%s""",(event_id,stage["execution"])).fetchone()
    event_total=int(whole["completed"]) if stage["status"]=="complete" else int(stage["event_budget"])-int(whole["omitted"])
    seconds=conn.execute("SELECT extract(epoch FROM clock_timestamp()-%s::timestamptz) AS seconds",(state["started_at"],)).fetchone()["seconds"]
    eta=None
    if completed and not stage["complete"] and stage["status"]=="running":
        eta=int(max(0,planned-completed)*seconds/completed)
    return {"name":stage["name"],"title":p["title"],"index":p["index"]+1,"mode":p["mode"],
            "event_completed":whole["completed"],"event_total":event_total,
            "completed":completed,"total":planned,**workload,
            "unissued":max(0,planned-completed-sum(workload.values())) if stage["status"] in ("running","paused") else 0,
            "eta_seconds":eta,"sides":p["sides"] if p["mode"]=="team" else [],
            "statistics":statistics(conn,event_id,stage["name"])}
