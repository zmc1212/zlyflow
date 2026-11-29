-- 2026-11-29: 企业级 BYOK（自带 API Key）。
-- 背景：平台 LLM 与云端视频统一使用平台配置的供应商 Key；企业客户需要用自有 Key
-- 承担上游成本。本表按（企业, 渠道）存放企业自有凭据，渠道 = llm / video。
-- 生效规则：enabled=1 且 api_key_encrypted 非空时，该企业成员的对应渠道调用/任务
-- 改走企业 Key 且不扣积分；未配置或关闭一律回退平台 Key（现状不变）。
-- 兼容性：新增独立表 + jobs 两列快照（billing_channel / billing_enterprise_id），
-- 不改既有供应商表与计费链；jobs 列由 storage.initialize 的 ensure_column 兜底。
-- 回滚方式：DROP TABLE IF EXISTS enterprise_byok_settings;
--   ALTER TABLE jobs DROP COLUMN billing_channel; ALTER TABLE jobs DROP COLUMN billing_enterprise_id;

CREATE TABLE IF NOT EXISTS enterprise_byok_settings (
    enterprise_id VARCHAR(64) NOT NULL,
    channel VARCHAR(16) NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    base_url VARCHAR(512) NULL,
    model VARCHAR(256) NULL,
    api_key_encrypted TEXT NULL,
    last_test_status VARCHAR(16) NULL,
    last_test_message VARCHAR(512) NULL,
    last_test_at VARCHAR(64) NULL,
    updated_at VARCHAR(64) NOT NULL,
    PRIMARY KEY (enterprise_id, channel)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
