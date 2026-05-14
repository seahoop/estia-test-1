# Eric Du
# 05/13/2026
# Estia GoPro Capture
# SQLite Schema Definitions

# This module holds the full DDL for the Estia capture database.
# All video blobs live on disk or in cloud storage; this DB stores only
# metadata and pointers. WAL mode and foreign keys are enabled globally.

# DDL executed by store.init_db() to create all tables if they don't exist
SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS sessions (
    session_id            TEXT PRIMARY KEY,
    job_id                TEXT NOT NULL,
    state                 TEXT NOT NULL DEFAULT 'created',
    adapter_type          TEXT NOT NULL DEFAULT 'gopro',
    camera_serial         TEXT,
    camera_model          TEXT,
    battery_pct_start     INTEGER,
    sd_free_mb_start      INTEGER,
    sd_total_mb_start     INTEGER,
    overheating_at_start  INTEGER NOT NULL DEFAULT 0,
    started_at            TEXT,
    stopped_at            TEXT,
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    error_message         TEXT,
    pre_recording_files   TEXT    -- JSON list of camera filenames present before recording
);

CREATE TABLE IF NOT EXISTS clips (
    clip_id               TEXT PRIMARY KEY,
    session_id            TEXT NOT NULL REFERENCES sessions(session_id),
    camera_filename       TEXT NOT NULL,     -- e.g. GX010001.MP4
    chapter_num           INTEGER,           -- 1, 2, 3… (from CC in filename)
    recording_num         TEXT,              -- e.g. "0001" (the NNNN in filename)
    local_path            TEXT,
    byte_size             INTEGER,
    sha256                TEXT,
    duration_seconds      REAL,
    state                 TEXT NOT NULL DEFAULT 'pending',
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    error_message         TEXT
);

CREATE TABLE IF NOT EXISTS upload_jobs (
    upload_job_id         TEXT PRIMARY KEY,
    clip_id               TEXT NOT NULL REFERENCES clips(clip_id),
    idempotency_key       TEXT NOT NULL UNIQUE,
    storage_provider      TEXT NOT NULL DEFAULT 'local',
    storage_key           TEXT,
    state                 TEXT NOT NULL DEFAULT 'pending',
    byte_size             INTEGER,
    file_sha256           TEXT,
    retry_count           INTEGER NOT NULL DEFAULT 0,
    max_retries           INTEGER NOT NULL DEFAULT 5,
    last_error            TEXT,
    upload_url            TEXT,
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    uploaded_at           TEXT,
    next_retry_at         TEXT
);

CREATE TABLE IF NOT EXISTS upload_attempts (
    attempt_id            TEXT PRIMARY KEY,
    upload_job_id         TEXT NOT NULL REFERENCES upload_jobs(upload_job_id),
    started_at            TEXT NOT NULL,
    finished_at           TEXT,
    success               INTEGER,        -- 0 or 1
    error_message         TEXT,
    bytes_uploaded        INTEGER
);

CREATE TABLE IF NOT EXISTS events (
    event_id              TEXT PRIMARY KEY,
    entity_type           TEXT NOT NULL,   -- 'session' | 'clip' | 'upload_job'
    entity_id             TEXT NOT NULL,
    event_type            TEXT NOT NULL,   -- 'state_change' | 'error' | 'info'
    from_state            TEXT,
    to_state              TEXT,
    message               TEXT,
    created_at            TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_clips_session   ON clips(session_id);
CREATE INDEX IF NOT EXISTS idx_uploads_clip    ON upload_jobs(clip_id);
CREATE INDEX IF NOT EXISTS idx_uploads_state   ON upload_jobs(state);
CREATE INDEX IF NOT EXISTS idx_events_entity   ON events(entity_id);
"""
