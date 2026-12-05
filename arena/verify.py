"""在目标 Ubuntu 上验证实际 runsc、Docker 限额和 C++20 对局。"""
import asyncio
from pathlib import Path

from . import game,sandbox

PROBE = """
set -eu
test "$(id -u)" = 65532
test ! -e /var/run/docker.sock
test ! -e /entry/opponent
test ! -e /entry/credentials
test -z "${ARENA_WORKER_KEY:-}"
touch /tmp/arena-probe
if touch /arena-probe 2>/dev/null; then exit 14; fi
if timeout 1 bash -c 'exec 3<>/dev/tcp/192.0.2.1/80' 2>/dev/null; then exit 15; fi
printf '隔离探针通过\n'
"""


async def verify():
    image=await sandbox.preflight()
    async with sandbox.launch(image,["/bin/sh","-c",PROBE],False) as proc:
        out,err=await asyncio.wait_for(proc.communicate(),45)
        if proc.returncode:
            raise sandbox.SandboxError("隔离探针失败："+err.decode(errors="replace")[:300])
        print(out.decode().strip(),flush=True)
    source=Path(__file__).resolve().parents[1].joinpath("sdk/example.cpp").read_bytes()
    binary,diagnostic=await sandbox.compile_bot(image,source)
    if not binary:
        raise sandbox.SandboxError("C++20 样例无法构建："+diagnostic[:400])
    manifest={"fixture":"runtime-acceptance","seed":"47","turns":8,"turn_ms":1000}
    results=await sandbox.match(image,manifest,[binary,binary],{})
    if results["faults"] or game.replay(47,8,[f["actions"] for f in results["rounds"]],[])!=results:
        raise sandbox.SandboxError("目标机回放校验失败")
    print(f"SDK 构建与裁判回放通过，镜像 {image}",flush=True)
    print(f"回放末状态 SHA-256 {results['final_hash']}",flush=True)


if __name__=="__main__":
    asyncio.run(verify())
