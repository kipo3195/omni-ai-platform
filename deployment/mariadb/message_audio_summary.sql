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

CREATE TABLE IF NOT EXISTS omni_ai_message_audio_summary_audio (
    tenant_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    execution_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    audio_ref VARCHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'RUNNING',
    next_index INT NOT NULL DEFAULT 0,
    attempt_count INT NOT NULL DEFAULT 0,
    next_retry_at DOUBLE NOT NULL DEFAULT 0,
    worker_owner VARCHAR(64) NULL,
    lease_until DOUBLE NULL,
    synthesis_options LONGTEXT NOT NULL,
    expires_at VARCHAR(40) NOT NULL,
    failure_reason VARCHAR(128) NULL,
    created_at DOUBLE NOT NULL,
    updated_at DOUBLE NOT NULL,
    PRIMARY KEY (tenant_id, execution_id),
    UNIQUE KEY uk_mas_audio_ref (audio_ref),
    INDEX idx_mas_audio_recovery (status, next_retry_at, lease_until),
    CONSTRAINT fk_omni_ai_mas_audio_execution FOREIGN KEY (tenant_id, execution_id)
        REFERENCES omni_ai_message_audio_summary_execution (tenant_id, execution_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS omni_ai_message_audio_summary_audio_chunk (
    tenant_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    execution_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    chunk_index INT NOT NULL,
    chunk_payload TEXT NOT NULL,
    PRIMARY KEY (tenant_id, execution_id, chunk_index),
    CONSTRAINT fk_omni_ai_mas_chunk_audio FOREIGN KEY (tenant_id, execution_id)
        REFERENCES omni_ai_message_audio_summary_audio (tenant_id, execution_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS omni_ai_message_audio_summary_tts_generation (
    tenant_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    execution_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    worker_owner VARCHAR(64) NOT NULL,
    lease_until DOUBLE NOT NULL,
    chunk_attempts TEXT NOT NULL,
    PRIMARY KEY (tenant_id, execution_id),
    CONSTRAINT fk_omni_ai_mas_generation_audio FOREIGN KEY (tenant_id, execution_id)
        REFERENCES omni_ai_message_audio_summary_audio (tenant_id, execution_id) ON DELETE CASCADE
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
