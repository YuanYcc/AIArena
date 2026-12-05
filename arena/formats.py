"""D1 赛制阶段机。每场系列赛的原始对局继续由现有节点裁判。"""
from itertools import combinations

from . import db, rules
from .errors import require

FORMATS={
    "single_round": "单循环赛","double_round": "双循环赛","single_ko": "单败淘汰赛",
    "double_ko": "双败淘汰赛","swiss": "瑞士轮","win_loss": "自定义胜负晋级赛",
    "groups": "小组赛＋淘汰赛","points": "排名积分赛","manual": "人工晋级赛",
}
DEFAULT={"format":"single_round","best_of":1,"advance_best_of":1,"elimination_best_of":1,
         "wins":3,"losses":3,"rounds":5,"advance":1,"eliminate":0,"repeat":False,
         "tie":"buchholz","bye":"win","pairing":"record","groups":2,"per_group":1,"promotion":"auto"}


def validate(value):
    require(isinstance(value,dict) and set(value)<=set(DEFAULT),"D1 赛制字段无效")
    p={**DEFAULT,**value}
    require(isinstance(p["format"],str) and p["format"] in FORMATS,"请选择支持的赛制")
    for k in ("best_of","advance_best_of","elimination_best_of"):
        length=rules.field_integer(p[k],1,20000,k+"（传统系列赛局数）")
        require(length%2==1,f"{k}（传统系列赛局数）当前值 {length}，只允许 1–19999 的奇数")
    for k,low,high in (("wins",1,24),("losses",1,24),("rounds",1,24),("advance",1,24),
                       ("eliminate",0,23),("groups",2,12),("per_group",1,12)):
        rules.integer(p[k],low,high)
    require(type(p["repeat"]) is bool,"重复交手配置无效")
    require(p["tie"] in ("buchholz","seed","wins") and p["bye"] in ("win","none")
            and p["pairing"] in ("record","seed","spread") and p["promotion"] in ("auto","manual"),"配对或同分策略无效")
    return p


