"""D1.2-r2 后端回归。所有供应商响应均由本地模拟，测试不执行正式对局。"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json

import httpx
import pytest

from arena import cost, db, formats, live, live_worker
from arena.errors import ArenaError
from test_d1 import event_data, preview
from test_integration import ORIGIN, add_model, api_client, call
from test_live import data, setup, take


def price(client, service, model, rate, **other):
    return call(client,"cost.model_price",{
        "service":service,"model":model,"input":rate,"output":rate,"source":"模拟报价",**other})


def scene(client, models, **dev):
    config=event_data(models,tools={"compile":False,"tests":False},**dev)
    event=call(client,"d1.create",config)
    return event,call(client,"d1.start_development",{"id":event["id"]})


def live_detail(client,row):
    return client.get("/api/admin/live/development/"+row["id"]).json()


@pytest.mark.parametrize("event_budget,global_budget",[(None,None),("0.001","0.001")])
def test_unknown_catalog_does_not_block_development(api_client,event_budget,global_budget,caplog):
    client,_=api_client
    assert client.get("/api/admin/state").json()["cost"]["config"]=={"services":{},"slot_hour":"0"}
    _,ids,row=setup(client,2,model_dollars="0.8",event_dollars=event_budget,output_tokens=16000,calls=4)
    call(client,"live.control",{"global_dollars":global_budget})
    call(client,"live.arm",{"id":row["id"]})
    items=[take(),take()]
    assert all(items) and {item["model_id"] for item in items}==set(ids)
    details=live_detail(client,row)
    assert details["usage"]["unpriced"]==2
    assert all(m["price_unverified"] for m in details["models"])
    assert all(c["dollars"] is None and c["provider_model"] for c in details["calls"])
    assert "费用未定价、需人工核对" in caplog.text


def test_model_quoting_snapshot_cache_and_known_limit(api_client):
    client,_=api_client
    ids=["one","two"]
    for model in ids:
        add_model(client,model)
    price(client,"mock","one","0.25",cache_read="0.05")
    price(client,"mock","two","1")
    old=call(client,"d1.create",event_data(ids,model_dollars="0.8",tools={"compile":False,"tests":False}))
    price(client,"mock","one","10000")
    first=call(client,"d1.start_development",{"id":old["id"]})
    original=take()
    assert original["provider_model"]=="one" and Decimal(original["rate"]["output"])==Decimal(".25")
    assert cost.money(original["rate"],100,100,50)==Decimal(".000040")
    assert cost.money({**original["rate"],"cache_read":None},100,100,50) is None
    with db.connect() as conn:
        assert live.settle(conn,original,data("one"),inp=100,out=100,cached=50)
    other=take()
    assert other["provider_model"]=="two" and Decimal(other["rate"]["output"])==1
    call(client,"live.cancel",{"id":first["id"]})
    _,latest=scene(client,ids,model_dollars="0.8")
    assert take()["provider_model"]=="two"
    assert take() is None
    details=live_detail(client,latest)
    assert "预算不足" in details["models"][0]["error"]
    with db.connect() as conn:
        calls=conn.execute("SELECT pricing, dollars FROM live_call WHERE id=%s",(original["call"],)).fetchone()
        assert Decimal(calls["pricing"]["output"])==Decimal(".25")
        assert calls["dollars"]==Decimal(".000040")
        assert live.estimate_input("a"*90+"汉字"*20)<len(("a"*90+"汉字"*20).encode())


async def test_subscription_counts_without_using_any_dollar_budget(api_client,monkeypatch):
    client,_=api_client
    _,ids,row=setup(client,2,model_dollars="0.001",event_dollars="0.001",calls=4)
    call(client,"live.control",{"global_dollars":"0.001"})
    with db.connect() as conn:
        conn.execute("""UPDATE live_entry SET service='codex_chatgpt',provider_model='mock-gpt'
            WHERE session_id=%s AND model_id=%s""",(row["id"],ids[0]))
    call(client,"live.arm",{"id":row["id"]})
    item=take()
    assert item["rate"]["billing_type"]=="subscription"
    async def fake(*args):
        return json.dumps({"files":data("sub")}),26557,2362,Decimal(99)
    monkeypatch.setattr(live_worker,"codex",fake)
    await live_worker.run(None,{},item)
    details=live_detail(client,row)
    recorded=details["calls"][0]
    assert recorded["dollars"] is None and recorded["accepted"]
    assert details["usage"]["input"]==26557 and details["usage"]["output"]==2362
    assert Decimal(details["usage"]["dollars"])==0 and details["usage"]["subscription_calls"]==1
    assert details["usage"]["unpriced"]==0


async def test_transient_failures_retry_same_prompt_and_count_only_successes(api_client,caplog):
    client,_=api_client
    ids=["bot-a","bot-b"]
    for model in ids:
        add_model(client,model)
    _,row=scene(client,ids,calls=4)
    with db.connect() as conn:
        conn.execute("UPDATE live_entry SET retry_at=now()+interval '1 hour' WHERE model_id='bot-b'")

    def fails(attempt):
        async def provider(*args):
            req=httpx.Request("POST","https://simulate.invalid")
            if attempt in (0,2):
                status=429 if attempt==0 else 503
                response=httpx.Response(status,request=req,headers={"X-Request-Id":"fake-request"})
                response.raise_for_status()
            if attempt==1:
                raise httpx.ReadTimeout("internal-only token",request=req)
            return "",0,0,None
        return provider

    original=take()
    for attempt in range(4):
        item=original if attempt==0 else take()
        assert item["round_no"]==1 and item["prompt"]==original["prompt"]
        await live_worker.run(None,{"mock":{}},item,fails(attempt))
        with db.connect() as conn:
            retry=conn.execute("""SELECT state,retry_at>clock_timestamp() AS future FROM live_entry
                  WHERE session_id=%s AND model_id='bot-a'""",(row["id"],)).fetchone()
            assert retry=={"state":"queued" if attempt<3 else "exhausted","future":True}
            conn.execute("UPDATE live_entry SET retry_at=clock_timestamp() WHERE model_id='bot-a'")
    assert take() is None
    detail=live_detail(client,row)
    model=detail["models"][0]
    assert (model["attempts"],model["successful_rounds"],model["transient_retries"])==(4,0,3)
    assert model["can_retry"] and {c["error_code"] for c in detail["calls"]}=={"http_429","timeout","http_503","empty_result"}
    assert "internal-only token" not in caplog.text
    path=f"/api/admin/live/development/{row['id']}/calls/{original['call']}/prompt"
    assert client.get(path,headers={"Cookie":""}).status_code==401
    assert client.get(path).json()["prompt"]==original["prompt"]
    assert "provider_request_id" not in client.get("/api/live/development/"+row["id"]).text
    call(client,"live.retry",{"id":row["id"],"model":"bot-a"})
    async def valid(*args):
        return json.dumps({"files":data("revision")}),None,None,None
    for round_no in range(1,5):
        item=take()
        assert item and item["round_no"]==round_no
        if round_no==1:
            assert item["prompt"]==original["prompt"]
        await live_worker.run(None,{"mock":{}},item,valid)
    assert take() is None
    m=live_detail(client,row)["models"][0]
    assert (m["attempts"],m["successful_rounds"],m["transient_retries"],m["can_retry"])==(8,4,4,False)
    assert "已用完 4/4 成功轮次" in m["error"]
    error=preview(client,"live.retry",{"id":row["id"],"model":"bot-a"})
    assert error.status_code==409 and "已用完 4/4 成功轮次" in error.text


def test_backfill_with_price_at_call_time_only_and_reported_free_is_untouched(api_client):
    client,_=api_client
    _,ids,row=setup(client,2)
    call(client,"live.arm",{"id":row["id"]})
    item,free=take(),take()
    with db.connect() as conn:
        for index,c in enumerate((item,free)):
            live.settle(conn,c,data(str(index)),inp=800000,out=100000,dollars=Decimal(0) if index else None,confirmed=bool(index))
        # 还原旧版记录形态，模拟能够证明旧报价的回填。
        conn.execute("UPDATE live_call SET pricing=NULL,created_at=now()-interval '2 day'")
    price(client,"fake",ids[0],"3")
    assert call(client,"cost.backfill",{})["updated"]==0
    price(client,"fake",ids[0],"1",effective_at=(datetime.now(timezone.utc)-timedelta(days=3)).isoformat())
    price(client,"fake",ids[1],"5",effective_at=(datetime.now(timezone.utc)-timedelta(days=3)).isoformat())
    assert call(client,"cost.backfill",{})["updated"]==1
    assert call(client,"cost.backfill",{})["updated"]==0
    with db.connect() as conn:
        rows=list(conn.execute("SELECT provider_model,dollars,pricing FROM live_call ORDER BY provider_model"))
        assert rows[0]["dollars"]==Decimal(".9") and Decimal(rows[0]["pricing"]["input"])==1
        assert rows[1]["dollars"]==0 and rows[1]["pricing"] is None


@pytest.mark.parametrize("field",["best_of","advance_best_of","elimination_best_of"])
def test_legacy_odd_series_patch(field):
    for value in (119,19999):
        assert formats.validate({field:value})[field]==value
    for value in (20000,20001,120):
        with pytest.raises(ArenaError,match=field):
            formats.validate({field:value})


def test_ffa_turn_limits_and_hidden_legacy_inputs(api_client):
    client,_=api_client
    ids=["mock-a","mock-b","mock-c","mock-d"]
    for name in ids:
        add_model(client,name)
    cfg=event_data(ids)
    plan={"stages":[{"title":"多人测试","mode":"ffa","group_size":4,"series":{"games":119}}],"confirmed":True}
    cfg.update(stage_plan=plan,turns=119,format={"format":"single_round","best_of":120})
    response=client.post("/api/admin/d12/estimate",headers={"Origin":ORIGIN},json=cfg)
    assert response.status_code==200 and response.json()["matches"]==119
    created=call(client,"d1.create",cfg)
    assert created["options"]["turns"]==119
    for turns in (0,599):
        invalid={**cfg,"turns":turns}
        for r in (client.post("/api/admin/d12/estimate",headers={"Origin":ORIGIN},json=invalid),
                  preview(client,"d1.create",invalid)):
            assert r.status_code==422 and all(term in r.text for term in ("turns",str(turns),"4","120"))
    for bad in (119,3):
        invalid_plan={"stages":[{**plan["stages"][0],"group_size":bad}]}
        invalid=preview(client,"d1.create",{**cfg,"stage_plan":invalid_plan})
        assert invalid.status_code==422 and "stages[1].group_size" in invalid.text and f"当前值 {bad}" in invalid.text


async def test_vertex_and_openrouter_receipts_are_parsed_without_real_calls(monkeypatch):
    async def send(*_):
        pass
    async def vertex_request(*args,**kwargs):
        return "https://simulate.invalid/vertex",{},{}
    monkeypatch.setattr(live_worker.vertex,"request",vertex_request)
    gemini={"candidates":[{"content":{"parts":[{"text":"隐含思路","thought":True},{"text":"代码"}]}}],
            "usageMetadata":{"promptTokenCount":40,"candidatesTokenCount":20,"thoughtsTokenCount":5,"cachedContentTokenCount":10}}
    lines=[
        {"id":"test-receipt","usage":{"prompt_tokens":13,"completion_tokens":7,"cost":"0.000008"}},
        {"error":{"code":429,"message":"不应透传的内容"}},
    ]
    route=lambda request: httpx.Response(200,json=gemini,headers={"X-Goog-Request-Id":"mock-vertex"}
        ) if request.url.path=="/vertex" else httpx.Response(200,text="".join("data: "+json.dumps(x)+"\n\n" for x in lines))
    async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as client:
        item={"provider_model":"mock","prompt":"local only","max_tokens":1000}
        result=await live_worker.provider(client,{"kind":"vertex_gemini"},item,send)
        assert result[:3]==("代码",40,25) and result.cached==10 and result.request_id=="mock-vertex"
        with pytest.raises(live_worker.ProviderFailure) as failure:
            await live_worker.provider(client,{"kind":"openrouter","key":"mock","url":"https://simulate.invalid","stream":True},item,send)
        err=failure.value
        assert err.retryable and err.code=="provider_429" and "不应透传" not in str(err)
        assert err.receipt.charge==Decimal(".000008") and err.receipt.request_id=="test-receipt"
