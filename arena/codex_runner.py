"""私有 Codex 执行器。凭据由官方进程持有，Arena 通过 Unix Socket 交换任务。"""
import asyncio
import itertools
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

if __package__:
    from .codex_link import CodexError
else:
    from codex_link import CodexError


class AppServer:
    def __init__(self, binary, workspace):
        self.binary = binary
        self.workspace = workspace
        self.number = itertools.count(1)
        self.pending = {}
        self.events = {}
        self.tools = {}
        self.process = None
        self.reader = None
        self.finished_login = None

    async def start(self):
        self.process = await asyncio.create_subprocess_exec(
            self.binary, "app-server", "--listen", "stdio://",
            "-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"',
            "-c", 'cli_auth_credentials_store="file"', "-c", 'web_search="disabled"',
            "--disable", "shell_tool", "--disable", "multi_agent", "--disable", "multi_agent_v2",
            "--disable", "apps", "--disable", "memories",
            cwd=self.workspace, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=1024 * 1024,
        )
        self.reader = asyncio.create_task(self.read())
        await self.call("initialize", {
            "clientInfo": {"name": "ai_arena_private_runner", "title": "AI Arena Private Runner", "version": "0.2.1"},
            "capabilities": {"experimentalApi": True},
        })
        await self.write({"method": "initialized"})

    async def write(self, message):
        if not self.process or self.process.returncode is not None:
            raise CodexError("unavailable")
        self.process.stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
        await self.process.stdin.drain()

    async def read(self):
        try:
            async for line in self.process.stdout:
                message = json.loads(line)
                method = message.get("method")
                ident = message.get("id")
                if method and ident is not None:
                    params=message.get("params") or {}
                    handler=self.tools.get(params.get("threadId")) if method=="item/tool/call" else None
                    if handler:
                        try:
                            result=await handler(params)
                        except (ValueError,TypeError,KeyError,AttributeError):
                            result={"success":False,"contentItems":[{"type":"inputText","text":"参数无效"}]}
                        await self.write({"id":ident,"result":result})
                    else:
                        # 不代理 Shell、外部工具、其他工作区或凭据。
                        await self.write({"id": ident, "error": {"code": -32601, "message": "Unsupported request"}})
                elif ident in self.pending and not self.pending[ident].done():
                    future = self.pending[ident]
                    if "error" in message:
                        future.set_exception(CodexError("unavailable"))
                    else:
                        future.set_result(message.get("result") or {})
                elif method in ("item/agentMessage/delta", "item/started", "item/completed", "thread/tokenUsage/updated", "turn/completed"):
                    queue=self.events.get((message.get("params") or {}).get("threadId"))
                    if queue is not None:
                        if queue.full():
                            queue.get_nowait()
                        queue.put_nowait(message)
                elif method == "account/login/completed":
                    self.finished_login = message.get("params", {}).get("loginId")
        except (ValueError, OSError, asyncio.QueueFull):
            if self.process.returncode is None:
                self.process.kill()
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(CodexError("unavailable"))

    async def call(self, method, params=None):
        ident = next(self.number)
        future = asyncio.get_running_loop().create_future()
        self.pending[ident] = future
        try:
            message = {"id": ident, "method": method}
            if params is not None:
                message["params"] = params
            await self.write(message)
            return await asyncio.wait_for(future, 12)
        except (TimeoutError, OSError) as exc:
            raise CodexError("unavailable") from exc
        finally:
            self.pending.pop(ident, None)

    async def close(self):
        if self.process and self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 2)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()
        if self.reader:
            await asyncio.gather(self.reader, return_exceptions=True)


