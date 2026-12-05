-- 按供应商连接及实际模型 ID 记录报价版本；赛事锁定自己的价格快照。
CREATE TABLE model_price (
    version bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service text NOT NULL,
    model text NOT NULL,
    effective_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    currency text NOT NULL DEFAULT 'USD' CHECK(currency='USD'),
    input numeric(18,8) CHECK(input>=0),
    output numeric(18,8) CHECK(output>=0),
    cache_read numeric(18,8) CHECK(cache_read>=0),
    cache_write numeric(18,8) CHECK(cache_write>=0),
    source text NOT NULL,
    CHECK((input IS NULL)=(output IS NULL))
);
CREATE INDEX model_price_lookup ON model_price(service,model,effective_at DESC,version DESC);
CREATE TRIGGER keep_model_price BEFORE UPDATE OR DELETE ON model_price FOR EACH ROW EXECUTE FUNCTION prevent_rewrite();

-- 公开目录估算价。起始时间为迁移录入时刻，不自动追溯历史时段。
INSERT INTO model_price(service,model,input,output,cache_read,source) VALUES
 ('openrouter','deepseek/deepseek-v4.1-flash',0.051,0.567,0.018,'https://openrouter.ai/deepseek/deepseek-v4.1-flash'),
 ('openrouter','deepseek/deepseek-v4.1-flash-20260910',0.051,0.567,0.018,'https://openrouter.ai/deepseek/deepseek-v4.1-flash-20260910'),
 ('openrouter','deepseek/deepseek-v4.1-flash-1017',0.02,0.20,0.001,'https://openrouter.ai/deepseek/deepseek-v4.1-flash-1017'),
 ('openrouter','z-ai/glm-5.3-flash',0.0356,0.0815,0.03,'https://openrouter.ai/z-ai/glm-5.3-flash'),
 ('openrouter','z-ai/glm-5.3-flash-20260826',0.0356,0.0815,0.03,'https://openrouter.ai/z-ai/glm-5.3-flash-20260826'),
 ('vertex_gemini','gemini-2.5-flash',0.30,2.50,0.03,'https://cloud.google.com/model-garden/pricing'),
 ('vertex_gemini','gemini-2.5-flash-lite',0.10,0.40,0.01,'https://cloud.google.com/model-garden/pricing');

ALTER TABLE event ADD COLUMN price_snapshot jsonb;
ALTER TABLE live_entry ADD COLUMN successful_rounds integer NOT NULL DEFAULT 0,
    ADD COLUMN transient_retries integer NOT NULL DEFAULT 0,
    ADD COLUMN retry_streak integer NOT NULL DEFAULT 0;

ALTER TABLE live_call ADD COLUMN service text,
    ADD COLUMN provider_model text,
    ADD COLUMN round_no integer,
    ADD COLUMN accepted boolean NOT NULL DEFAULT false,
    ADD COLUMN transient_error boolean NOT NULL DEFAULT false,
    ADD COLUMN prompt_hash text REFERENCES blob(hash),
    ADD COLUMN pricing jsonb,
    ADD COLUMN billing_type text NOT NULL DEFAULT 'api' CHECK(billing_type IN ('api','subscription')),
    ADD COLUMN cached_input_tokens integer,
    ADD COLUMN cache_write_tokens integer,
    ADD COLUMN usage_note text,
    ADD COLUMN error_code text,
    ADD COLUMN provider_request_id text;
CREATE INDEX live_call_round_lookup ON live_call(session_id,model_id,round_no,number DESC) WHERE NOT accepted;

UPDATE live_call c SET service=e.service,provider_model=e.provider_model,
    billing_type=CASE WHEN e.service='codex_chatgpt' THEN 'subscription' ELSE 'api' END
FROM live_entry e WHERE (c.session_id,c.model_id)=(e.session_id,e.model_id);
UPDATE live_call SET service=deleted_service,
    billing_type=CASE WHEN deleted_service='codex_chatgpt' THEN 'subscription' ELSE 'api' END
WHERE session_id IS NULL;