def validate_size(p,total):
    require(p["advance"]+p["eliminate"]<=total,"晋级人数加淘汰人数超过参赛总数")
    if p["format"]=="groups":
        require(total//p["groups"]>=2,"小组赛每组至少两支队伍")
        require(p["per_group"]<=total//p["groups"] and p["advance"]<=p["per_group"]*p["groups"],
                "小组出线人数无法满足淘汰赛晋级名额")


def rank(state, models=None):
    scores=state["records"]
    return sorted(scores if models is None else models,key=lambda m: key(state,m))


def key(state,m):
    rec=state["records"][m]
    # 轮空不形成虚拟对手，Buchholz 用已面对的真实对手积分。
    support=sum(state["records"][other]["score"] for other in rec["opponents"])
    tie=state["policy"]["tie"]
    return (-rec["score"],-support if tie=="buchholz" else -rec["wins"] if tie=="wins" else 0,rec["seed"])


def pairs_for(state,models,repeat):
    p=state["policy"]
    ordered=rank(state,models) if p["pairing"]!="seed" else sorted(models,key=lambda m:state["records"][m]["seed"])
    if p["pairing"]=="spread" and ordered:
        middle=len(ordered)//2
        ordered=[m for group in zip(ordered[:middle],list(reversed(ordered[middle:]))[:middle]) for m in group]+(
                 [ordered[middle]] if len(ordered)%2 else [])
    bye=[]
    if len(ordered)%2:
        fewest=min(state["records"][m]["byes"] for m in ordered)
        bye=[next(m for m in reversed(ordered) if state["records"][m]["byes"]==fewest)]
        ordered.remove(bye[0])
    if repeat:
        return list(zip(ordered[::2],ordered[1::2])),bye
    steps=0
    def search(remaining):
        nonlocal steps
        steps+=1
        if not remaining:
            return []
        if steps>20000:
            return None
        first=remaining[0]
        faced=state["records"][first]["opponents"]
        for i,second in enumerate(remaining[1:],1):
            if second not in faced:
                answer=search(remaining[1:i]+remaining[i+1:])
                if answer is not None:
                    return [(first,second),*answer]
        return None
    result=search(ordered)
    return (result,bye) if result is not None else (None,[])


def make(conn,event,name,models,p):
    validate_size(p,len(models))
    state={"round":-1,"policy":p,"records":{m:{"wins":0,"losses":0,"draws":0,"score":0,"seed":i,"byes":0,"opponents":[]}
            for i,m in enumerate(models)},"active":list(models),"qualified":[],"eliminated":[],"history":[],"mode":p["format"]}
    conn.execute("INSERT INTO stage(event_id,name,config,state) VALUES (%s,%s,%s,%s)",
                 (event["id"],name,db.jsonb({"format":"d1","entrants":models}),db.jsonb(state)))
    mode=p["format"]
    if mode in ("single_round","double_round","points","manual"):
        first=list(combinations(models,2))
        schedule(conn,event,name,state,first,[])
    elif mode=="groups":
        groups=[[] for _ in range(p["groups"])]
        for i,m in enumerate(models):
            row,pos=divmod(i,len(groups))
            groups[pos if row%2==0 else len(groups)-1-pos].append(m)
        state["groups"]=groups
        schedule(conn,event,name,state,[pair for group in groups for pair in combinations(group,2)],[])
    else:
        next_round(conn,event,name,state)


def schedule(conn,event,name,state,pairs,byes):
    from .competition import enqueue_pairs
    p=state["policy"]
    state["round"]+=1
    if state["mode"] in ("swiss","win_loss"):
        lengths=[]
        for pair in pairs:
            qualified=any(state["records"][m]["wins"]>=p["wins"]-1 for m in pair)
            doomed=any(state["records"][m]["losses"]==p["losses"]-1 for m in pair)
            lengths.append(max(p["advance_best_of"] if qualified else 0,p["elimination_best_of"] if doomed else 0) or p["best_of"])
    else:
        lengths=[p["best_of"]]*len(pairs)
    state["pairs"]=[list(pair) for pair in pairs]
    state["byes"]=list(byes)
    state["series"]=lengths
    enqueue_pairs(conn,event,name,pairs,state["round"],series=lengths)
    save(conn,event,name,state)


def save(conn,event,name,state):
    conn.execute("UPDATE stage SET state=%s WHERE event_id=%s AND name=%s",(db.jsonb(state),event["id"],name))


def next_round(conn,event,name,state):
    p=state["policy"]
    mode=state["mode"]
    act=state["active"]
    if mode=="double_ko":
        top=[m for m in act if state["records"][m]["losses"]==0]
        bottom=[m for m in act if state["records"][m]["losses"]==1]
        if len(top)==len(bottom)==1:
            pairs,byes=[(top[0],bottom[0])],[]
        else:
            pairs,byes=[],[]
            for line in (top,bottom):
                normal=sorted(line,key=lambda m:state["records"][m]["seed"])
                pairs.extend(zip(normal[::2],normal[1::2]))
                byes.extend(normal[-1:] if len(normal)%2 else [])
    elif mode in ("single_ko","groups_ko"):
        ordered=act
        bye_count=2**((len(ordered)-1).bit_length())-len(ordered)
        byes=ordered[:bye_count]
        match=ordered[bye_count:]
        pairs=list(zip(match[:len(match)//2],reversed(match[len(match)//2:])))
    else:
        pairs,byes=pairs_for(state,act,p["repeat"])
        if pairs is None:
            state["finished_reason"]="剩余队伍无法在不重复交手条件下完成配对，按当前排名结束"
            return finish(conn,event,name,state)
    schedule(conn,event,name,state,pairs,byes)
    return None


def finish(conn,event,name,state):
    p=state["policy"]
    if state["mode"] in ("single_ko","double_ko","groups_ko"):
        full=state["active"]+list(reversed(state["eliminated"]))
        full+=rank(state,[m for m in state["records"] if m not in full])
    elif state["mode"] in ("swiss","win_loss"):
        full=state["qualified"]+rank(state,[m for m in state["records"] if m not in state["qualified"] and m not in state["eliminated"]])
        full+=rank(state,state["eliminated"])
    else:
        full=rank(state)
    state["ranking"]=full
    if p["promotion"]=="manual" or p["format"]=="manual":
        if "advanced" not in state:
            state["awaiting_selection"]=True
            save(conn,event,name,state)
            return None
    else:
        state["advanced"]=full[:p["advance"]]
    remaining=[m for m in full if m not in state["advanced"]]
    state["knocked_out"]=remaining[-p["eliminate"]:] if p["eliminate"] else []
    state["awaiting_selection"]=False
    save(conn,event,name,state)
    return full


def advance(conn,event,stage):
    st=stage["state"]
    p=st["policy"]
    name=stage["name"]
    if st.get("awaiting_selection"):
        if "advanced" not in st:
            return None,False
        return finish(conn,event,name,st),True
    rows=conn.execute("""SELECT f.grouping,f.manifest,CASE WHEN rr.id IS NULL THEN r.winner ELSE rr.winner END AS winner
        FROM fixture f JOIN result r ON r.fixture_id=f.id LEFT JOIN LATERAL
          (SELECT id,winner FROM result_revision WHERE fixture_id=f.id ORDER BY id DESC LIMIT 1) rr ON true
        WHERE f.event_id=%s AND f.stage_name=%s AND f.execution=%s AND f.grouping LIKE %s""",
        (event["id"],name,event["execution"],str(st["round"])+":%"))
    totals=[[0,0] for _ in st["pairs"]]
    for row in rows:
        pair=int(row["grouping"].split(":")[-1])
        if row["winner"] is not None:
            model=row["manifest"]["bots"][row["winner"]]["model"]
            totals[pair][st["pairs"][pair].index(model)]+=1
    records=st["records"]
    losers=[]
    results=[]
    mode=st["mode"]
    for pair,scores in zip(st["pairs"],totals,strict=True):
        a,b=pair
        records[a]["opponents"].append(b)
        records[b]["opponents"].append(a)
        winner=None
        fixed=mode in ("single_ko","double_ko","groups_ko")
        if scores[0]!=scores[1] or fixed:
            winner=max(range(2),key=lambda i:(scores[i],-records[pair[i]]["seed"]))
            w,l=pair[winner],pair[1-winner]
            records[w]["wins"]+=1
            records[w]["score"]+=3
            records[l]["losses"]+=1
            losers.append(l)
        else:
            for model in pair:
                records[model]["draws"]+=1
                records[model]["score"]+=1
        results.append({"models":pair,"score":scores,"winner":pair[winner] if winner is not None else None})
    for model in st["byes"]:
        records[model]["byes"]+=1
        if mode in ("swiss","win_loss") and p["bye"]=="win":
            records[model]["wins"]+=1
            records[model]["score"]+=3
    st["history"].append({"round":st["round"],"count":len(st["active"]),"pairs":results,"byes":st["byes"]})
    st["bracket"]=st["history"] if mode in ("single_ko","double_ko","groups_ko") else []
    if mode=="double_round" and st["round"]==0:
        schedule(conn,event,name,st,[tuple(pair) for pair in st["pairs"]],[])
        return None,True
    if mode=="groups":
        st["mode"]="groups_ko"
        st["active"]=[m for group in st["groups"] for m in rank(st,group)[:p["per_group"]]]
    elif mode in ("single_ko","groups_ko","double_ko"):
        out=[m for m in losers if mode!="double_ko" or records[m]["losses"]>=2]
        st["active"]=[m for m in st["active"] if m not in out]
        st["eliminated"]+=list(reversed(rank(st,out)))
    elif mode in ("swiss","win_loss"):
        reach=rank(st,[m for m in st["active"] if records[m]["wins"]>=p["wins"]])
        reach=reach[:max(0,p["advance"]-len(st["qualified"]))]
        out=rank(st,[m for m in st["active"] if records[m]["losses"]>=p["losses"]])
        st["qualified"]+=reach
        st["eliminated"]+=out
        st["active"]=[m for m in st["active"] if m not in reach and m not in out]
        if (st["round"]+1>=p["rounds"] or len(st["qualified"])>=p["advance"] or
                (p["eliminate"] and len(st["eliminated"])>=p["eliminate"]) or len(st["active"])<2):
            return finish(conn,event,name,st),True
    else:
        return finish(conn,event,name,st),True
    if len(st["active"])<2:
        return finish(conn,event,name,st),True
    return next_round(conn,event,name,st),True
