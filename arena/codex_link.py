"""应用与私有 Codex 执行器的本机连接。"""
import asyncio
import json
import os

SERVICE = "codex_chatgpt"
SOCKET = "ARENA_CODEX_SOCKET"
PAUSED = {
    "not_connected": "请先授权 ChatGPT",
    "quota": "ChatGPT 额度已用完",
    "quota_unknown": "暂时无法确认 ChatGPT 额度",
    "credits": "检测到可用付费额度，编程任务已暂停",
    "unavailable": "私有 Codex 执行器不可用",
    "model": "当前 Codex 账户未提供所选模型或推理等级",
    "busy": "私有 Codex 执行器正在处理另一任务",
    "output_budget": "Codex 输出超出本场次预算",
    "turn_failed": "Codex 编程任务失败",
}


class CodexError(Exception):
    def __init__(self, code, attempted=False, input_tokens=0, output_tokens=0):
        super().__init__(PAUSED.get(code, "Codex 操作未完成"))
        self.code = code
        self.attempted = attempted
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


async def request(action, timeout=15, on_event=None, **values):
    path = os.getenv(SOCKET)
    if not path:
        raise CodexError("unavailable")
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_unix_connection(path, limit=512 * 1024)
            try:
                writer.write(json.dumps({"action": action, **values}, ensure_ascii=False).encode() + b"\n")
                await writer.drain()
                while True:
                    result = json.loads(await reader.readline())
                    if "event" not in result:
                        break
                    if on_event:
                        await on_event(result["event"])
            finally:
                writer.close()
                await writer.wait_closed()
    except (TimeoutError, OSError, ValueError) as exc:
        raise CodexError("unavailable", attempted=action == "generate") from exc
    if result.get("error"):
        raise CodexError(result["error"], result.get("attempted", False),
                         result.get("input_tokens", 0), result.get("output_tokens", 0))
    return result
