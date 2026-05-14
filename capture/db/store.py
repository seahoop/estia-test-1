# Eric Du
# 05/13/2026
# Estia GoPro Capture
# Database Store

# This module provides all database operations for the Estia capture pipeline.
# It uses raw sqlite3 (no ORM): every public function opens its own connection,
# performs its work, and closes. Thread-safety is achieved via WAL mode and
# per-call connections rather than a shared connection pool.

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .schema import SCHEMA_SQL

# Default DB path is one directory above this package (project root)
_DEFAULT_DB = Path(__file__).parent.parent.parent / "estia.db"


# Behavior: Return the current UTC time as an ISO-8601 string.
#
# Exceptions: No exceptions
#
# Return: ISO-8601 UTC timestamp string
def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# Behavior: Generate a random UUID4 string for use as a primary key.
#
# Exceptions: No exceptions
#
# Return: UUID4 string
def _uuid() -> str:
    return str(uuid.uuid4())


# Behavior: Open a new SQLite connection with WAL mode and foreign keys enabled.
#           Callers are responsible for closing the connection (use as context manager).
#
# Exceptions: No exceptions
#
# Return: sqlite3.Connection with row_factory set to sqlite3.Row
#
# Parameters:
#       db_path: Path to the SQLite file to open
def get_connection(db_path: Path = _DEFAULT_DB) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


# Behavior: Execute the full schema DDL to create all tables and indexes if absent.
#
# Exceptions: No exceptions
#
# Return: Nothing
#
# Parameters:
#       db_path: Path to the SQLite file to initialise
def init_db(db_path: Path = _DEFAULT_DB) -> None:
    with get_connection(db_path) as conn:
        conn.executescript(SCHEMA_SQL)


# ─── Sessions ────────────────────────────────────────────────────────────────

# Behavior: Insert a new session row in the 'created' state and return it.
#
# Exceptions: No exceptions
#
# Return: Dict of the newly created session row
#
# Parameters:
#       job_id: external job identifier provided by the caller
#
#       adapter_type: camera adapter type (always "gopro")
#
#       db_path: Path to the SQLite database file
def create_session(job_id: str, adapter_type: str = "gopro",
                   db_path: Path = _DEFAULT_DB) -> dict:
    session_id = _uuid()
    now = _now()
    row = dict(
        session_id=session_id,
        job_id=job_id,
        state="created",
        adapter_type=adapter_type,
        created_at=now,
        updated_at=now,
    )
    with get_connection(db_path) as conn:
        conn.execute("""
            INSERT INTO sessions (session_id, job_id, state, adapter_type, created_at, updated_at)
            VALUES (:session_id, :job_id, :state, :adapter_type, :created_at, :updated_at)
        """, row)
    # Log the initial creation event
    _log_event("session", session_id, "state_change", None, "created",
               "Session created", db_path)
    return get_session(session_id, db_path)


# Behavior: Fetch a single session row by ID.
#
# Exceptions: No exceptions
#
# Return: Dict of the session row, or None if not found
#
# Parameters:
#       session_id: UUID of the session to fetch
#
#       db_path: Path to the SQLite database file
def get_session(session_id: str, db_path: Path = _DEFAULT_DB) -> Optional[dict]:
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    return dict(row) if row else None


# Behavior: Return all session rows ordered by creation time (newest first).
#
# Exceptions: No exceptions
#
# Return: List of session row dicts
#
# Parameters:
#       db_path: Path to the SQLite database file
def list_sessions(db_path: Path = _DEFAULT_DB) -> list[dict]:
    with get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM sessions ORDER BY created_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


# Behavior: Update arbitrary fields on a session row and log a state_change event
#           if the state field changed. Returns the refreshed row.
#
# Exceptions: No exceptions
#
# Return: Updated session row dict, or None if session not found
#
# Parameters:
#       session_id: UUID of the session to update
#
#       db_path: Path to the SQLite database file
#
#       **fields: column=value pairs to apply (updated_at is always set automatically)
def update_session(session_id: str, db_path: Path = _DEFAULT_DB,
                   **fields) -> Optional[dict]:
    if not fields:
        return get_session(session_id, db_path)
    fields["updated_at"] = _now()
    set_clause = ", ".join(f"{k} = :{k}" for k in fields)
    fields["session_id"] = session_id

    old = get_session(session_id, db_path)
    old_state = old["state"] if old else None

    with get_connection(db_path) as conn:
        conn.execute(
            f"UPDATE sessions SET {set_clause} WHERE session_id = :session_id",
            fields,
        )
    new_state = fields.get("state")
    if new_state and new_state != old_state:
        _log_event("session", session_id, "state_change", old_state, new_state,
                   fields.get("error_message"), db_path)
    return get_session(session_id, db_path)


# ─── Clips ───────────────────────────────────────────────────────────────────