-- 有效轮次以成功落库的源码修订为据，旧版的 attempts 保留原义。
WITH actual AS (SELECT session_id,model_id,count(*) AS n FROM live_revision GROUP BY session_id,model_id)
UPDATE live_entry e SET successful_rounds=a.n FROM actual a
WHERE (e.session_id,e.model_id)=(a.session_id,a.model_id);
WITH linked AS (
    SELECT chosen.id,r.accepted_at FROM live_revision r
    CROSS JOIN LATERAL (
        SELECT c.id FROM live_call c WHERE (c.session_id,c.model_id)=(r.session_id,r.model_id)
        AND c.status='completed' AND c.created_at<=r.accepted_at AND c.finished_at>=r.accepted_at
        ORDER BY c.number DESC LIMIT 1
    ) chosen
), numbered AS (
    SELECT c.id,1+count(*) FILTER(WHERE l.id IS NOT NULL) OVER (
        PARTITION BY c.session_id,c.model_id ORDER BY c.number ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS n,
        l.id IS NOT NULL AS accepted
    FROM live_call c LEFT JOIN (SELECT DISTINCT id FROM linked) l USING(id) WHERE c.session_id IS NOT NULL
)
UPDATE live_call c SET accepted=n.accepted,round_no=n.n FROM numbered n WHERE c.id=n.id;
UPDATE live_entry e SET error='历史失败或报价限制已解除，可手动重试'
FROM live_session s WHERE s.id=e.session_id AND e.state='exhausted' AND
  e.successful_rounds<(s.policy->>'calls')::int AND e.error IN ('调用次数已达上限','预算不足或缺少报价');

CREATE FUNCTION arena_price_usd(p jsonb, tokens_in integer, tokens_out integer, cache_in integer, cache_write_in integer)
RETURNS numeric LANGUAGE sql IMMUTABLE STRICT AS $$
  SELECT CASE WHEN p->>'input' IS NOT NULL AND p->>'output' IS NOT NULL
      AND tokens_in+tokens_out>0 AND cache_in+cache_write_in<=tokens_in
      AND (cache_in=0 OR p->>'cache_read' IS NOT NULL)
      AND (cache_write_in=0 OR p->>'cache_write' IS NOT NULL)
    THEN ceil(((tokens_in-cache_in-cache_write_in)*(p->>'input')::numeric
         +tokens_out*(p->>'output')::numeric+cache_in*coalesce((p->>'cache_read')::numeric,0)
         +cache_write_in*coalesce((p->>'cache_write')::numeric,0)))/1000000 END
$$;

-- 有当时的已知报价及 token 才回填。既有正价和已对账免费记录不覆盖。
ALTER TABLE generation_run ADD COLUMN pricing jsonb;
ALTER TABLE generation_call ADD COLUMN pricing jsonb,
    ADD COLUMN billing_type text NOT NULL DEFAULT 'api' CHECK(billing_type IN ('api','subscription')),
    ADD COLUMN dollars numeric(18,6);

UPDATE generation_call c SET billing_type='subscription'
FROM generation_run r WHERE c.run_id=r.id AND r.service='codex_chatgpt';

CREATE FUNCTION arena_backfill_costs() RETURNS bigint LANGUAGE sql AS $$
 WITH candidates AS (
   SELECT c.id, coalesce(c.pricing,
       CASE WHEN s.policy->'rates'->c.service->>'input' IS NOT NULL THEN
           (s.policy->'rates'->c.service) || jsonb_build_object('service',c.service,'model',c.provider_model,
             'currency','USD','source','历史场次报价快照','effective_at',s.created_at) END,
       to_jsonb(quoted)) AS quote,
       c.input_tokens,c.output_tokens,coalesce(c.cached_input_tokens,0) AS cached,
       coalesce(c.cache_write_tokens,0) AS written
   FROM live_call c LEFT JOIN live_session s ON s.id=c.session_id
   LEFT JOIN LATERAL (
      SELECT p.* FROM model_price p WHERE p.service=c.service AND p.model=c.provider_model
      AND p.effective_at<=c.created_at ORDER BY p.effective_at DESC,p.version DESC LIMIT 1
   ) quoted ON c.pricing IS NULL
   WHERE c.billing_type='api' AND c.status<>'reserved' AND NOT c.provider_confirmed
     AND coalesce(c.dollars,0)=0 AND c.input_tokens IS NOT NULL AND c.output_tokens IS NOT NULL
 ), estimates AS (
   SELECT id,quote,arena_price_usd(quote,input_tokens,output_tokens,cached,written) AS dollars FROM candidates
 ), populated AS (
   UPDATE live_call c SET dollars=e.dollars,pricing=coalesce(c.pricing,e.quote)
   FROM estimates e WHERE c.id=e.id AND e.dollars>0 AND NOT c.provider_confirmed
     AND coalesce(c.dollars,0)=0 RETURNING c.id
 ), old_batch_candidates AS (
   SELECT c.id, coalesce(c.pricing,to_jsonb(quoted)) AS quote,c.input_tokens,c.output_tokens
   FROM generation_call c JOIN generation_run r ON r.id=c.run_id
   LEFT JOIN LATERAL (
      SELECT p.* FROM model_price p WHERE p.service=r.service AND p.model=r.provider_model
      AND p.effective_at<=c.started_at ORDER BY p.effective_at DESC,p.version DESC LIMIT 1
   ) quoted ON c.pricing IS NULL
   WHERE c.billing_type='api' AND c.finished_at IS NOT NULL AND coalesce(c.dollars,0)=0
 ), old_batch_estimates AS (
   SELECT id,quote,arena_price_usd(quote,input_tokens,output_tokens,0,0) AS dollars FROM old_batch_candidates
 ), old_batch_populated AS (
   UPDATE generation_call c SET dollars=e.dollars,pricing=coalesce(c.pricing,e.quote)
   FROM old_batch_estimates e WHERE c.id=e.id AND e.dollars>0 AND coalesce(c.dollars,0)=0 RETURNING c.id
 )
 SELECT (SELECT count(*) FROM populated)+(SELECT count(*) FROM old_batch_populated)
$$;
SELECT arena_backfill_costs();
