"""仅在宿主可信工作进程内调用本地 Docker，所有参赛代码须使用 runsc。"""
import asyncio
import json
import os
import tempfile
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from . import game, game_multi
from .db import canonical, uid
from .project import check as check_project

FRAME = 65536
MAX_BINARY = 2 * 1024 * 1024
MAX_SOURCE = 128 * 1024
MAX_LOG = 256 * 1024
IMAGE = os.getenv("ARENA_SANDBOX_IMAGE", "arena-sandbox:24.04")


class SandboxError(Exception):
    pass


class BotFault(Exception):
    pass


async def docker(*args):
    proc = await asyncio.create_subprocess_exec(
        "docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), 20)
    except (TimeoutError, asyncio.CancelledError):
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise
    return proc.returncode, out, err


async def preflight():
    code, out, _ = await docker("info", "--format", "{{json .}}")
    if code:
        raise SandboxError("无法连接本机 Docker")
    info = json.loads(out)
    runtime=info.get("Runtimes",{}).get("runsc")
    if not runtime or str(info.get("CgroupVersion")) != "2":
        raise SandboxError("需要 runsc 及 cgroup v2")
    required = ["MemoryLimit", "SwapLimit", "PidsLimit"]
    cpu_quota=any(info.get(key) is True for key in ("CPUCfsQuota","CpuCfsQuota"))
    if not cpu_quota or any(info.get(item) is not True for item in required) or "--ignore-cgroups" in (runtime.get("runtimeArgs") or []):
        raise SandboxError("Docker 未报告所需的 cgroup 配额支持")
    code, out, _ = await docker("image", "inspect", "--format", "{{.Id}}", IMAGE)
    if code:
        raise SandboxError("请先构建沙箱镜像")
    image = out.decode().strip()
    worker=os.getenv("ARENA_WORKER_ID")
    if worker:
        code,out,_=await docker("ps","-aq","--filter",f"label=ai-arena.worker={worker}")
        if code:
            raise SandboxError("无法检查节点残留沙箱")
        for container in out.decode().splitlines():
            await docker("rm","-f",container)
    async with launch(image, ["/usr/bin/true"], False) as proc:
        if await asyncio.wait_for(proc.wait(), 15):
            raise SandboxError("runsc 试启动失败")
    return image


@asynccontextmanager
async def launch(image, argv, build, file=None):
    name = "arena-job-" + uid()
    cmd = [
        "docker", "run", "--rm", "--pull", "never", "--name", name, "--label", "ai-arena.sandbox=true",
        "--runtime", "runsc", "--network", "none", "--read-only", "--user", "65532:65532",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges=true", "--log-driver", "none",
        "--pids-limit", "128" if build else "64", "--cpus", "1" if build else "0.4",
        "--memory", "768m" if build else "256m", "--memory-swap", "768m" if build else "256m",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
        "--ulimit", "nofile=64:64", "--ulimit", "fsize=4194304:4194304",
        "--init", "--stop-timeout", "0", "-i",
    ]
    if os.getenv("ARENA_WORKER_ID"):
        cmd.extend(["--label",f"ai-arena.worker={os.environ['ARENA_WORKER_ID']}"])
    if file:
        source = file.resolve()
        cmd.extend(["--mount", f"type=bind,src={source},dst=/entry/input,readonly"])
    cmd.extend([image, *argv])
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=FRAME+1
    )
    try:
        yield proc
    finally:
        # 清理容器与 Docker 客户端，即使调用方取消正在执行的任务。
        if proc.returncode is None:
            await docker("rm", "-f", name)
            if proc.returncode is None:
                proc.kill()
        await proc.wait()
        if proc.returncode:
            await docker("rm", "-f", name)


async def read_at_most(reader, maximum):
    result = bytearray()
    while True:
        chunk = await reader.read(min(8192, maximum + 1 - len(result)))
        if not chunk:
            return bytes(result)
        result.extend(chunk)
        if len(result) > maximum:
            raise SandboxError("沙箱输出超限")


async def drain(reader):
    total=0
    while chunk:=await reader.read(8192):
        total+=len(chunk)
        if total>MAX_LOG:
            return True
    return False


async def compile_bot(image, source):
    if len(source) > MAX_SOURCE:
        raise SandboxError("源码超限")
    with tempfile.TemporaryDirectory(prefix="arena-build-") as work:
        path = Path(work) / "bot.cpp"
        path.write_bytes(source)
        path.chmod(0o444)
        command = ["/bin/sh", "-c",
                   "g++ -x c++ -std=c++20 -O2 /entry/input -o /tmp/bot && cat /tmp/bot"]
        async with launch(image, command, True, path) as proc:
            async with asyncio.timeout(90):
                stdout, stderr = await asyncio.gather(read_at_most(proc.stdout, MAX_BINARY),
                                                     read_at_most(proc.stderr, FRAME))
                code = await proc.wait()
            if code in (125, 126, 127):
                raise SandboxError("构建沙箱启动失败")
            if code or not stdout.startswith(b"\x7fELF"):
                return None, stderr.decode(errors="replace")[:6000]
            return stdout, ""