# Behavior: Insert a new clip row in the 'pending' state and return it.
#
# Exceptions: No exceptions
#
# Return: Dict of the newly created clip row
#
# Parameters:
#       session_id: UUID of the parent session
#
#       camera_filename: filename on the camera SD card (e.g. GX010001.MP4)
#
#       chapter_num: chapter index parsed from the filename (1, 2, 3…)
#
#       recording_num: recording number parsed from the filename (e.g. "0001")
#
#       db_path: Path to the SQLite database file
def create_clip(session_id: str, camera_filename: str,
                chapter_num: int, recording_num: str,
                db_path: Path = _DEFAULT_DB) -> dict:
    clip_id = _uuid()
    now = _now()
    with get_connection(db_path) as conn:
        conn.execute("""
            INSERT INTO clips
                (clip_id, session_id, camera_filename, chapter_num,
                 recording_num, state, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
        """, (clip_id, session_id, camera_filename, chapter_num,
              recording_num, now, now))
    return get_clip(clip_id, db_path)


# Behavior: Fetch a single clip row by ID.
#
# Exceptions: No exceptions
#
# Return: Dict of the clip row, or None if not found
#
# Parameters:
#       clip_id: UUID of the clip to fetch
#
#       db_path: Path to the SQLite database file
def get_clip(clip_id: str, db_path: Path = _DEFAULT_DB) -> Optional[dict]:
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM clips WHERE clip_id = ?", (clip_id,)
        ).fetchone()
    return dict(row) if row else None


# Behavior: Return all clip rows for a session ordered by chapter_num.
#
# Exceptions: No exceptions
#
# Return: List of clip row dicts
#
# Parameters:
#       session_id: UUID of the parent session
#
#       db_path: Path to the SQLite database file
def get_clips_for_session(session_id: str,
                          db_path: Path = _DEFAULT_DB) -> list[dict]:
    with get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM clips WHERE session_id = ? ORDER BY chapter_num",
            (session_id,),
        ).fetchall()
    return [dict(r) for r in rows]


# Behavior: Update arbitrary fields on a clip row and log a state_change event
#           if the state field changed. Returns the refreshed row.
#
# Exceptions: No exceptions
#
# Return: Updated clip row dict, or None if clip not found
#
# Parameters:
#       clip_id: UUID of the clip to update
#
#       db_path: Path to the SQLite database file
#
#       **fields: column=value pairs to apply
def update_clip(clip_id: str, db_path: Path = _DEFAULT_DB, **fields) -> Optional[dict]:
    if not fields:
        return get_clip(clip_id, db_path)
    fields["updated_at"] = _now()
    set_clause = ", ".join(f"{k} = :{k}" for k in fields)
    fields["clip_id"] = clip_id

    old = get_clip(clip_id, db_path)
    old_state = old["state"] if old else None

    with get_connection(db_path) as conn:
        conn.execute(
            f"UPDATE clips SET {set_clause} WHERE clip_id = :clip_id",
            fields,
        )
    new_state = fields.get("state")
    if new_state and new_state != old_state:
        _log_event("clip", clip_id, "state_change", old_state, new_state,
                   fields.get("error_message"), db_path)
    return get_clip(clip_id, db_path)


# ─── Upload Jobs ─────────────────────────────────────────────────────────────

# Behavior: Insert a new upload job or return the existing one if the idempotency_key
#           is already in the table (safe to call multiple times for the same clip).
#
# Exceptions: No exceptions
#
# Return: Dict of the upload job row (new or existing)
#
# Parameters:
#       clip_id: UUID of the clip to upload
#
#       idempotency_key: deterministic key that prevents duplicate job creation
#
#       storage_provider: label for the backend (e.g. "LocalStorageBackend")
#
#       file_sha256: hex SHA-256 of the local file (for verification)
#
#       byte_size: size of the file in bytes
#
#       db_path: Path to the SQLite database file
def create_upload_job(clip_id: str, idempotency_key: str,
                      storage_provider: str = "local",
                      file_sha256: str = None, byte_size: int = None,
                      db_path: Path = _DEFAULT_DB) -> dict:
    upload_job_id = _uuid()
    now = _now()
    with get_connection(db_path) as conn:
        try:
            conn.execute("""
                INSERT INTO upload_jobs
                    (upload_job_id, clip_id, idempotency_key, storage_provider,
                     state, file_sha256, byte_size, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?)
            """, (upload_job_id, clip_id, idempotency_key, storage_provider,
                  file_sha256, byte_size, now, now))
        except sqlite3.IntegrityError:
            # idempotency_key already exists — return existing row instead
            row = conn.execute(
                "SELECT * FROM upload_jobs WHERE idempotency_key = ?",
                (idempotency_key,)
            ).fetchone()
            return dict(row)
    return get_upload_job(upload_job_id, db_path)