def quota_view(reply):
    # 只依据官方返回的普通用量，不猜测额度，也不动用可见的额外信用点。
    snapshot = reply.get("rateLimits") or {}
    windows = []
    for key in ("primary", "secondary"):
        entry = snapshot.get(key)
        if isinstance(entry, dict) and type(entry.get("usedPercent")) in (int, float):
            windows.append({"used": entry["usedPercent"], "resets_at": entry.get("resetsAt")})
    credits = snapshot.get("credits") or {}
    if (reply.get("ordinaryUsageAllowed") is False or snapshot.get("spendControlReached")
            or snapshot.get("rateLimitReachedType") or any(w["used"] >= 100 for w in windows)):
        state = "quota"
    elif credits.get("hasCredits") or credits.get("unlimited"):
        state = "credits"
    elif not windows:
        state = "quota_unknown"
    else:
        state = "ready"
    return state, windows


class Runner:
    def __init__(self, rpc, workspace):
        self.rpc = rpc
        self.workspace = workspace
        self.lock = asyncio.Lock()
        self.inflight = 0
        self.capacity = min(24,max(1,int(os.getenv("ARENA_CODEX_PARALLEL","1"))))
        self.interrupt_failed = False
        self.login_id = None
        self.login_started = 0

    async def status(self):
        result = await self.rpc.call("account/read", {"refreshToken": False})
        account = result.get("account") or {}
        if account.get("type") != "chatgpt":
            active = bool(self.login_id and self.rpc.finished_login != self.login_id
                          and time.monotonic() - self.login_started < 15 * 60)
            return {"state": "not_connected", "plan": None, "windows": [], "login_pending": active}
        self.login_id = None
        try:
            state, windows = quota_view(await self.rpc.call("account/rateLimits/read"))
        except CodexError:
            state, windows = "quota_unknown", []
        return {"state": state, "plan": account.get("planType"), "windows": windows}

    async def models(self):
        options = []
        cursor = None
        for _ in range(5):
            query = {"includeHidden": False, "limit": 50}
            if cursor:
                query["cursor"] = cursor
            result = await self.rpc.call("model/list", query)
            for model in result["data"]:
                if not model.get("hidden", False):
                    options.append({
                        "id": model["model"], "name": model["displayName"],
                        "efforts": [item["reasoningEffort"] for item in model["supportedReasoningEfforts"]],
                    })
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return {"models": options}

    async def login(self):
        if (await self.status())["state"] != "not_connected":
            raise CodexError("busy")
        if self.login_id:
            await self.rpc.call("account/login/cancel", {"loginId": self.login_id})
            self.login_id = None
        response = await self.rpc.call("account/login/start", {"type": "chatgptDeviceCode"})
        code = response.get("userCode", "")
        if (response.get("type") != "chatgptDeviceCode"
                or response.get("verificationUrl") != "https://auth.openai.com/codex/device"
                or not re.fullmatch(r"[A-Z0-9-]{4,20}", code)
                or not response.get("loginId")):
            raise CodexError("unavailable")
        self.login_id = response["loginId"]
        self.login_started = time.monotonic()
        return {"code": code, "url": response["verificationUrl"]}

    async def disconnect(self):
        if self.login_id:
            await self.rpc.call("account/login/cancel", {"loginId": self.login_id})
            self.login_id = None
        await self.rpc.call("account/logout")
        return {"state": "not_connected"}

    async def check(self, model, effort):
        info = await self.status()
        if info["state"] != "ready":
            raise CodexError(info["state"])
        # 列出的是 Codex 可选目录。真正的访问权限由官方推理响应确认。
        options = (await self.models())["models"]
        if not any(m["id"] == model and (not effort or effort in m["efforts"]) for m in options):
            raise CodexError("model")
        return {"state": "ready"}

    async def generate(self, data, notify):
        model, effort = data["model"], data.get("effort")
        await self.check(model, effort)
        # 每次迭代使用独立空工作区，Bot 仍由原有比赛构建队列编译。
        with tempfile.TemporaryDirectory(dir=self.workspace, prefix="turn-") as path:
            thread_params={
                "model": model, "modelProvider": "openai", "cwd": path, "ephemeral": True,
                "approvalPolicy": "never", "sandbox": "read-only", "developerInstructions": data["instructions"],
                "allowProviderModelFallback": False,
            }
            staged=None
            if data.get("project"):
                thread_params["dynamicTools"]=[
                    {"type":"function","name":"stage_project","description":"暂存自己项目的完整文件集合，在当前调用成功且未截止时提交。",
                     "inputSchema":{"type":"object","properties":{"files":{"type":"object","additionalProperties":{"type":"string"}},
                                     **({"final":{"type":"boolean"}} if data.get("early_submit") else {})},
                                    "required":["files"],"additionalProperties":False}},
                ]
                if data.get("document_lookup"):
                    thread_params["dynamicTools"].append(
                        {"type":"function","name":"search_arena_docs","description":"按关键词查找本场批准的星域争夺资料。",
                         "inputSchema":{"type":"object","properties":{"query":{"type":"string"}},
                                        "required":["query"],"additionalProperties":False}})
                if data.get("inspect_check",True):
                    thread_params["dynamicTools"].append(
                        {"type":"function","name":"inspect_last_check","description":"查看自己项目最近的编译和接口检查。",
                         "inputSchema":{"type":"object","properties":{},"additionalProperties":False}})
            created = await self.rpc.call("thread/start",thread_params)
            thread = created["thread"]["id"]
            events=asyncio.Queue(512)
            self.rpc.events[thread]=events

            async def handle_tool(params):
                nonlocal staged
                name=params.get("tool")
                ok=False
                text="操作未接纳"
                if data.get("expires_at",float("inf"))>time.time():
                    if name=="inspect_last_check" and data.get("inspect_check",True):
                        text=json.dumps(json.loads(data["prompt"]).get("check"),ensure_ascii=False)[:6500]
                        ok=True
                    elif name=="search_arena_docs" and data.get("project") and data.get("document_lookup"):
                        from . import d11_docs
                        docs=json.loads(data["prompt"]).get("documents",[])
                        text=json.dumps(d11_docs.search(docs,(params.get("arguments") or {}).get("query")),ensure_ascii=False)
                        ok=True
                    elif name=="stage_project" and data.get("project"):
                        args=params.get("arguments") or {}
                        content=json.dumps({"files":args.get("files"),"final":bool(data.get("early_submit") and args.get("final") is True)},ensure_ascii=False)
                        if isinstance(args.get("files"),dict) and len(content.encode())<=128*1024:
                            staged=content
                            ok=True
                            text="已暂存，结束时由裁判校验路径和源码并安排隔离构建。"
                if name in ("inspect_last_check","stage_project","search_arena_docs") and not events.full():
                    events.put_nowait({"method":"arena/tool","params":{"threadId":thread,"turnId":params.get("turnId"),"type":name,
                                                                  "status":"completed" if ok else "rejected"}})
                return {"success":ok,"contentItems":[{"type":"inputText","text":text}]}

            if data.get("project"):
                self.rpc.tools[thread]=handle_tool
            turn = None
            inp = out = 0
            try:
                params = {"threadId": thread, "input": [{"type": "text", "text": data["prompt"], "text_elements": []}]}
                if effort:
                    params["effort"] = effort
                async with asyncio.timeout(min(180, max(1, data["turn_timeout"]))):
                    if data.get("expires_at",float("inf"))<=time.time():
                        raise CodexError("turn_failed")
                    started = await self.rpc.call("turn/start", params)
                    turn = started["turn"]["id"]
                    text = ""
                    while True:
                        message = await events.get()
                        payload = message["params"]
                        if payload.get("threadId") != thread:
                            continue
                        if message["method"] == "turn/completed" and payload["turn"]["id"] == turn:
                            settled = payload["turn"]
                            turn = None
                            if settled["status"] != "completed":
                                reason = (settled.get("error") or {}).get("codexErrorInfo")
                                code = {"usageLimitExceeded": "quota", "unauthorized": "not_connected"}.get(
                                    reason if isinstance(reason, str) else None, "turn_failed")
                                raise CodexError(code, True, inp, out)
                            output=staged or text
                            if not output:
                                raise CodexError("turn_failed", True, inp, out)
                            return {"source": output, "input_tokens": inp, "output_tokens": out}
                        if payload.get("turnId") != turn:
                            continue
                        if message["method"] == "arena/tool":
                            await notify({"type":payload["type"],"status":payload["status"]})
                        if message["method"] == "item/agentMessage/delta":
                            await notify({"type":"delta","text":payload.get("delta","")})
                        if message["method"] == "item/completed" and payload["item"]["type"] == "agentMessage":
                            text = payload["item"]["text"]
                            if len(text.encode()) > 128 * 1024:
                                raise CodexError("output_budget", True, inp, out)
                        elif message["method"] == "thread/tokenUsage/updated":
                            total = payload["tokenUsage"]["total"]
                            inp, out = total["inputTokens"], total["outputTokens"]
                            if out > data["max_tokens"]:
                                raise CodexError("output_budget", True, inp, out)
            except TimeoutError as exc:
                raise CodexError("turn_failed", True, inp, out) from exc
            except CodexError as exc:
                raise CodexError(exc.code, True, inp, out) from exc
            finally:
                self.rpc.events.pop(thread,None)
                self.rpc.tools.pop(thread,None)
                if turn:
                    try:
                        await self.rpc.call("turn/interrupt", {"threadId": thread, "turnId": turn})
                    except CodexError:
                        self.interrupt_failed=True
                try:
                    await self.rpc.call("thread/unsubscribe", {"threadId": thread})
                except CodexError:
                    pass

    async def dispatch(self, data, notify):
        action = data["action"]
        if action == "status":
            return await self.status()
        if action == "models":
            if (await self.status())["state"] == "not_connected":
                raise CodexError("not_connected")
            return await self.models()
        if action=="generate":
            if self.interrupt_failed:
                raise CodexError("unavailable")
            if self.lock.locked() or self.inflight>=self.capacity:
                raise CodexError("busy")
            self.inflight+=1
            try:
                return await self.generate(data,notify)
            finally:
                self.inflight-=1
        if self.lock.locked():
            raise CodexError("busy")
        async with self.lock:
            if self.inflight and action in ("login","logout"):
                raise CodexError("busy")
            if action == "login":
                return await self.login()
            if action == "logout":
                return await self.disconnect()
            if action == "check":
                return await self.check(data["model"], data.get("effort"))
        raise CodexError("unavailable")


