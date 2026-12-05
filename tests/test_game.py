"""地图、公平性、NDJSON 边界和回放黄金测试。"""
import asyncio
from pathlib import Path

import pytest

from arena import game,sandbox


def test_symmetry_and_replay_for_100_seeds():
    for seed in range(100):
        state=game.initial(seed)
        assert len(state[2])==27
        assert all(state[2][(8-x,y)]==v for (x,y),v in state[2].items())
        rounds=[["east","west"],["east","west"],["wait","wait"],["wait","wait"]]
        p=game.replay(seed,4,rounds,[])
        assert p==game.replay(seed,4,rounds,[])
        assert p["rounds"][-1]["hash"]==p["final_hash"]
        assert p["winner"] is None


def test_replay_accepts_rule_bound_faults():
    assert game.replay(6,8,[],["protocol",None])["winner"]==1
    assert game.replay(6,8,[],["timeout","timeout"])["winner"] is None
    with pytest.raises(ValueError):
        game.replay(6,8,[["west","east"]],[])
    with pytest.raises(ValueError):
        game.replay(6,8,[],[])


@pytest.mark.parametrize("bad", [b'{"v":1,"v":1}\n',b'{"v":true}\n',b'{"v":1,"x":NaN}\n',
                                 b'{"v":1}',b' '*65536+b'\n',b'{"v":1,"x":"\xff"}\n'])
def test_invalid_frames(bad):
    with pytest.raises(ValueError):
        sandbox.parse_frame(bad)


@pytest.mark.asyncio
async def test_pair_protocol_uses_separate_streams():
    code="""import json,sys
for line in sys.stdin:
    state=json.loads(line)
    if state["type"]=="hello":
        print('{"v":1,"type":"ready"}',flush=True)
    if state["type"]=="turn":
        print(json.dumps({"v":1,"type":"action","request_id":state["request_id"],"turn":state["turn"],"move":"wait"}),flush=True)
    if state["type"]=="end":
        break
"""
    procs=[]
    try:
        for _ in range(2):
            procs.append(await asyncio.create_subprocess_exec("python3","-u","-c",code,
                stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE))
        progress={}
        result=await sandbox.run_pair(procs,{"fixture":"test","seed":"19","turns":8,"turn_ms":500},progress)
        assert result==game.replay(19,8,[["wait","wait"]]*8,[])
        assert progress["turn"]==8
    finally:
        for process in procs:
            if process.returncode is None:
                process.kill()
            await process.wait()


@pytest.mark.asyncio
async def test_sandbox_fails_closed_without_available_limits(monkeypatch):
    async def info(*args):
        assert args[0]=="info"
        return 0,b'{"Runtimes":{"runsc":{ "path":"runsc"}},"CgroupVersion":"2","MemoryLimit":false}',b""
    monkeypatch.setattr(sandbox,"docker",info)
    with pytest.raises(sandbox.SandboxError,match="cgroup"):
        await sandbox.preflight()
