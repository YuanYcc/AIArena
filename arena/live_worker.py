"""开发阶段模型调用与真实流式事件。不参与任何正式对局。"""
import asyncio
from decimal import Decimal, InvalidOperation
import json
import logging
import re
from typing import NamedTuple

import httpx

from . import codex_link, db, live, project, vertex
from .errors import ArenaError

SYSTEM="你是 AI Arena 的参赛 Bot 开发者。只输出游戏开发包要求的文件 JSON。"
LOG=logging.getLogger("arena.live_worker")


class ProviderFailure(Exception):
    def __init__(self,message,*,code="provider_response",retryable=False,receipt=None):
        super().__init__(message)
        self.code=code
        self.retryable=retryable
        self.receipt=receipt



class ProviderResult(NamedTuple):
    text: str
    input_tokens: int | None
    output_tokens: int | None
    charge: Decimal | None
    cached: int | None = None
    written: int | None = None
    finish: str | None = None
    request_id: str | None = None


def safe_id(value):
    return value if isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9._:/-]{1,128}",value) else None


def request_id(response):
    return next((ident for name in ("x-request-id","x-goog-request-id","x-amzn-requestid","cf-ray")
                 if (ident:=safe_id(response.headers.get(name)))),None)


def counts(data, left, right):
    return tuple(data.get(k) if type(data.get(k)) is int and 0<=data[k]<=2**31-1 else None for k in (left,right))


def response_part(kind,data,*,stream=False):
    charge=cached=written=finish=None
    if kind=="vertex_gemini":
        usage=data.get("usageMetadata") or {}
        incoming,outgoing=counts(usage,"promptTokenCount","candidatesTokenCount")
        cached,thoughts=counts(usage,"cachedContentTokenCount","thoughtsTokenCount")
        if outgoing is not None and thoughts is not None:
            outgoing+=thoughts
        candidate=(data.get("candidates") or [{}])[0]
        parts=(candidate.get("content") or {}).get("parts") or []
        text="".join(p["text"] for p in parts if isinstance(p.get("text"),str) and not p.get("thought",False))
        finish=candidate.get("finishReason") or (data.get("promptFeedback") or {}).get("blockReason")
    elif kind in ("anthropic","vertex_claude"):
        usage=data.get("usage") or (data.get("message") or {}).get("usage") or {}
        incoming,outgoing=counts(usage,"input_tokens","output_tokens")
        cached,written=counts(usage,"cache_read_input_tokens","cache_creation_input_tokens")
        if incoming is not None:
            incoming+=(cached or 0)+(written or 0)
        change=data.get("delta") or {}
        if stream:
            text=change.get("text","") if change.get("type")=="text_delta" else ""
        else:
            text="".join(b["text"] for b in data.get("content",[]) if b.get("type")=="text" and isinstance(b.get("text"),str))
        finish=change.get("stop_reason") or data.get("stop_reason")
    else:
        usage=data.get("usage") or {}
        incoming,outgoing=counts(usage,"prompt_tokens","completion_tokens")
        cached,written=counts(usage.get("prompt_tokens_details") or {},"cached_tokens","cache_write_tokens")
        choice=(data.get("choices") or [{}])[0]
        text=(choice.get("delta" if stream else "message") or {}).get("content") or ""
        finish=choice.get("finish_reason")
        if kind=="openrouter":
            charge=reported(usage)
    result=ProviderResult(text if isinstance(text,str) else "",incoming,outgoing,charge,cached,written,
                          safe_id(finish),safe_id(data.get("id") or data.get("responseId")))
    if data.get("error") or data.get("type")=="error":
        detail=data.get("error")
        code=safe_id(str(detail.get("code") or detail.get("type") or detail.get("status") or "")) if isinstance(detail,dict) else None
        status=int(code) if code and code.isascii() and code.isdecimal() else 0
        temporary=status in (408,409,425,429) or 500<=status<=599 or code in (
            "overloaded_error","rate_limit_error","api_error","UNAVAILABLE","RESOURCE_EXHAUSTED","DEADLINE_EXCEEDED")
        raise ProviderFailure("供应商返回错误事件"+(f"（{code}）" if code else ""),
                              code=f"provider_{code}" if code else "provider_response",retryable=temporary,receipt=result)
    return result


def reported(data):
    try:
        value=Decimal(str(data["cost"]))
        return value if value.is_finite() and 0<=value<=1000000 else None
    except (KeyError,TypeError,ValueError,InvalidOperation):
        return None


