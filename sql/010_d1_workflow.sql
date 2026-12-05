-- D1 新审批记录。已生效规则和已锁赛事保持原样。
CREATE TABLE rule_draft (
    id text PRIMARY KEY,
    base_version bigint NOT NULL REFERENCES rules(version),
    document jsonb NOT NULL,
    status text NOT NULL CHECK(status IN ('draft','review','approved','active','archived')),
    author text NOT NULL,
    submitted_by text,
    approved_by text,
    active_version bigint REFERENCES rules(version),
    note text,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX rule_draft_status ON rule_draft(status,updated_at DESC);

-- 只登记正在运行的开发服务已加载的连接名和协议，无密钥、地址与账户信息。
CREATE TABLE d1_provider_status (
    service text PRIMARY KEY,
    protocol text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

ALTER TABLE live_revision ALTER COLUMN build_id DROP NOT NULL;
