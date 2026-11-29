-- Durable cloud-video submit tracker.  The runtime also creates this table
-- for isolated SQLite tests; MySQL deployments load it with the normal schema.
CREATE TABLE IF NOT EXISTS provider_video_capacity_tasks (
    task_id VARCHAR(64) PRIMARY KEY,
    provider_key VARCHAR(64) NOT NULL,
    model VARCHAR(255) NOT NULL DEFAULT '',
    client_ref VARCHAR(255) NULL,
    remote_task_id VARCHAR(512) NULL,
    state VARCHAR(32) NOT NULL,
    error_message TEXT NULL,
    created_at VARCHAR(64) NOT NULL,
    updated_at VARCHAR(64) NOT NULL,
    expires_at VARCHAR(64) NULL,
    UNIQUE KEY uk_provider_video_capacity_ref (provider_key, model, client_ref),
    KEY idx_provider_video_capacity_state (provider_key, state),
    KEY idx_provider_video_capacity_remote (provider_key, remote_task_id(191))
);
