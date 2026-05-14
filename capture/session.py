# Eric Du
# 05/13/2026
# Estia GoPro Capture
# Session Model and State Machine

# This module provides the durable session model with a 10-state machine.
# All state transitions are written through to SQLite immediately, so process
# restarts can resume any in-flight session by loading it from the DB.
# The 'failed' state is reachable from any other state via session.fail().

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .db import store

logger = logging.getLogger(__name__)

VALID_STATES = {
    "created",
    "connecting",
    "connected",
    "recording",
    "stopping",
    "discovering_clips",
    "downloading",
    "queued_for_upload",
    "uploading",
    "complete",
    "failed",
}

# Legal transitions: each state maps to the set of states it may move to
_TRANSITIONS: dict[str, set[str]] = {
    "created":           {"connecting", "failed"},
    "connecting":        {"connected", "failed"},
    "connected":         {"recording", "failed"},
    "recording":         {"stopping", "failed"},
    "stopping":          {"discovering_clips", "failed"},
    "discovering_clips": {"downloading", "failed"},
    "downloading":       {"queued_for_upload", "failed"},
    "queued_for_upload": {"uploading", "failed"},
    "uploading":         {"complete", "failed"},
    "complete":          set(),
    "failed":            set(),
}


# Raised when a caller attempts a transition not listed in _TRANSITIONS
class InvalidTransitionError(Exception):
    pass


# In-process handle for a single recording session; all mutations write through to SQLite
class Session:

    # Behavior: Wrap a raw DB row dict and associate it with a database file.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       row: dict from store.get_session containing all session columns
    #
    #       db_path: Path to the SQLite file used for write-through updates
    def __init__(self, row: dict, db_path: Path):
        self._row = row
        self._db_path = db_path

    # ─── Properties ───────────────────────────────────────────────────────────

    @property
    def session_id(self) -> str:
        return self._row["session_id"]

    @property
    def job_id(self) -> str:
        return self._row["job_id"]

    @property
    def state(self) -> str:
        return self._row["state"]

    @property
    def adapter_type(self) -> str:
        return self._row["adapter_type"]

    @property
    def camera_serial(self) -> Optional[str]:
        return self._row.get("camera_serial")

    @property
    def camera_model(self) -> Optional[str]:
        return self._row.get("camera_model")

    @property
    def started_at(self) -> Optional[str]:
        return self._row.get("started_at")

    @property
    def stopped_at(self) -> Optional[str]:
        return self._row.get("stopped_at")

    @property
    def error_message(self) -> Optional[str]:
        return self._row.get("error_message")

    # Behavior: Return a shallow copy of the session DB row as a plain dict.
    #
    # Exceptions: No exceptions
    #
    # Return: dict of all session columns
    def to_dict(self) -> dict:
        return dict(self._row)

    # ─── State machine ────────────────────────────────────────────────────────

    # Behavior: Move the session to new_state, persisting the change immediately.
    #           Validates the transition against _TRANSITIONS before writing.
    #
    # Exceptions: InvalidTransitionError if the transition is not allowed
    #
    # Return: Nothing
    #
    # Parameters:
    #       new_state: the state to transition to
    #
    #       **extra_fields: additional columns to update alongside the state
    def transition(self, new_state: str, **extra_fields) -> None:
        current = self.state
        if new_state not in _TRANSITIONS.get(current, set()):
            raise InvalidTransitionError(
                f"Cannot transition session {self.session_id} "
                f"from '{current}' to '{new_state}'"
            )
        logger.info("Session %s: %s → %s", self.session_id[:8], current, new_state)
        updated = store.update_session(
            self.session_id, self._db_path, state=new_state, **extra_fields
        )
        if updated:
            self._row = updated

    # Behavior: Force the session into 'failed' state from any current state,
    #           bypassing the normal transition table, and record the error message.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       error_message: description of what caused the failure
    def fail(self, error_message: str) -> None:
        logger.error("Session %s failed: %s", self.session_id[:8], error_message)
        # Bypass _TRANSITIONS — failed is reachable from any state
        updated = store.update_session(
            self.session_id, self._db_path,
            state="failed",
            error_message=error_message,
        )
        if updated:
            self._row = updated

    # ─── Convenience updaters ─────────────────────────────────────────────────

    # Behavior: Persist all camera health fields returned by connect() to the DB.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       serial: camera serial number
    #
    #       model: camera model string
    #
    #       battery_pct: battery percentage at time of connect
    #
    #       sd_free_mb: free SD space in MB at time of connect
    #
    #       sd_total_mb: total SD capacity in MB
    #
    #       overheating: True if camera reported overheating at connect
    def set_camera_info(self, serial: str, model: str,
                        battery_pct: int, sd_free_mb: int,
                        sd_total_mb: int, overheating: bool) -> None:
        updated = store.update_session(
            self.session_id, self._db_path,
            camera_serial=serial,
            camera_model=model,
            battery_pct_start=battery_pct,
            sd_free_mb_start=sd_free_mb,
            sd_total_mb_start=sd_total_mb,
            overheating_at_start=1 if overheating else 0,
        )
        if updated:
            self._row = updated

    # Behavior: Persist the recording start timestamp to the DB.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       ts: datetime when recording started (should be UTC)
    def set_started_at(self, ts: datetime) -> None:
        updated = store.update_session(
            self.session_id, self._db_path,
            started_at=ts.isoformat(),
        )
        if updated:
            self._row = updated

    # Behavior: Persist the recording stop timestamp to the DB.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       ts: datetime when recording stopped (should be UTC)
    def set_stopped_at(self, ts: datetime) -> None:
        updated = store.update_session(
            self.session_id, self._db_path,
            stopped_at=ts.isoformat(),
        )
        if updated:
            self._row = updated

    # Behavior: Persist a JSON-serialised list of pre-recording filenames to the DB
    #           so that post-stop clip discovery can diff against them.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       filenames: set of camera filenames present before recording started
    def set_pre_recording_files(self, filenames: set[str]) -> None:
        import json
        updated = store.update_session(
            self.session_id, self._db_path,
            pre_recording_files=json.dumps(sorted(filenames)),
        )
        if updated:
            self._row = updated

    # Behavior: Reload the session row from the DB to pick up changes made by
    #           background tasks or other processes since the last update.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    def refresh(self) -> None:
        fresh = store.get_session(self.session_id, self._db_path)
        if fresh:
            self._row = fresh


