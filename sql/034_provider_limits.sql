CREATE TABLE IF NOT EXISTS provider_limit_policies (
    pool VARCHAR(255) NOT NULL,
    kind VARCHAR(8) NOT NULL,
    model VARCHAR(255) NOT NULL,
    settings_json TEXT NOT NULL,
    updated_at VARCHAR(64) NOT NULL,
    PRIMARY KEY (pool, kind, model)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