async def provider(client,cfg,item,delta,tool=None,guard=None):
    kind=cfg["kind"]
    requested=(item.get("d1") or {}).get("effort","default")
    if requested!="default" and (kind not in ("openai","openrouter","openai_compatible")
                                 or requested not in cfg.get("reasoning_efforts",[])):
        raise ProviderFailure("供应商连接未声明支持本场的推理等级")
    if kind in vertex.KINDS:
        url,headers,payload=await vertex.request(cfg,item["provider_model"],item["prompt"],SYSTEM,
                                                  item["max_tokens"],stream=bool(cfg.get("stream")))
    else:
        anthropic=kind=="anthropic"
        headers=({"x-api-key":cfg["key"],"anthropic-version":"2023-06-01"} if anthropic
                 else {"Authorization":"Bearer "+cfg["key"]})
        payload={"model":item["provider_model"],"messages":[{"role":"user","content":item["prompt"]}]}
        if anthropic:
            payload.update(system=SYSTEM,max_tokens=item["max_tokens"])
        else:
            payload["messages"].insert(0,{"role":"system","content":SYSTEM})
            payload[cfg.get("token_field","max_completion_tokens")]=item["max_tokens"]
        options=cfg.get("live_parameters",{})
        for key in ("temperature","top_p","reasoning_effort","reasoning","thinking"):
            if key in options:
                payload[key]=options[key]
        if requested!="default":
            if kind=="openrouter":
                payload["reasoning"]={**payload.get("reasoning",{}),"effort":requested}
            else:
                payload["reasoning_effort"]=requested
        if kind=="openrouter":
            require_order=cfg.get("provider_order",[])
            payload["provider"]={"allow_fallbacks":False}
            if require_order:
                payload["provider"].update(order=require_order,only=require_order)
        url=cfg["url"].rstrip("/")+("/messages" if anthropic else "/chat/completions")
    if not cfg.get("stream"):
        if guard:
            guard()
        res=await client.post(url,json=payload,headers=headers,timeout=180)
        res.raise_for_status()
        try:
            reply=response_part(kind,res.json())
        except ProviderFailure as error:
            error.receipt=error.receipt._replace(request_id=request_id(res) or error.receipt.request_id)
            raise
        return reply._replace(request_id=request_id(res) or reply.request_id)
    chunks=[]
    inp=out=cached=written=finish=ident=None
    total=0
    charge=None
    if kind not in vertex.KINDS:
        payload["stream"]=True
        if cfg.get("stream_usage",True) and kind!="anthropic":
            payload["stream_options"]={"include_usage":True}
    if guard:
        guard()
    async with client.stream("POST",url,json=payload,headers=headers,timeout=180) as res:
        res.raise_for_status()
        ident=request_id(res)
        async for line in res.aiter_lines():
            if not line.startswith("data:"):
                continue
            raw=line[5:].strip()
            if raw=="[DONE]":
                break
            if not raw:
                continue
            failure=None
            try:
                reply=response_part(kind,json.loads(raw),stream=True)
            except ProviderFailure as error:
                failure=error
                reply=error.receipt
            inp=reply.input_tokens if reply.input_tokens is not None else inp
            out=reply.output_tokens if reply.output_tokens is not None else out
            cached=reply.cached if reply.cached is not None else cached
            written=reply.written if reply.written is not None else written
            charge=reply.charge if reply.charge is not None else charge
            finish=reply.finish or finish
            ident=ident or reply.request_id
            if failure:
                failure.receipt=ProviderResult("",inp,out,charge,cached,written,finish,ident)
                raise failure
            part=reply.text
            if part:
                total+=len(part.encode())
                if total>2*project.MAX_SOURCE:
                    receipt=ProviderResult("",inp,out,charge,cached,written,finish,ident)
                    raise ProviderFailure("流式源码超限",code="response_limit",receipt=receipt)
                chunks.append(part)
                await delta(part)
    return ProviderResult("".join(chunks),inp,out,charge,cached,written,finish,ident)


async def codex(item,delta,tool):
    dev=item.get("d1")
    result=await codex_link.request("generate",timeout=190,turn_timeout=165,stream=True,project=True,model=item["provider_model"],
           effort=item.get("provider_effort"),instructions=SYSTEM,prompt=item["prompt"],max_tokens=item["max_tokens"],
           inspect_check=not dev or dev["tools"]["diagnostics"],early_submit=bool(dev and dev["early_submit"]),
           document_lookup=bool(dev and dev["tools"].get("docs")),
           expires_at=item["deadline"].timestamp(),
           on_event=lambda event: delta(event["text"]) if event.get("type")=="delta" else tool(event))
    return ProviderResult(result.get("source") or "",result.get("input_tokens"),result.get("output_tokens"),None)


