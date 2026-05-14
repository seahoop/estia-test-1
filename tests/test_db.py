# Eric Du
# 05/13/2026
# Estia GoPro Capture
# Database Store Tests

# This module tests all store.py operations against an in-memory SQLite database.
# Each test uses a fresh temp DB via the db fixture, so tests are fully isolated.

import tempfile
from pathlib import Path

import pytest

from capture.db import store


# Fixture: create a fresh temp SQLite DB for each test and clean up afterward
@pytest.fixture
def db():
    with tempfile.NamedTemporaryFile(suffix=".db") as f:
        db_path = Path(f.name)
    store.init_db(db_path)
    yield db_path
    if db_path.exists():
        db_path.unlink()


# ─── Sessions ─────────────────────────────────────────────────────────────────

# Tests for session CRUD and state-change event logging
class TestSessions:
    def test_create_and_get(self, db):
        s = store.create_session("JOB-001", db_path=db)
        assert s["job_id"] == "JOB-001"
        assert s["state"] == "created"
        assert s["adapter_type"] == "gopro"
        assert s["session_id"]

    def test_get_missing_returns_none(self, db):
        assert store.get_session("nonexistent", db) is None

    def test_update_state(self, db):
        s = store.create_session("JOB-002", db_path=db)
        updated = store.update_session(s["session_id"], db, state="connecting")
        assert updated["state"] == "connecting"

    def test_update_logs_state_change_event(self, db):
        s = store.create_session("JOB-003", db_path=db)
        store.update_session(s["session_id"], db, state="connecting")
        events = store.get_events(s["session_id"], db)
        states = [e["to_state"] for e in events]
        assert "connecting" in states

    def test_list_sessions(self, db):
        store.create_session("JOB-A", db_path=db)
        store.create_session("JOB-B", db_path=db)
        sessions = store.list_sessions(db)
        assert len(sessions) == 2

    def test_update_no_fields_returns_current(self, db):
        s = store.create_session("JOB-004", db_path=db)
        result = store.update_session(s["session_id"], db)
        assert result["state"] == "created"


# ─── Clips ────────────────────────────────────────────────────────────────────

# Tests for clip creation, state updates, and session-scoped retrieval
class TestClips:
    def test_create_clip(self, db):
        s = store.create_session("JOB-C", db_path=db)
        c = store.create_clip(s["session_id"], "GX010001.MP4", 1, "0001", db)
        assert c["camera_filename"] == "GX010001.MP4"
        assert c["chapter_num"] == 1
        assert c["state"] == "pending"

    def test_update_clip(self, db):
        s = store.create_session("JOB-D", db_path=db)
        c = store.create_clip(s["session_id"], "GX010001.MP4", 1, "0001", db)
        updated = store.update_clip(c["clip_id"], db, state="downloading")
        assert updated["state"] == "downloading"

    def test_get_clips_for_session(self, db):
        s = store.create_session("JOB-E", db_path=db)
        store.create_clip(s["session_id"], "GX010001.MP4", 1, "0001", db)
        store.create_clip(s["session_id"], "GX020001.MP4", 2, "0001", db)
        clips = store.get_clips_for_session(s["session_id"], db)
        assert len(clips) == 2
        assert clips[0]["chapter_num"] == 1
        assert clips[1]["chapter_num"] == 2


# ─── Upload Jobs ──────────────────────────────────────────────────────────────

# Tests for upload job creation, idempotency, pending filtering, and attempt recording
class TestUploadJobs:
    def test_create_upload_job(self, db):
        s = store.create_session("JOB-F", db_path=db)
        c = store.create_clip(s["session_id"], "GX010001.MP4", 1, "0001", db)
        j = store.create_upload_job(c["clip_id"], "idem-key-1", db_path=db)
        assert j["state"] == "pending"
        assert j["idempotency_key"] == "idem-key-1"

    def test_idempotency_returns_existing(self, db):
        s = store.create_session("JOB-G", db_path=db)
        c = store.create_clip(s["session_id"], "GX010001.MP4", 1, "0001", db)
        j1 = store.create_upload_job(c["clip_id"], "idem-key-2", db_path=db)
        j2 = store.create_upload_job(c["clip_id"], "idem-key-2", db_path=db)
        assert j1["upload_job_id"] == j2["upload_job_id"]

    def test_get_pending_jobs(self, db):
        s = store.create_session("JOB-H", db_path=db)
        c = store.create_clip(s["session_id"], "GX010001.MP4", 1, "0001", db)
        store.create_upload_job(c["clip_id"], "idem-key-3", db_path=db)
        pending = store.get_pending_upload_jobs(db)
        assert len(pending) == 1

    def test_pending_excludes_complete(self, db):
        s = store.create_session("JOB-I", db_path=db)
        c = store.create_clip(s["session_id"], "GX010001.MP4", 1, "0001", db)
        j = store.create_upload_job(c["clip_id"], "idem-key-4", db_path=db)
        store.update_upload_job(j["upload_job_id"], db, state="complete")
        pending = store.get_pending_upload_jobs(db)
        assert len(pending) == 0

    def test_record_upload_attempt(self, db):
        s = store.create_session("JOB-J", db_path=db)
        c = store.create_clip(s["session_id"], "GX010001.MP4", 1, "0001", db)
        j = store.create_upload_job(c["clip_id"], "idem-key-5", db_path=db)
        store.record_upload_attempt(j["upload_job_id"], success=True,
                                    bytes_uploaded=1024, db_path=db)
        # no exception = pass


# ─── Events ───────────────────────────────────────────────────────────────────

# Tests for audit event logging on state transitions
class TestEvents:
    def test_events_logged_on_session_state_change(self, db):
        s = store.create_session("JOB-K", db_path=db)
        store.update_session(s["session_id"], db, state="connecting")
        store.update_session(s["session_id"], db, state="connected")
        events = store.get_events(s["session_id"], db)
        to_states = [e["to_state"] for e in events]
        assert "connecting" in to_states
        assert "connected" in to_states

    def test_no_event_when_state_unchanged(self, db):
        s = store.create_session("JOB-L", db_path=db)
        initial_events = len(store.get_events(s["session_id"], db))
        # Update a non-state field — no new state_change event should be logged
        store.update_session(s["session_id"], db, error_message="test")
        events = store.get_events(s["session_id"], db)
        assert len(events) == initial_events
