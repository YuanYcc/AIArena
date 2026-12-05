"""原创回合制游戏“星域争夺”。所有公开状态只由整数和有效动作驱动。"""
import hashlib

from .db import canonical

VERSION = "starfield-1"
BOARD = 9
MAX_TURNS = 120
MOVES = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0), "wait": (0, 0)}


def initial(seed):
    seed_bytes=seed.to_bytes(8,"big")
    choices = [(x,y) for x in range(4) for y in range(BOARD) if (x,y)!=(0,4)]
    def random_bytes(mark,cell):
        return hashlib.sha256(seed_bytes+mark+bytes(cell)).digest()
    cells=sorted(choices,key=lambda cell:random_bytes(b"map",cell))[:12]
    crystals = {}
    for x,y in cells:
        value=1+random_bytes(b"value",(x,y))[0]%4
        crystals[(x, y)] = crystals[(8-x, y)] = value
    for y in (1, 4, 7):
        crystals[(4, y)] = 3
    return ((0, 4), (8, 4)), (0, 0), crystals


def snapshot(state):
    positions, scores, crystals = state
    return {"positions": [list(p) for p in positions], "scores": list(scores),
            "crystals": [[x,y,value] for (x,y), value in sorted(crystals.items())]}


def digest(state):
    return hashlib.sha256(canonical(snapshot(state))).hexdigest()


def legal(pos):
    x, y = pos
    return [name for name, (dx,dy) in MOVES.items() if 0 <= x+dx < BOARD and 0 <= y+dy < BOARD]


def observe(state, player):
    positions, _, _ = state
    return {"you": player, "size": BOARD, **snapshot(state), "legal": legal(positions[player])}


def advance(state, actions):
    positions, scores, crystals = state
    new_positions = []
    for x, y, action in [(p[0], p[1], a) for p,a in zip(positions,actions,strict=True)]:
        dx, dy = MOVES[action]
        new_positions.append((x+dx,y+dy))
    if new_positions[0] == new_positions[1] or tuple(reversed(new_positions)) == positions:
        new_positions = list(positions)
    crystals = dict(crystals)
    new_scores = tuple(s+crystals.pop(p, 0) for p,s in zip(new_positions,scores,strict=True))
    return tuple(new_positions), new_scores, crystals


def outcome(state):
    left, right = state[1]
    return 0 if left > right else 1 if right > left else None


def replay(seed, turns, rounds, faults):
    if type(turns) is not int or not 1 <= turns <= MAX_TURNS:
        raise ValueError(f"manifest.turns（裁判回合上限）当前值 {turns!r}，允许 1–{MAX_TURNS} 的整数")
    if len(rounds)>turns:
        raise ValueError(f"rounds（回放帧数）当前值 {len(rounds)}，允许 0–{turns} 帧")
    state = initial(seed)
    frames = []
    for actions in rounds:
        if not state[2] or not isinstance(actions,list) or len(actions) != 2:
            raise ValueError("非法回合")
        if any(action not in legal(pos) for action,pos in zip(actions,state[0],strict=True)):
            raise ValueError("非法动作")
        state = advance(state, actions)
        frames.append({"actions": actions, "hash": digest(state)})
    if faults:
        if len(rounds) == turns or not state[2] or len(faults) != 2:
            raise ValueError("非法判罚位置")
        if any(x not in (None, "timeout", "protocol", "exit", "limit") for x in faults) or not any(faults):
            raise ValueError("非法判罚")
        winner = None if all(faults) else 1 if faults[0] else 0
        reason = "forfeit"
    else:
        if len(rounds) != turns and state[2]:
            raise ValueError("比赛未结束")
        winner, reason = outcome(state), "score"
    return {"game": VERSION, "seed": str(seed), "turn_limit": turns,
            "initial": snapshot(initial(seed)), "rounds": frames, "faults": faults,
            "winner": winner, "reason": reason, "final": snapshot(state),
            "final_hash": digest(state)}