async def run(client,configs,item,invoke=provider):
    def guard():
        with db.connect() as conn:
            if not live.still_open(conn,item):
                raise live.CutoffReached

    def append(kind,data):
        with db.connect() as conn:
            if live.session(conn,item["session_id"],True,missing=True) and live.still_open(conn,item):
                live.emit(conn,"development",item["session_id"],kind,{"model":item["model_id"],**data},private=True)

    buffered=""
    sent=0.0
    async def delta(part,force=False):
        nonlocal buffered,sent
        buffered+=part
        now=asyncio.get_running_loop().time()
        if buffered and (force or len(buffered)>=300 or now-sent>=0.3):
            append("delta",{"text":buffered[:16000]})
            buffered=""
            sent=now

    async def tool(data):
        append("tool",{"type":data.get("type"),"status":data.get("status")})

    async def cancelled():
        while True:
            await asyncio.sleep(.20)
            with db.connect() as conn:
                if not live.still_open(conn,item):
                    return

    cfg=configs.get(item["service"])
    task=watch=None
    args={}
    try:
        guard()
        if cfg is None and item["service"]!=codex_link.SERVICE:
            args={"error":"供应商未配置","kind":"failed","inp":0,"out":0,"dollars":Decimal(0),
                  "usage_note":"未出站","error_code":"provider_not_configured"}
        else:
            if item["service"]==codex_link.SERVICE:
                action=codex(item,delta,tool)
            elif invoke is provider:
                action=invoke(client,cfg,item,delta,tool,guard)
            else:
                action=invoke(client,cfg,item,delta,tool)
            task=asyncio.create_task(action)
            watch=asyncio.create_task(cancelled())
            done,_=await asyncio.wait((task,watch),return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                reply=ProviderResult(*task.result())
                raw,inp,out,charge=reply[:4]
                await delta("",True)
                args={"inp":inp,"out":out,"dollars":charge,"confirmed":charge is not None,
                      "cached":reply.cached,"written":reply.written,"provider_request_id":reply.request_id}
                usage_incomplete=inp is None or out is None or inp==out==0
                try:
                    if out is not None and out>item["max_tokens"]:
                        args.update(error="供应商输出超过本轮 Token 限额",kind="failed",error_code="output_limit")
                    elif not raw or not raw.strip():
                        suffix=f"（结束原因 {reply.finish}）" if reply.finish else ""
                        args.update(error="供应商返回空文件结果"+suffix,kind="failed",error_code="empty_result",retryable=True)
                    else:
                        args["files"],args["early"]=project.submission(raw)
                except ArenaError as exc:
                    suffix=f"（结束原因 {reply.finish}）" if reply.finish else ""
                    args.update(error=str(exc)+suffix,kind="failed",error_code="invalid_result",retryable=usage_incomplete)
            else:
                watch.result()
                args={"error":"本地已取消，供应商计费待核对","kind":"local_cancelled",
                      "error_code":"local_cancelled","retryable":True}
    except asyncio.CancelledError:
        args={"error":"服务关闭，本地已取消，供应商计费待核对","kind":"local_cancelled","error_code":"shutdown","retryable":True}
        raise
    except live.CutoffReached:
        args={"error":"出站前已停止","kind":"local_cancelled","inp":0,"out":0,"dollars":Decimal(0),
              "usage_note":"未出站","error_code":"stopped_before_send"}
    except httpx.HTTPStatusError as exc:
        status=exc.response.status_code
        args={"error":f"供应商 HTTP {status}","kind":"failed","error_code":f"http_{status}",
              "provider_request_id":request_id(exc.response),"retryable":status in (408,409,425,429) or 500<=status<=599}
    except codex_link.CodexError as exc:
        args={"error":str(exc),"kind":"failed","error_code":"codex_"+exc.code}
        args.update(inp=exc.input_tokens,out=exc.output_tokens)
        args["retryable"]=exc.code not in ("quota","not_connected","credits","quota_unknown","model")
        if not exc.attempted:
            args.update(inp=0,out=0,dollars=Decimal(0),usage_note="未出站")
    except (httpx.TimeoutException,TimeoutError) as exc:
        args={"error":"供应商请求超时","kind":"failed","error_code":"timeout","retryable":True}
    except httpx.TransportError as exc:
        args={"error":"供应商连接中断（"+type(exc).__name__+"）","kind":"failed","error_code":"transport","retryable":True}
    except ProviderFailure as exc:
        args={"error":str(exc),"kind":"failed","error_code":exc.code,"retryable":exc.retryable}
        if exc.receipt:
            receipt=exc.receipt
            args.update(inp=receipt.input_tokens,out=receipt.output_tokens,dollars=receipt.charge,
                        confirmed=receipt.charge is not None,cached=receipt.cached,written=receipt.written,
                        provider_request_id=receipt.request_id)
    except (httpx.HTTPError,ValueError,KeyError,TypeError,AttributeError,ArenaError) as exc:
        message="Vertex ADC 授权不可用" if isinstance(exc,ValueError) and str(exc)=="Vertex ADC 授权不可用" else "供应商协议或配置错误（"+type(exc).__name__+"）"
        args={"error":message,"kind":"failed","error_code":"protocol","retryable":isinstance(exc,json.JSONDecodeError)}
    finally:
        tasks=[child for child in (task,watch) if child is not None]
        for child in tasks:
            child.cancel()
        if tasks:
            await asyncio.gather(*tasks,return_exceptions=True)
        if args:
            usage_code="usage_missing" if args.get("inp") is None or args.get("out") is None else (
                "zero_tokens" if args["inp"]==args["out"]==0 else None)
            if args.get("error") or usage_code:
                LOG.warning("开发调用 call=%s session=%s service=%s model=%s round=%s code=%s request_id=%s input=%s output=%s",
                            item["call"],item["session_id"],item["service"],item["provider_model"],item.get("round_no"),
                            args.get("error_code") or usage_code,args.get("provider_request_id"),args.get("inp"),args.get("out"))
            with db.connect() as conn:
                live.settle(conn,item,**args)
