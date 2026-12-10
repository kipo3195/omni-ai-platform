CREATE TABLE IF NOT EXISTS omni_ai_message_audio_summary_execution (
    tenant_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    execution_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    request_payload LONGTEXT NOT NULL,
    request_fingerprint CHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL,
    attempt_count INT NOT NULL DEFAULT 0,
    next_retry_at DOUBLE NOT NULL DEFAULT 0,
    worker_owner VARCHAR(64) NULL,
    lease_until DOUBLE NULL,
    script_ready_at DOUBLE NULL,
    failure_reason VARCHAR(128) NULL,
    created_at DOUBLE NOT NULL,
    updated_at DOUBLE NOT NULL,
    PRIMARY KEY (tenant_id, execution_id),
    INDEX idx_mas_recovery (status, script_ready_at, next_retry_at, lease_until)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS omni_ai_message_audio_summary_speech_part (
    tenant_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    execution_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    chunk_index INT NOT NULL,
    ui_text TEXT NOT NULL,
    tts_text TEXT NOT NULL,
    PRIMARY KEY (tenant_id, execution_id, chunk_index),
    CONSTRAINT fk_omni_ai_mas_part_execution FOREIGN KEY (tenant_id, execution_id)
        REFERENCES omni_ai_message_audio_summary_execution (tenant_id, execution_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