async def compile_project(image, source, tests=True):
    if len(source)>MAX_SOURCE:
        raise SandboxError("项目超限")
    files=check_project(json.loads(source))
    with tempfile.TemporaryDirectory(prefix="arena-project-") as work:
        root=Path(work)
        for name,body in files.items():
            path=root/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(body,encoding="utf-8")
            path.chmod(0o444)
        root.chmod(0o755)
        compilation=["/entry/input/"+name for name in sorted(files) if Path(name).suffix in (".cpp",".cc",".cxx")]
        command=["/bin/sh","-c",'g++ -std=c++20 -O2 -I/entry/input "$@" -o /tmp/bot && cat /tmp/bot',"arena",*compilation]
        async with launch(image,command,True,root) as proc:
            async with asyncio.timeout(90):
                binary,log=await asyncio.gather(read_at_most(proc.stdout,MAX_BINARY),read_at_most(proc.stderr,FRAME))
                result=await proc.wait()
        if result in (125,126,127):
            raise SandboxError("项目构建沙箱启动失败")
        if result or not binary.startswith(b"\x7fELF"):
            return None,log.decode(errors="replace")[:5600]
        if not tests:
            return binary,"通过隔离编译"
        executable=root/"candidate"
        executable.write_bytes(binary)
        executable.chmod(0o555)
        async with launch(image,["/bin/sh","-c","/entry/input || exit 42"],False,executable) as proc:
            log_task=asyncio.create_task(drain(proc.stderr))
            try:
                await exchange(proc,{"v":1,"type":"hello","position":0,"game":game.VERSION,"match":"smoke"},8,init=True)
                for turn in range(1,5):
                    sample=game.initial(turn)
                    await exchange(proc,{"v":1,"type":"turn","turn":turn,"request_id":turn,
                                  "observation":game.observe(sample,0)},1)
                if log_task.done() and log_task.result():
                    raise BotFault("limit")
            except BotFault as exc:
                return None,"Bot 协议或资源冒烟检查失败："+str(exc)
            finally:
                log_task.cancel()
                await asyncio.gather(log_task,return_exceptions=True)
        return binary,"通过隔离编译、握手和四组动作检查"


def parse_frame(raw):
    def pairs(items):
        value = dict(items)
        if len(value) != len(items):
            raise ValueError("重复字段")
        return value
    def invalid(_):
        raise ValueError("不允许非有限值")
    if len(raw) > FRAME or not raw.endswith(b"\n"):
        raise ValueError("帧不完整或超限")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid)
    if not isinstance(data, dict) or type(data.get("v")) is not int or data["v"] != 1:
        raise ValueError("不支持的协议")
    stack=[(data,1)]
    while stack:
        node,depth=stack.pop()
        if depth>16:
            raise ValueError("帧嵌套过深")
        if isinstance(node,dict):
            stack.extend((value,depth+1) for value in node.values())
        elif isinstance(node,list):
            stack.extend((value,depth+1) for value in node)
    return data


async def exchange(proc, msg, timeout, *, init=False):
    try:
        async with asyncio.timeout(timeout):
            proc.stdin.write(canonical(msg) + b"\n")
            await proc.stdin.drain()
            raw = await proc.stdout.readline()
            if not raw:
                code = await proc.wait()
                if code in (125, 126, 127):
                    raise SandboxError("比赛沙箱启动失败")
                raise BotFault("exit")
            frame = parse_frame(raw)
    except TimeoutError as exc:
        raise BotFault("timeout") from exc
    except (ValueError, RecursionError) as exc:
        raise BotFault("protocol") from exc
    except (BrokenPipeError, ConnectionResetError) as exc:
        code = await proc.wait()
        if code in (125, 126, 127):
            raise SandboxError("比赛沙箱启动失败") from exc
        raise BotFault("exit") from exc
    if init:
        if frame.get("type") != "ready":
            raise BotFault("protocol")
        return None
    if (frame.get("type") != "action" or any(type(frame.get(k)) is not int or frame[k] != msg[k]
        for k in ("turn","request_id")) or frame.get("move") not in msg["observation"]["legal"]):
        raise BotFault("protocol")
    return frame["move"]


