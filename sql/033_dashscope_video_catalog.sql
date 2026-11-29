-- 百炼视频模型目录与同步历史。模型是否启用由管理员确认，未知能力只进入展示目录。
CREATE TABLE IF NOT EXISTS dashscope_video_models (
    workspace_key VARCHAR(192) NOT NULL,
    model_id VARCHAR(255) NOT NULL,
    display_name VARCHAR(255) NOT NULL,
    template_key VARCHAR(128) NULL,
    capabilities_json LONGTEXT NOT NULL,
    source_json LONGTEXT NULL,
    authorized TINYINT(1) NULL,
    enabled TINYINT(1) NOT NULL DEFAULT 0,
    is_missing TINYINT(1) NOT NULL DEFAULT 0,
    status VARCHAR(32) NOT NULL DEFAULT 'unknown_template',
    first_seen_at VARCHAR(64) NOT NULL,
    last_seen_at VARCHAR(64) NULL,
    last_sync_id VARCHAR(96) NULL,
    updated_at VARCHAR(64) NOT NULL,
    PRIMARY KEY (workspace_key, model_id),
    KEY idx_dashscope_video_models_status (status, enabled, is_missing)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS dashscope_video_sync_runs (
    workspace_key VARCHAR(192) NOT NULL,
    sync_id VARCHAR(96) PRIMARY KEY,
    fetched_at VARCHAR(64) NOT NULL,
    status VARCHAR(32) NOT NULL,
    model_count INTEGER NOT NULL DEFAULT 0,
    authorized_count INTEGER NOT NULL DEFAULT 0,
    message TEXT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS dashscope_video_model_snapshots (
    workspace_key VARCHAR(192) NOT NULL,
    sync_id VARCHAR(96) NOT NULL,
    model_id VARCHAR(255) NOT NULL,
    payload_json LONGTEXT NOT NULL,
    created_at VARCHAR(64) NOT NULL,
    PRIMARY KEY (sync_id, model_id),
    KEY idx_dashscope_video_snapshots_workspace (workspace_key, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
