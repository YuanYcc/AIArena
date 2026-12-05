"""星域争夺 v2。所有 Bot 同步作用于同一棋盘，由裁判维护队伍和剩余参赛者。"""
from collections import Counter, defaultdict
import hashlib

from .db import canonical
from .game import MAX_TURNS, MOVES

VERSION="starfield-2"
SIZE=13
MAX_PLAYERS=24
FAULTS={"timeout","protocol","exit","limit"}


def initial(manifest):
    count=len(manifest["bots"])
    if not 2<=count<=MAX_PLAYERS:
        raise ValueError("多人参赛数无效")
    seed=int(manifest["seed"]).to_bytes(8,"big")
    edge=SIZE-1
    ring=[(x,0) for x in range(edge)]+[(edge,y) for y in range(edge)]+[
        (x,edge) for x in range(edge,0,-1)]+[(0,y) for y in range(edge,0,-1)]
    positions=tuple(ring[i*len(ring)//count] for i in range(count))
    crystals={}
    # 内圈地图按八种对称变换使用同一个整数权重。
    for x in range(1,edge):
        for y in range(1,edge):
            pair=tuple(sorted((min(x,edge-x),min(y,edge-y))))
            digest=hashlib.sha256(seed+bytes(pair)).digest()
            if digest[0]<110 or (x==y==edge//2):
                crystals[x,y]=1+digest[1]%4
    side_by_player={ident:i for i,side in enumerate(manifest["sides"]) for ident in side["members"]}
    if len(side_by_player)!=count or set(side_by_player)!={bot["model"] for bot in manifest["bots"]}:
        raise ValueError("队伍清单无效")
    return {"positions":positions,"scores":[0]*count,"crystals":crystals,"out":set(),
            "teams":[side_by_player[bot["model"]] for bot in manifest["bots"]]}


def snapshot(state):
    return {"size":SIZE,"positions":[list(p) for p in state["positions"]],"scores":list(state["scores"]),
            "crystals":[[x,y,value] for (x,y),value in sorted(state["crystals"].items())],
            "teams":state["teams"],"out":sorted(state["out"])}


def legal(position):
    x,y=position
    return [move for move,(dx,dy) in MOVES.items() if 0<=x+dx<SIZE and 0<=y+dy<SIZE]


def observe(state,player):
    team=state["teams"][player]
    return {**snapshot(state),"you":player,"team":team,
            "teammates":[i for i,t in enumerate(state["teams"]) if t==team and i!=player and i not in state["out"]],
            "team_scores":team_scores(state),"legal":legal(state["positions"][player])}


def team_scores(state):
    scores=[0]*(max(state["teams"])+1)
    for team,points in zip(state["teams"],state["scores"],strict=True):
        scores[team]+=points
    return scores


def advance(state,actions):
    positions=state["positions"]
    if not isinstance(actions,list) or len(actions)!=len(positions):
        raise ValueError("动作清单无效")
    alive=[i for i in range(len(positions)) if i not in state["out"]]
    for i,move in enumerate(actions):
        if not isinstance(move,str) or (move!="wait" if i in state["out"] else move not in legal(positions[i])):
            raise ValueError("非法多人动作")
    wanted={}
    for i in alive:
        x,y=positions[i]
        dx,dy=MOVES[actions[i]]
        wanted[i]=x+dx,y+dy
    repeats=Counter(wanted.values())
    occupied={positions[i]:i for i in alive}
    moving={i for i in alive if repeats[wanted[i]]==1 and wanted[i]!=positions[i] and
            (wanted[i] not in occupied or wanted[occupied[wanted[i]]]!=positions[i])}
    # 连续阻塞沿原棋盘传播。合法的三个以上单位循环可以同时移动。
    while True:
        blocked={i for i in moving if wanted[i] in occupied and occupied[wanted[i]] not in moving}
        if not blocked:
            break
        moving-=blocked
    new=list(positions)
    for i in alive:
        if i in moving:
            new[i]=wanted[i]
        state["scores"][i]+=state["crystals"].pop(new[i],0)
    state["positions"]=tuple(new)


def apply_faults(state,faults):
    seen=set()
    for item in faults:
        if (not isinstance(item,list) or len(item)!=2 or type(item[0]) is not int or
                not isinstance(item[1],str) or item[1] not in FAULTS):
            raise ValueError("判罚记录无效")
        slot=item[0]
        if not 0<=slot<len(state["positions"]) or slot in state["out"] or slot in seen:
            raise ValueError("重复或非法判罚")
        seen.add(slot)
    state["out"].update(seen)


def ended(state):
    return not state["crystals"] or len({t for i,t in enumerate(state["teams"]) if i not in state["out"]})<=1


def ranking(state,manifest):
    scores=team_scores(state)
    active=Counter(state["teams"][i] for i in range(len(state["teams"])) if i not in state["out"])
    keys=[(active[i]>0,active[i] if manifest.get("judge")=="survival" else 0,scores[i])
          for i in range(len(scores))]
    order=sorted(range(len(scores)),key=keys.__getitem__,reverse=True)
    result=[]
    for k,i in enumerate(order):
        rank=result[-1]["rank"] if k and keys[i]==keys[order[k-1]] else k+1
        result.append({**manifest["sides"][i],"rank":rank,"score":scores[i],"active":active[i]})
    return result


def replay(manifest,rounds,faults,*,partial=False,include_state=False):
    turns=manifest["turns"]
    state=initial(manifest)
    start=snapshot(state)
    if type(turns) is not int or not 1<=turns<=MAX_TURNS:
        raise ValueError(f"manifest.turns（多人裁判回合上限）当前值 {turns!r}，允许 1–{MAX_TURNS} 的整数")
    if len(rounds)>turns:
        raise ValueError(f"rounds（多人回放帧数）当前值 {len(rounds)}，允许 0–{turns} 帧")
    if len(faults)>len(manifest["bots"]):
        raise ValueError(f"faults（多人判罚数）当前值 {len(faults)}，允许 0–{len(manifest['bots'])} 项")
    by_turn=defaultdict(list)
    for fault in faults:
        if not isinstance(fault,list) or len(fault)!=3 or type(fault[0]) is not int or not 0<=fault[0]<=len(rounds):
            raise ValueError("多人判罚回合无效")
        by_turn[fault[0]].append(fault[1:])
    reports=[]
    for i,actions in enumerate(rounds):
        apply_faults(state,by_turn[i])
        if ended(state):
            raise ValueError("已结束的多人比赛仍有动作")
        advance(state,actions)
        if not partial:
            frame=snapshot(state)
            reports.append({"actions":actions,"hash":hashlib.sha256(canonical(frame)).hexdigest(),
                            **({"state":frame} if include_state else {})})
    if by_turn[len(rounds)] and (ended(state) or len(rounds)==turns):
        raise ValueError("结束后不可增加判罚")
    apply_faults(state,by_turn[len(rounds)])
    final=snapshot(state)
    if partial:
        return final
    if len(rounds)!=turns and not ended(state):
        raise ValueError("多人比赛未结束")
    order=ranking(state,manifest)
    winner=None
    if len(state["positions"])==2 and order[1]["rank"]!=1:
        winner=next(i for i,bot in enumerate(manifest["bots"]) if bot["model"]==order[0]["members"][0])
    return {"game":VERSION,"seed":manifest["seed"],"turn_limit":turns,"initial":start,"rounds":reports,
            "faults":faults,"winner":winner,"standings":order,"reason":"forfeit" if faults else "score","final":final,
            "final_hash":hashlib.sha256(canonical(final)).hexdigest()}
