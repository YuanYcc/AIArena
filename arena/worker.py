"""Ubuntu 比赛/构建节点代理。主动拉取任务，租约失效即清理沙箱。"""
import asyncio
import base64
import logging
import os
import shutil
import signal
import ssl
from pathlib import Path
from urllib.parse import urlparse

import httpx

from . import game_multi, sandbox
from .db import canonical,sha

LOG=logging.getLogger("arena.worker")


async def process(client,job,image):
    ident=job["id"]
    payload=job["payload"]
    attempt=job["attempt"]
    endpoint=f"/internal/v1/jobs/{ident}"
    progress={}
    pause=asyncio.Event()
    pause.set()

    async def fetch(digest):
        res=await client.get(f"{endpoint}/blob/{digest}",params={"attempt":attempt})
        res.raise_for_status()
        if sha(res.content)!=digest:
            raise sandbox.SandboxError("制品摘要不匹配")
        return res.content

    async def keep_lease():
        while True:
            await asyncio.sleep(8)
            for retry in range(3):
                try:
                    res=await client.post(f"{endpoint}/heartbeat",json={"attempt":attempt})
                    res.raise_for_status()
                    break
                except (httpx.TimeoutException,httpx.NetworkError):
                    if retry==2:
                        raise
                    await asyncio.sleep(1)

    async def execute():
        if job["kind"]=="build":
            source=await fetch(payload["hash"])
            if payload.get("project")==1:
                binary,diagnostic=await sandbox.compile_project(image,source,tests=payload.get("tests",True))
            else:
                binary,diagnostic=await sandbox.compile_bot(image,source)
            return {"binary":base64.b64encode(binary).decode() if binary else None,
                    "diagnostic":diagnostic,"image":image,"checks_passed":bool(binary and payload.get("project"))}
        if image!=payload["image"]:
            raise sandbox.SandboxError("裁判镜像不匹配")
        binaries=await asyncio.gather(*(fetch(bot["binary_hash"]) for bot in payload["bots"]))
        replay=await sandbox.match(image,payload,binaries,progress,pause)
        return {"rounds":[frame["actions"] for frame in replay["rounds"]],"faults":replay["faults"],
                "manifest_hash":sha(canonical(payload))}

    async def broadcast():
        last=-1
        while True:
            frames=progress.get("rounds",[])
            try:
                body={"attempt":attempt,"rounds":frames}
                if payload.get("game")==game_multi.VERSION:
                    body["faults"]=progress.get("faults",[])
                res=await client.post(f"{endpoint}/progress",json=body,timeout=1.5)
                if res.status_code in (401,409):
                    res.raise_for_status()
                if res.is_success:
                    pause.clear() if res.json()["paused"] else pause.set()
                last=len(frames)
            except httpx.TransportError:
                pass
            await asyncio.sleep(.18 if len(progress.get("rounds",[]))>last else .40)

    work=asyncio.create_task(execute())
    heartbeat=asyncio.create_task(keep_lease())
    publisher=asyncio.create_task(broadcast()) if job["kind"]=="match" else None
    tasks=[work,heartbeat]+([publisher] if publisher else [])
    try:
        done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
        if heartbeat in done:
            heartbeat.result()
        if publisher in done:
            publisher.result()
        result=await work
        data={"attempt":attempt,**result}
        for retry in range(4):
            try:
                response=await client.post(f"{endpoint}/result",json=data)
                if response.status_code==409:
                    return
                response.raise_for_status()
                LOG.info("任务完成 %s %s",job["kind"],ident)
                return
            except (httpx.TimeoutException,httpx.NetworkError):
                if retry==3:
                    raise
                await asyncio.sleep(1+retry)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (401,409):
            LOG.warning("任务请求失败 %s 状态 %s",ident,exc.response.status_code)
            await failure(client,endpoint,attempt,"节点请求失败")
    except Exception as exc:
        LOG.warning("基础设施失败 %s %s",ident,type(exc).__name__)
        await failure(client,endpoint,attempt,str(exc)[:160] if isinstance(exc,sandbox.SandboxError) else type(exc).__name__)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)