async def gateway(binary, socket_path):
    workspace = Path(socket_path).parent.parent / "arena-codex-work"
    # 由 systemd 设置的可写状态目录只属于专用执行账号。
    workspace = Path(os.environ.get("ARENA_CODEX_WORK", str(workspace)))
    workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
    rpc = AppServer(binary, workspace)
    await rpc.start()
    runner = Runner(rpc, workspace)

    async def client(reader, writer):
        async def send(result):
            writer.write(json.dumps(result,ensure_ascii=False).encode()+b"\n")
            await writer.drain()

        async def notify(event):
            if data.get("stream"):
                await send({"event":event})

        try:
            try:
                async with asyncio.timeout(5):
                    data = json.loads(await reader.readline())
                task=asyncio.create_task(runner.dispatch(data,notify))
                disconnected=asyncio.create_task(reader.read(1))
                try:
                    done,_=await asyncio.wait((task,disconnected),return_when=asyncio.FIRST_COMPLETED)
                    if task not in done:
                        return
                    result=task.result()
                finally:
                    task.cancel()
                    disconnected.cancel()
                    await asyncio.gather(task,disconnected,return_exceptions=True)
            except CodexError as exc:
                result = {"error": exc.code, "attempted": exc.attempted,
                          "input_tokens": exc.input_tokens, "output_tokens": exc.output_tokens}
            except (TimeoutError, OSError, ValueError, KeyError, TypeError):
                result = {"error": "unavailable"}
            await send(result)
        except OSError:
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    path = Path(socket_path)
    path.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(client, path=str(path), limit=768 * 1024)
    path.chmod(0o660)
    try:
        async with server:
            await rpc.process.wait()
    finally:
        await rpc.close()
        path.unlink(missing_ok=True)
    raise SystemExit("Codex App Server 已停止")


if __name__ == "__main__":
    asyncio.run(gateway(*sys.argv[1:]))
