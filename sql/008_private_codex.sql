-- 追加私有编程渠道字段，保留已有任务和场次截止时间。
ALTER TABLE model ADD COLUMN provider_effort text;
ALTER TABLE generation_run ADD COLUMN provider_effort text;
ALTER TABLE generation_run DROP CONSTRAINT generation_run_status_check;
ALTER TABLE generation_run ADD CONSTRAINT generation_run_status_check
    CHECK(status IN ('queued','running','complete','failed','paused'));