async def failure(client,endpoint,attempt,message):
    try:
        await client.post(f"{endpoint}/failure",json={"attempt":attempt,"message":message})
    except httpx.HTTPError:
        pass


def resources():
    info=Path("/proc/meminfo").read_text().splitlines()
    available=next(int(line.split()[1]) for line in info if line.startswith("MemAvailable:"))
    return {"cpus":len(os.sched_getaffinity(0)),"memory_mib":available//1024,
            "disk_mib":shutil.disk_usage("/tmp").free//(1024*1024),"load100":int(os.getloadavg()[0]*100)}


async def main():
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    image=await sandbox.preflight()
    url=os.environ["ARENA_WORKER_URL"].rstrip("/")
    parsed=urlparse(url)
    if parsed.scheme!="https" and not (parsed.scheme=="http" and parsed.hostname in ("127.0.0.1","localhost","::1")):
        raise SystemExit("远程节点须使用 HTTPS；本机回环允许 HTTP")
    client_ca=os.getenv("ARENA_WORKER_CA")
    tls=ssl.create_default_context(cafile=client_ca) if client_ca else True
    headers={"X-Arena-Worker":os.environ["ARENA_WORKER_ID"],"Authorization":"Bearer "+os.environ["ARENA_WORKER_KEY"]}
    queues=os.getenv("ARENA_WORKER_QUEUES","build,match").split(",")
    capacity=int(os.getenv("ARENA_WORKER_CONCURRENCY","12"))
    if not 1<=capacity<=64 or not set(queues)<={"build","match"}:
        raise SystemExit("节点队列或并发值无效")
    slots={"build":int(os.getenv("ARENA_WORKER_BUILD_SLOTS","8")),
           "match":int(os.getenv("ARENA_WORKER_MATCH_SLOTS",str(capacity)))}
    bot_capacity=int(os.getenv("ARENA_WORKER_BOT_SLOTS",str(max(24,2*capacity))))
    if not 1<=bot_capacity<=1024:
        raise SystemExit("节点 Bot 槽位须为 1 至 1024")
    if any(not 0<=limit<=64 for limit in slots.values()) or not any(slots[k] for k in queues):
        raise SystemExit("构建或比赛并发档位无效")
    active={}
    stop=asyncio.Event()
    for sig in (signal.SIGINT,signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig,stop.set)
    async with httpx.AsyncClient(base_url=url,headers=headers,verify=tls,timeout=6,trust_env=False) as client:
        LOG.info("节点就绪 %s 并发 %s",image,capacity)
        try:
            while not stop.is_set():
                finished={task for task in active if task.done()}
                if finished:
                    for task in finished:
                        del active[task]
                    await asyncio.gather(*finished,return_exceptions=True)
                if len(active)>=capacity:
                    await asyncio.sleep(0.2)
                    continue
                free_bots=bot_capacity-sum(weight for _,weight in active.values())
                open_kinds=[kind for kind in queues if sum(k==kind for k,_ in active.values())<slots[kind]]
                if not open_kinds or free_bots<=0:
                    await asyncio.sleep(0.2)
                    continue
                try:
                    response=await client.post("/internal/v1/jobs/claim",json={"kinds":open_kinds,"image":image,
                                               "resources":resources(),"projects":True,"workflow":2,"bot_slots":free_bots})
                    response.raise_for_status()
                    task=response.json().get("job")
                except httpx.HTTPError as exc:
                    LOG.warning("领取任务暂不可用 %s",type(exc).__name__)
                    await asyncio.sleep(3)
                    continue
                if task:
                    weight=len(task["payload"]["bots"]) if task["kind"]=="match" else 1
                    active[asyncio.create_task(process(client,task,image))]=(task["kind"],weight)
                else:
                    await asyncio.sleep(0.75 if active else 2)
        finally:
            for task in active:
                task.cancel()
            await asyncio.gather(*active,return_exceptions=True)


if __name__=="__main__":
    asyncio.run(main())
