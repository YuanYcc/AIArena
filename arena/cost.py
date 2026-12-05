"""按主办方实际采购价估算资源成本。金额以美元记录。"""
from decimal import Decimal, InvalidOperation, ROUND_CEILING

from . import rules
from .db import jsonb
from .errors import require


def rates(conn):
    return conn.execute("SELECT config FROM cost_rates WHERE singleton").fetchone()["config"]


def update(conn,config):
    require(isinstance(config,dict) and set(config)=={"slot_hour","services"},"成本配置格式无效")
    services=config["services"]
    require(isinstance(services,dict) and len(services)<=30,"供应商价格配置无效")
    result={"slot_hour":str(rules.number(config["slot_hour"],0,1000)),"services":{}}
    for name,service in services.items():
        require(len(name)<=64 and isinstance(service,dict) and set(service)=={"input","output"},"输入或输出报价格式无效")
        result["services"][name]={key:str(rules.number(service[key],0,100000)) for key in ("input","output")}
    prev=rates(conn)
    conn.execute("UPDATE cost_rates SET config=%s WHERE singleton",(jsonb(result),))
    return prev,result


def catalog(conn,at=None):
    return list(conn.execute("""SELECT DISTINCT ON (service,model) * FROM model_price
        WHERE effective_at<=coalesce(%s,clock_timestamp())
        ORDER BY service,model,effective_at DESC,version DESC""",(at,)))


def freeze_event(conn,event):
    frozen={"models":catalog(conn),"captured_at":conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]}
    return conn.execute("UPDATE event SET price_snapshot=%s WHERE id=%s RETURNING *",(jsonb(frozen),event["id"])).fetchone()


def quote(snapshot,service,model):
    from .codex_link import SERVICE
    base={"service":service,"model":model,"currency":"USD"}
    if service==SERVICE:
        return {**base,"billing_type":"subscription","source":"https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan"}
    price=next((p for p in snapshot["models"] if (p["service"],p["model"])==(service,model)),None)
    return {**base,"billing_type":"api",**(price or {"source":"待核实","input":None,"output":None})}


def price_for_entry(policy,entry):
    service=entry["service"]
    model=entry["provider_model"]
    frozen=policy.get("price_snapshot")
    if frozen is not None:
        return quote(frozen,service,model)
    price=quote({"models":[]},service,model)
    legacy=policy.get("rates",{}).get(service)
    if legacy and price["billing_type"]=="api":
        price.update(legacy,source="历史场次报价快照")
    return price


def money(rate,inp,out,cached=0,written=0):
    if (not rate or rate.get("billing_type")=="subscription" or rate.get("input") is None
            or rate.get("output") is None or inp is None or out is None or inp+out<=0):
        return None
    cached,written=cached or 0,written or 0
    if cached+written>inp or (cached and rate.get("cache_read") is None) or (written and rate.get("cache_write") is None):
        return None
    raw=(Decimal(str(rate["input"]))*(inp-cached-written)+Decimal(str(rate["output"]))*out+
         Decimal(str(rate.get("cache_read") or 0))*cached+
         Decimal(str(rate.get("cache_write") or 0))*written)/1_000_000
    return raw.quantize(Decimal("0.000001"),rounding=ROUND_CEILING)


def publish_price(conn,data):
    from . import admin
    from .codex_link import SERVICE
    service=admin.identifier(data.get("service"))
    require(service!=SERVICE,"Codex 订阅不设置美元单价")
    model=admin.text(data.get("model"),200)
    require(data.get("currency","USD")=="USD","当前预算仅支持 USD")
    source=admin.text(data.get("source"),500)
    prices=[data.get(k) for k in ("input","output","cache_read","cache_write")]
    require(all(isinstance(p,(int,float,str)) or p is None for p in prices),"请输入单价或留空")
    normalized=[]
    for raw in prices:
        try:
            p=Decimal(str(raw)) if raw not in (None,"") else None
            require(p is None or (p.is_finite() and 0<=p<=100000 and p.as_tuple().exponent>=-8),
                    "单价须为 0 至 100000，最多八位小数")
        except InvalidOperation:
            require(False,"单价格式无效")
        normalized.append(p)
    require((normalized[0] is None)==(normalized[1] is None),"输入及输出价格需同时填写或同时留空")
    require(normalized[0] is not None or normalized[2:]==[None,None],"待核实报价请留空缓存单价")
    effective=admin.timestamp(data["effective_at"]) if data.get("effective_at") else None
    before=conn.execute("""SELECT * FROM model_price WHERE service=%s AND model=%s
        ORDER BY effective_at DESC,version DESC LIMIT 1""",(service,model)).fetchone()
    after=conn.execute("""INSERT INTO model_price(service,model,effective_at,input,output,cache_read,cache_write,source)
        VALUES (%s,%s,coalesce(%s,clock_timestamp()),%s,%s,%s,%s,%s) RETURNING *""",
        (service,model,effective,*normalized,source)).fetchone()
    return before,after


def catalog_view(conn):
    prices=catalog(conn)
    pairs={(p["service"],p["model"]) for p in prices}
    pairs.update((r["service"],r["provider_model"]) for r in conn.execute(
        "SELECT DISTINCT service,provider_model FROM model WHERE service IS NOT NULL AND provider_model IS NOT NULL"))
    return [quote({"models":prices},service,model) for service,model in sorted(pairs)]


def usage(conn):
    kind=list(conn.execute("""SELECT j.kind,coalesce(sum(extract(epoch FROM
          (coalesce(finish.stopped,clock_timestamp())-a.created_at))),0) AS seconds
          FROM attempt_log a JOIN job j ON j.id=a.job_id LEFT JOIN LATERAL
            (SELECT min(b.created_at) AS stopped FROM attempt_log b WHERE b.job_id=a.job_id
             AND b.attempt=a.attempt AND b.state<>'leased') finish ON true
          WHERE a.state='leased' GROUP BY j.kind"""))
    agents=list(conn.execute("""SELECT r.service,r.provider_model AS model,
        coalesce(sum(c.input_tokens),0) AS input,coalesce(sum(c.output_tokens),0) AS output,
        sum(c.dollars) FILTER(WHERE c.billing_type='api') AS usd,
        count(*) FILTER(WHERE c.billing_type='api' AND c.dollars IS NULL) AS unpriced,
        count(*) FILTER(WHERE c.billing_type='subscription') AS subscription_calls
        FROM generation_run r LEFT JOIN generation_call c ON c.run_id=r.id
        GROUP BY r.service,r.provider_model ORDER BY r.service,r.provider_model"""))
    cfg=rates(conn)
    for entry in kind:
        entry["seconds"]=int(entry["seconds"])
        amount=Decimal(cfg["slot_hour"])*entry["seconds"]/3600
        entry["usd"]=str(amount.quantize(Decimal(".001"))) if cfg["slot_hour"]!="0" else None
    return {"config":cfg,"jobs":kind,"providers":agents,"model_prices":catalog_view(conn)}