async def run_pair(procs, manifest, progress, pause=None):
    seed, turns = int(manifest["seed"]), manifest["turns"]
    state = game.initial(seed)
    rounds = []
    faults = []
    stderr_tasks = [asyncio.create_task(drain(proc.stderr)) for proc in procs]
    try:
        for turn in range(turns+1):
            if turn and (turn > turns or not state[2]):
                break
            if pause:
                await pause.wait()
            tasks = []
            for player,proc in enumerate(procs):
                msg = ({"v":1,"type":"turn","turn":turn,"request_id":turn,
                        "observation":game.observe(state,player)}
                       if turn else {"v":1,"type":"hello","position":player,"game":game.VERSION,
                                     "match":manifest["fixture"]})
                limit = manifest["turn_ms"]/1000 if turn else 18
                tasks.append(exchange(proc,msg,limit,init=not turn))
            replies = await asyncio.gather(*tasks,return_exceptions=True)
            faults = []
            for index,reply in enumerate(replies):
                if isinstance(reply, SandboxError):
                    raise reply
                if isinstance(reply, BaseException) and not isinstance(reply, BotFault):
                    raise reply
                log=stderr_tasks[index]
                faults.append("limit" if log.done() and log.result()
                              else str(reply) if isinstance(reply,BotFault) else None)
            if any(faults):
                break
            faults = []
            if turn:
                rounds.append(replies)
                state = game.advance(state,replies)
                progress.update({"turn":turn,"rounds":rounds.copy(), **game.snapshot(state)})
        result = game.replay(seed,turns,rounds,faults)
        for proc in procs:
            if proc.returncode is None:
                try:
                    proc.stdin.write(canonical({"v":1,"type":"end","winner":result["winner"],
                                               "reason":result["reason"]})+b"\n")
                    await asyncio.wait_for(proc.stdin.drain(),0.2)
                except (OSError, TimeoutError):
                    pass
        return result
    finally:
        for task in stderr_tasks:
            task.cancel()
        await asyncio.gather(*stderr_tasks,return_exceptions=True)


async def run_group(procs,manifest,progress,pause=None):
    state=game_multi.initial(manifest)
    turns=manifest["turns"]
    rounds=[]
    faults=[]
    logs=[asyncio.create_task(drain(proc.stderr)) for proc in procs]
    try:
        for turn in range(turns+1):
            if game_multi.ended(state):
                break
            if pause:
                await pause.wait()
            active=[i for i in range(len(procs)) if i not in state["out"]]
            replies=await asyncio.gather(*(exchange(procs[i],
                {"v":1,"type":"turn","turn":turn,"request_id":turn,"observation":game_multi.observe(state,i)}
                if turn else {"v":1,"type":"hello","position":i,"game":game_multi.VERSION,"match":manifest["fixture"]},
                manifest["turn_ms"]/1000 if turn else 18,init=not turn) for i in active),return_exceptions=True)
            actions=["wait"]*len(procs)
            newly=[]
            for i,reply in zip(active,replies,strict=True):
                if isinstance(reply,BaseException) and not isinstance(reply,BotFault):
                    raise reply
                if logs[i].done() and logs[i].result():
                    newly.append([i,"limit"])
                elif isinstance(reply,BotFault):
                    newly.append([i,str(reply)])
                elif turn and reply not in game_multi.legal(state["positions"][i]):
                    newly.append([i,"protocol"])
                elif turn:
                    actions[i]=reply
            game_multi.apply_faults(state,newly)
            faults.extend([len(rounds),*item] for item in newly)
            if turn and not game_multi.ended(state):
                game_multi.advance(state,actions)
                rounds.append(actions)
            progress.update({"turn":len(rounds),"rounds":list(rounds),"faults":list(faults),**game_multi.snapshot(state)})
        report=game_multi.replay(manifest,rounds,faults)
        for proc in procs:
            if proc.returncode is None:
                try:
                    proc.stdin.write(canonical({"v":1,"type":"end","winner":report["winner"],"reason":report["reason"]})+b"\n")
                    await asyncio.wait_for(proc.stdin.drain(),.2)
                except (OSError,TimeoutError):
                    pass
        return report
    finally:
        for task in logs:
            task.cancel()
        await asyncio.gather(*logs,return_exceptions=True)


async def match(image, manifest, binaries, progress, pause=None):
    with tempfile.TemporaryDirectory(prefix="arena-match-") as work:
        paths = [Path(work)/f"bot-{i}" for i in range(len(manifest["bots"]))]
        for path, data in zip(paths,binaries,strict=True):
            path.write_bytes(data)
            path.chmod(0o555)
        # 保留 Docker 的启动错误码语义，防止 Bot 的退出码被当成节点故障。
        command=["/bin/sh","-c","/entry/input || exit 42"]
        async with AsyncExitStack() as stack:
            procs=[await stack.enter_async_context(launch(image,command,False,path)) for path in paths]
            if manifest["game"]==game_multi.VERSION:
                return await run_group(procs,manifest,progress,pause)
            return await run_pair(procs,manifest,progress,pause)