# Behavior: Fetch a single upload job row by ID.
#
# Exceptions: No exceptions
#
# Return: Dict of the upload job row, or None if not found
#
# Parameters:
#       upload_job_id: UUID of the job to fetch
#
#       db_path: Path to the SQLite database file
def get_upload_job(upload_job_id: str, db_path: Path = _DEFAULT_DB) -> Optional[dict]:
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM upload_jobs WHERE upload_job_id = ?", (upload_job_id,)
        ).fetchone()
    return dict(row) if row else None


# Behavior: Return all upload jobs that are in 'pending' or 'retrying' state and
#           whose next_retry_at is in the past (i.e., due now).
#
# Exceptions: No exceptions
#
# Return: List of upload job row dicts ordered by creation time
#
# Parameters:
#       db_path: Path to the SQLite database file
def get_pending_upload_jobs(db_path: Path = _DEFAULT_DB) -> list[dict]:
    now = _now()
    with get_connection(db_path) as conn:
        rows = conn.execute("""
            SELECT * FROM upload_jobs
            WHERE state IN ('pending', 'retrying')
              AND (next_retry_at IS NULL OR next_retry_at <= ?)
            ORDER BY created_at
        """, (now,)).fetchall()
    return [dict(r) for r in rows]


# Behavior: Update arbitrary fields on an upload job and log a state_change event
#           if the state field changed.
#
# Exceptions: No exceptions
#
# Return: Updated upload job row dict, or None if not found
#
# Parameters:
#       upload_job_id: UUID of the job to update
#
#       db_path: Path to the SQLite database file
#
#       **fields: column=value pairs to apply
def update_upload_job(upload_job_id: str, db_path: Path = _DEFAULT_DB,
                      **fields) -> Optional[dict]:
    if not fields:
        return get_upload_job(upload_job_id, db_path)
    fields["updated_at"] = _now()
    set_clause = ", ".join(f"{k} = :{k}" for k in fields)
    fields["upload_job_id"] = upload_job_id

    old = get_upload_job(upload_job_id, db_path)
    old_state = old["state"] if old else None

    with get_connection(db_path) as conn:
        conn.execute(
            f"UPDATE upload_jobs SET {set_clause} WHERE upload_job_id = :upload_job_id",
            fields,
        )
    new_state = fields.get("state")
    if new_state and new_state != old_state:
        _log_event("upload_job", upload_job_id, "state_change", old_state,
                   new_state, fields.get("last_error"), db_path)
    return get_upload_job(upload_job_id, db_path)


# Behavior: Insert a row into upload_attempts recording the outcome of one upload attempt.
#
# Exceptions: No exceptions
#
# Return: Nothing
#
# Parameters:
#       upload_job_id: UUID of the parent upload job
#
#       success: True if the attempt succeeded
#
#       error_message: error string if the attempt failed (None on success)
#
#       bytes_uploaded: bytes transferred during this attempt
#
#       started_at: ISO-8601 timestamp of when the attempt started
#
#       db_path: Path to the SQLite database file
def record_upload_attempt(upload_job_id: str, success: bool,
                          error_message: str = None, bytes_uploaded: int = 0,
                          started_at: str = None,
                          db_path: Path = _DEFAULT_DB) -> None:
    now = _now()
    with get_connection(db_path) as conn:
        conn.execute("""
            INSERT INTO upload_attempts
                (attempt_id, upload_job_id, started_at, finished_at,
                 success, error_message, bytes_uploaded)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (_uuid(), upload_job_id, started_at or now, now,
              1 if success else 0, error_message, bytes_uploaded))


# ─── Events ──────────────────────────────────────────────────────────────────

# Behavior: Insert an audit event row for a state transition or error on any entity.
#           Called automatically by update_session, update_clip, and update_upload_job.
#
# Exceptions: No exceptions
#
# Return: Nothing
#
# Parameters:
#       entity_type: "session", "clip", or "upload_job"
#
#       entity_id: UUID of the entity that changed
#
#       event_type: "state_change", "error", or "info"
#
#       from_state: previous state string (may be None)
#
#       to_state: new state string (may be None)
#
#       message: optional human-readable message
#
#       db_path: Path to the SQLite database file
def _log_event(entity_type: str, entity_id: str, event_type: str,
               from_state: Optional[str], to_state: Optional[str],
               message: Optional[str], db_path: Path = _DEFAULT_DB) -> None:
    with get_connection(db_path) as conn:
        conn.execute("""
            INSERT INTO events
                (event_id, entity_type, entity_id, event_type,
                 from_state, to_state, message, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (_uuid(), entity_type, entity_id, event_type,
              from_state, to_state, message, _now()))


# Behavior: Return all event rows for a given entity ordered by creation time.
#
# Exceptions: No exceptions
#
# Return: List of event row dicts in chronological order
#
# Parameters:
#       entity_id: UUID of the entity whose events to retrieve
#
#       db_path: Path to the SQLite database file
def get_events(entity_id: str, db_path: Path = _DEFAULT_DB) -> list[dict]:
    with get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM events WHERE entity_id = ? ORDER BY created_at",
            (entity_id,),
        ).fetchall()
    return [dict(r) for r in rows]
