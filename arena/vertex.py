"""Google Vertex AI 推理。只有可信开发进程使用 ADC。"""
import asyncio
from functools import lru_cache
import re
from threading import Lock

from .errors import require

KINDS=("vertex_claude","vertex_gemini")
TOKEN_SCOPE="https://www.googleapis.com/auth/cloud-platform"
_auth_lock=Lock()


def validate(config):
    project=config.get("project")
    location=config.get("location")
    require(isinstance(project,str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{4,62}",project),"Vertex 项目 ID 无效")
    require(isinstance(location,str) and re.fullmatch(r"[a-z][a-z0-9-]{0,35}",location),"Vertex 区域无效")
    require(config["kind"]=="vertex_claude" or location not in ("us","eu"),"Gemini 请指定 global 或具体区域")


@lru_cache(maxsize=1)
def credentials():
    import google.auth
    return google.auth.default(scopes=[TOKEN_SCOPE])[0]


def header():
    from google.auth.exceptions import GoogleAuthError
    from google.auth.transport.requests import Request

    try:
        with _auth_lock:
            auth=credentials()
            if not auth.valid:
                auth.refresh(Request())
            return {"Authorization":"Bearer "+auth.token}
    except GoogleAuthError as exc:
        raise ValueError("Vertex ADC 授权不可用") from exc


async def request(config,model,user,system,max_tokens,stream=False):
    validate(config)
    require(isinstance(model,str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@-]{0,127}",model),"Vertex 模型 ID 无效")
    location=config["location"]
    if location=="global":
        endpoint="aiplatform.googleapis.com"
    elif location in ("us","eu"):
        endpoint=f"aiplatform.{location}.rep.googleapis.com"
    else:
        endpoint=f"{location}-aiplatform.googleapis.com"
    claude=config["kind"]=="vertex_claude"
    publisher,method=("anthropic","rawPredict") if claude else ("google","generateContent")
    if stream:
        method="streamRawPredict" if claude else "streamGenerateContent?alt=sse"
    url=f"https://{endpoint}/v1/projects/{config['project']}/locations/{location}/publishers/{publisher}/models/{model}:{method}"
    if claude:
        payload={"anthropic_version":"vertex-2023-10-16","system":system,"max_tokens":max_tokens,
                 "messages":[{"role":"user","content":user}]}
        if stream:
            payload["stream"]=True
    else:
        payload={"systemInstruction":{"parts":[{"text":system}]},
                 "contents":[{"role":"user","parts":[{"text":user}]}],
                 "generationConfig":{"maxOutputTokens":max_tokens}}
    return url,await asyncio.to_thread(header),payload


async def call(client,config,model,user,system,max_tokens,timeout,guard=None):
    url,headers,payload=await request(config,model,user,system,max_tokens)
    if guard:
        guard()
    response=await client.post(url,json=payload,headers=headers,timeout=timeout)
    response.raise_for_status()
    data=response.json()
    if config["kind"]=="vertex_claude":
        usage=data.get("usage",{})
        text="\n".join(item["text"] for item in data["content"] if item.get("type")=="text")
        return text,usage.get("input_tokens",0),usage.get("output_tokens",0)
    usage=data.get("usageMetadata",{})
    candidates=data.get("candidates") or []
    parts=candidates[0].get("content",{}).get("parts",[]) if candidates else []
    text="\n".join(item["text"] for item in parts if "text" in item and not item.get("thought",False))
    return text,usage.get("promptTokenCount",0),usage.get("candidatesTokenCount",0)+usage.get("thoughtsTokenCount",0)
