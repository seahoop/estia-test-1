# Eric Du
# 05/13/2026
# Estia GoPro Capture
# Session Model Tests

# This module tests the session state machine and all session convenience updaters.
# Each test uses a fresh temp DB so tests are fully isolated from each other.

import tempfile
from pathlib import Path

import pytest

from capture.db import store
from capture.session import (
    InvalidTransitionError,
    Session,
    create_session,
    get_or_resume_active_session,
    list_sessions,
    load_session,
)


# Fixture: fresh temp SQLite DB per test
@pytest.fixture
def db():
    with tempfile.NamedTemporaryFile(suffix=".db") as f:
        db_path = Path(f.name)
    store.init_db(db_path)
    yield db_path
    if db_path.exists():
        db_path.unlink()


# Tests for create_session() and load_session()
class TestSessionCreation:
    def test_create_session(self, db):
        s = create_session("JOB-001", "gopro", db)
        assert s.session_id
        assert s.job_id == "JOB-001"
        assert s.state == "created"
        assert s.adapter_type == "gopro"

    def test_load_session(self, db):
        s = create_session("JOB-002", "gopro", db)
        loaded = load_session(s.session_id, db)
        assert loaded.session_id == s.session_id
        assert loaded.job_id == "JOB-002"

    def test_load_missing_returns_none(self, db):
        assert load_session("nonexistent", db) is None

    def test_list_sessions(self, db):
        create_session("JOB-A", "gopro", db)
        create_session("JOB-B", "gopro", db)
        sessions = list_sessions(db)
        assert len(sessions) == 2


# Tests for the state machine: valid transitions, invalid transitions, and persistence
class TestStateMachine:
    def test_valid_transition(self, db):
        s = create_session("JOB-003", "gopro", db)
        s.transition("connecting")
        assert s.state == "connecting"

    def test_invalid_transition_raises(self, db):
        s = create_session("JOB-004", "gopro", db)
        with pytest.raises(InvalidTransitionError):
            s.transition("recording")  # can't skip connecting/connected

    def test_full_happy_path(self, db):
        s = create_session("JOB-005", "gopro", db)
        states = [
            "connecting", "connected", "recording", "stopping",
            "discovering_clips", "downloading", "queued_for_upload",
            "uploading", "complete",
        ]
        for state in states:
            s.transition(state)
        assert s.state == "complete"

    def test_fail_from_any_state(self, db):
        s = create_session("JOB-006", "gopro", db)
        s.transition("connecting")
        s.transition("connected")
        s.transition("recording")
        s.fail("camera dropped connection")
        assert s.state == "failed"
        assert s.error_message == "camera dropped connection"

    def test_no_transition_from_complete(self, db):
        s = create_session("JOB-007", "gopro", db)
        for state in ["connecting", "connected", "recording", "stopping",
                      "discovering_clips", "downloading", "queued_for_upload",
                      "uploading", "complete"]:
            s.transition(state)
        with pytest.raises(InvalidTransitionError):
            s.transition("recording")  # terminal state

    def test_transition_persisted_to_db(self, db):
        s = create_session("JOB-008", "gopro", db)
        s.transition("connecting")
        # Load fresh from DB to confirm the write went through
        s2 = load_session(s.session_id, db)
        assert s2.state == "connecting"


# Tests for the convenience updaters (camera info, timestamps, pre-recording files)
class TestSessionUpdates:
    def test_set_camera_info(self, db):
        s = create_session("JOB-009", "gopro", db)
        s.set_camera_info("SN123", "HERO12 Black", 85, 58000, 64000, False)
        s2 = load_session(s.session_id, db)
        assert s2.camera_serial == "SN123"
        assert s2.camera_model == "HERO12 Black"

    def test_set_started_at(self, db):
        from datetime import datetime, timezone
        s = create_session("JOB-010", "gopro", db)
        ts = datetime.now(timezone.utc)
        s.set_started_at(ts)
        s2 = load_session(s.session_id, db)
        assert ts.isoformat() in s2.started_at

    def test_set_stopped_after_started(self, db):
        from datetime import datetime, timezone
        s = create_session("JOB-011", "gopro", db)
        started = datetime(2026, 5, 13, 10, 0, 0, tzinfo=timezone.utc)
        stopped = datetime(2026, 5, 13, 14, 0, 0, tzinfo=timezone.utc)
        s.set_started_at(started)
        s.set_stopped_at(stopped)
        s2 = load_session(s.session_id, db)
        assert s2.started_at < s2.stopped_at  # started before stopped


# Tests for crash-recovery: get_or_resume_active_session() logic
class TestCrashRecovery:
    def test_resume_finds_non_terminal_session(self, db):
        s = create_session("JOB-012", "gopro", db)
        s.transition("connecting")
        s.transition("connected")
        s.transition("recording")

        resumable = get_or_resume_active_session(db)
        assert resumable is not None
        assert resumable.session_id == s.session_id

    def test_resume_ignores_complete_sessions(self, db):
        s = create_session("JOB-013", "gopro", db)
        for state in ["connecting", "connected", "recording", "stopping",
                      "discovering_clips", "downloading", "queued_for_upload",
                      "uploading", "complete"]:
            s.transition(state)

        resumable = get_or_resume_active_session(db)
        assert resumable is None

    def test_resume_ignores_failed_sessions(self, db):
        s = create_session("JOB-014", "gopro", db)
        s.fail("test error")

        resumable = get_or_resume_active_session(db)
        assert resumable is None