# ─── Factory functions ────────────────────────────────────────────────────────

# Behavior: Insert a new session row in the DB and return a Session handle.
#
# Exceptions: No exceptions
#
# Return: Session handle wrapping the newly created row
#
# Parameters:
#       job_id: external job identifier
#
#       adapter_type: "mock" or "gopro"
#
#       db_path: Path to the SQLite database file
def create_session(job_id: str, adapter_type: str = "gopro",
                   db_path: Path = store._DEFAULT_DB) -> Session:
    row = store.create_session(job_id, adapter_type, db_path)
    return Session(row, db_path)


# Behavior: Load an existing session from the DB by its ID.
#
# Exceptions: No exceptions
#
# Return: Session handle, or None if no session with that ID exists
#
# Parameters:
#       session_id: UUID of the session to load
#
#       db_path: Path to the SQLite database file
def load_session(session_id: str,
                 db_path: Path = store._DEFAULT_DB) -> Optional[Session]:
    row = store.get_session(session_id, db_path)
    return Session(row, db_path) if row else None


# Behavior: Return Session handles for all sessions in the DB, newest first.
#
# Exceptions: No exceptions
#
# Return: List of Session handles
#
# Parameters:
#       db_path: Path to the SQLite database file
def list_sessions(db_path: Path = store._DEFAULT_DB) -> list[Session]:
    rows = store.list_sessions(db_path)
    return [Session(r, db_path) for r in rows]


# Behavior: Find and return the most recent session that is not in a terminal state
#           (not 'complete' or 'failed'). Used at startup to resume after a crash.
#
# Exceptions: No exceptions
#
# Return: Session handle for the resumable session, or None if all sessions are terminal
#
# Parameters:
#       db_path: Path to the SQLite database file
def get_or_resume_active_session(
    db_path: Path = store._DEFAULT_DB,
) -> Optional[Session]:
    rows = store.list_sessions(db_path)
    for row in rows:
        if row["state"] not in ("complete", "failed"):
            logger.info(
                "Found resumable session %s in state '%s'",
                row["session_id"][:8], row["state"]
            )
            return Session(row, db_path)
    return None
