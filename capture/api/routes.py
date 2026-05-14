# Eric Du
# 05/13/2026
# Estia GoPro Capture
# API Route Handlers

# This module defines all HTTP route handlers for the Estia capture service.
# Routes cover session CRUD, camera control (connect/start/stop), status polling,
# clip listing, and a proof endpoint that summarises a job's sessions and clips.

import asyncio
import logging
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import BaseModel

from ..db import store
from ..session import (
    Session,
    create_session,
    get_or_resume_active_session,
    list_sessions,
    load_session,
)
from ..clip import create_clip_record, get_clips_for_session

logger = logging.getLogger(__name__)

router = APIRouter()

# In-memory registry of active adapter instances (session_id → adapter)
# These don't survive restarts; the session DB state does.
_active_adapters: dict[str, object] = {}


# Behavior: Extract the configured DB path from the FastAPI app state.
#
# Exceptions: No exceptions
#
# Return: Path to the SQLite database file
#
# Parameters:
#       request: the current FastAPI request carrying app.state
def _db(request: Request) -> Path:
    return getattr(request.app.state, "db_path", store._DEFAULT_DB)


# ─── Request / Response models ────────────────────────────────────────────────

# Body for POST /sessions
class CreateSessionRequest(BaseModel):
    job_id: str


# Full session row returned by all session endpoints
class SessionResponse(BaseModel):
    session_id: str
    job_id: str
    state: str
    adapter_type: str
    camera_serial: Optional[str] = None
    camera_model: Optional[str] = None
    battery_pct_start: Optional[int] = None
    sd_free_mb_start: Optional[int] = None
    started_at: Optional[str] = None
    stopped_at: Optional[str] = None
    error_message: Optional[str] = None
    created_at: str
    updated_at: str


# Clip row returned by clip endpoints
class ClipResponse(BaseModel):
    clip_id: str
    session_id: str
    camera_filename: str
    chapter_num: Optional[int] = None
    recording_num: Optional[str] = None
    state: str
    local_path: Optional[str] = None
    byte_size: Optional[int] = None
    sha256: Optional[str] = None


# Behavior: Convert a session DB row dict to a SessionResponse Pydantic model.
#
# Exceptions: No exceptions
#
# Return: SessionResponse populated from row fields
#
# Parameters:
#       row: dict returned from store.get_session / session.to_dict()
def _session_to_resp(row: dict) -> SessionResponse:
    return SessionResponse(**{
        k: row.get(k)
        for k in SessionResponse.model_fields
        if k in row
    })


# Behavior: Convert a clip DB row dict to a ClipResponse Pydantic model.
#
# Exceptions: No exceptions
#
# Return: ClipResponse populated from row fields
#
# Parameters:
#       row: dict returned from store.get_clip / clip.to_dict()
def _clip_to_resp(row: dict) -> ClipResponse:
    return ClipResponse(**{
        k: row.get(k)
        for k in ClipResponse.model_fields
        if k in row
    })


# ─── Health ───────────────────────────────────────────────────────────────────

@router.get("/health")
async def health():
    return {"status": "ok", "service": "estia-capture"}


# ─── Session CRUD ─────────────────────────────────────────────────────────────

@router.post("/sessions", response_model=SessionResponse, status_code=201)
async def create_new_session(body: CreateSessionRequest, request: Request):
    session = create_session(body.job_id, "gopro", _db(request))
    return _session_to_resp(session.to_dict())


@router.get("/sessions", response_model=list[SessionResponse])
async def get_sessions(request: Request):
    sessions = list_sessions(_db(request))
    return [_session_to_resp(s.to_dict()) for s in sessions]


@router.get("/sessions/{session_id}", response_model=SessionResponse)
async def get_session_endpoint(session_id: str, request: Request):
    session = load_session(session_id, _db(request))
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return _session_to_resp(session.to_dict())


# ─── Session control ──────────────────────────────────────────────────────────

@router.post("/sessions/{session_id}/connect", response_model=SessionResponse)
async def connect_camera(session_id: str, request: Request):
    session = _require_session(session_id, request)
    db = _db(request)

    logger.info("══ CONNECT  session=%s job=%s ══", session_id[:8], session.job_id)
    adapter = _build_adapter(session)
    session.transition("connecting")

    try:
        preflight = await adapter.connect()
    except Exception as exc:
        logger.error("✗ CONNECT FAILED  session=%s  error=%s", session_id[:8], exc)
        session.fail(str(exc))
        raise HTTPException(
            status_code=503,
            detail={
                "error": "BLE_CONNECT_FAILED",
                "message": str(exc),
                "instructions": [
                    "Run scripts/gopro_ble_diagnostic.py to verify the camera connects outside Estia.",
                    "Power-cycle the GoPro: hold Mode until the screen turns off, then power on.",
                    "Forget 'GoPro 3073' in macOS System Settings → Bluetooth.",
                    "Close GoPro Quik — it holds the BLE connection slot.",
                    "Retry once the diagnostic confirms a clean connection.",
                ],
            },
        )

    logger.info("▶ Loading video preset…")
    await adapter.load_video_preset()

    session.set_camera_info(
        serial=preflight.camera_serial,
        model=preflight.camera_model,
        battery_pct=preflight.battery_pct,
        sd_free_mb=preflight.sd_free_mb,
        sd_total_mb=preflight.sd_total_mb,
        overheating=preflight.overheating,
    )
    session.transition("connected")
    _active_adapters[session_id] = adapter
    logger.info("══ CONNECTED  session=%s  model=%s  battery=%d%%  SD=%dMB ══",
                session_id[:8], preflight.camera_model, preflight.battery_pct, preflight.sd_free_mb)

    return _session_to_resp(session.to_dict())


@router.post("/sessions/{session_id}/start", response_model=SessionResponse)
async def start_recording(session_id: str, request: Request,
                          background_tasks: BackgroundTasks):
    session = _require_session(session_id, request)
    adapter = _require_adapter(session_id)
    db = _db(request)

    logger.info("══ START  session=%s ══", session_id[:8])
    pre_files = await adapter.list_camera_files()
    session.set_pre_recording_files(pre_files)

    started_at = await adapter.start_recording()
    session.set_started_at(started_at)
    session.transition("recording")
    logger.info("══ RECORDING  session=%s  started=%s ══", session_id[:8], started_at.isoformat())

    return _session_to_resp(session.to_dict())


@router.post("/sessions/{session_id}/stop", response_model=SessionResponse)
async def stop_recording(session_id: str, request: Request,
                         background_tasks: BackgroundTasks):
    session = _require_session(session_id, request)
    adapter = _require_adapter(session_id)
    db = _db(request)

    logger.info("══ STOP  session=%s ══", session_id[:8])
    session.transition("stopping")

    ok = await adapter.stop_recording()
    if not ok:
        logger.error("✗ STOP FAILED  session=%s", session_id[:8])
        session.fail("stop_recording returned False")
        raise HTTPException(status_code=500, detail="stop_recording failed")

    from datetime import datetime, timezone
    session.set_stopped_at(datetime.now(timezone.utc))

    # Run post-stop pipeline in background so /stop returns immediately
    background_tasks.add_task(
        _run_post_stop_pipeline, session_id, adapter, db
    )

    return _session_to_resp(session.to_dict())


@router.get("/sessions/{session_id}/status", response_model=SessionResponse)
async def get_status(session_id: str, request: Request):
    session = _require_session(session_id, request)
    # Reload from DB to pick up background-task state updates
    session.refresh()
    return _session_to_resp(session.to_dict())


@router.get("/sessions/{session_id}/telemetry")
async def get_telemetry(session_id: str, request: Request):
    # Behavior: Poll the live adapter (BLE) for rich camera telemetry.
    #           Returns immediately with connected=False if no adapter is registered.
    #
    # Exceptions: No exceptions (returns sentinel values on adapter error)
    #
    # Return: JSON dict with battery_pct, encoding, busy, overheating,
    #         recording_duration_s, sd_free_mb, remaining_video_s, connected
    _require_session(session_id, request)
    adapter = _active_adapters.get(session_id)
    if adapter is None or not hasattr(adapter, "get_telemetry"):
        return {
            "battery_pct": -1, "encoding": False, "busy": False,
            "overheating": False, "recording_duration_s": 0,
            "sd_free_mb": -1, "remaining_video_s": -1, "connected": False,
        }
    try:
        t = await adapter.get_telemetry()
        return {
            "battery_pct": t.battery_pct,
            "encoding": t.encoding,
            "busy": t.busy,
            "overheating": t.overheating,
            "recording_duration_s": t.recording_duration_s,
            "sd_free_mb": t.sd_free_mb,
            "remaining_video_s": t.remaining_video_s,
            "connected": t.connected,
        }
    except Exception as exc:
        logger.warning("get_telemetry error for %s: %s", session_id, exc)
        return {
            "battery_pct": -1, "encoding": False, "busy": False,
            "overheating": False, "recording_duration_s": 0,
            "sd_free_mb": -1, "remaining_video_s": -1, "connected": False,
        }


@router.get("/sessions/{session_id}/clips", response_model=list[ClipResponse])
async def get_clips(session_id: str, request: Request):
    _require_session(session_id, request)
    clips = get_clips_for_session(session_id, _db(request))
    return [_clip_to_resp(c.to_dict()) for c in clips]


@router.get("/jobs/{job_id}/proof")
async def get_proof(job_id: str, request: Request):
    db = _db(request)
    sessions = store.list_sessions(db)
    # Filter to sessions belonging to this job
    job_sessions = [s for s in sessions if s["job_id"] == job_id]
    if not job_sessions:
        raise HTTPException(status_code=404, detail=f"No sessions for job {job_id}")

    proof = {"job_id": job_id, "sessions": []}
    for s in job_sessions:
        clips = store.get_clips_for_session(s["session_id"], db)
        proof["sessions"].append({
            "session": s,
            "clips": clips,
        })
    return proof


# ─── Background pipeline ──────────────────────────────────────────────────────

# Behavior: Execute the full post-stop workflow after /stop returns:
#           wait for encoding → discover clips → download → enqueue upload → upload → complete.
#           Runs as a FastAPI BackgroundTask so the HTTP response is not blocked.
#
# Exceptions: Catches all exceptions; calls session.fail() on error
#
# Return: Nothing
#
# Parameters:
#       session_id: ID of the session being processed
#
#       adapter: the connected adapter instance to use for clip discovery and download
#
#       db: Path to the SQLite database file
async def _run_post_stop_pipeline(
    session_id: str,
    adapter,
    db: Path,
) -> None:
    from .routes import _active_adapters
    from ..clip import create_clip_record, get_clips_for_session
    from ..download import DownloadManager
    from ..upload_queue import UploadQueue
    from ..storage.local import LocalStorageBackend
    from pathlib import Path as P

    session = load_session(session_id, db)
    if not session:
        return

    try:
        # 1. Wait for encoding
        logger.info("── PIPELINE [1/5] waiting for encoding  session=%s ──", session_id[:8])
        session.transition("discovering_clips")
        encoding_ok = await adapter.wait_for_encoding_complete(timeout_s=60)
        if not encoding_ok:
            logger.warning("⚠ Encoding wait timed out — continuing anyway  session=%s", session_id[:8])
        else:
            logger.info("✓ Encoding complete")

        # 2. Discover new clips
        logger.info("── PIPELINE [2/5] discovering new clips  session=%s ──", session_id[:8])
        import json
        pre = set(json.loads(session.to_dict().get("pre_recording_files") or "[]"))
        clip_infos = await adapter.get_new_clips(before=pre)
        if not clip_infos:
            logger.error("✗ No new clips found after recording  session=%s", session_id[:8])
            session.fail("No new clips found after recording")
            return
        logger.info("✓ Found %d new clip(s): %s", len(clip_infos),
                    [c.camera_filename for c in clip_infos])

        clip_records = []
        for ci in clip_infos:
            clip_records.append(create_clip_record(session_id, ci, db))

        # 3. Download
        logger.info("── PIPELINE [3/5] downloading %d clip(s)  session=%s ──",
                    len(clip_records), session_id[:8])
        session.transition("downloading")
        dest_dir = P.home() / "estia_downloads" / session_id
        mgr = DownloadManager(adapter, dest_dir, db)
        results = await mgr.download_all(session_id, clip_records)

        failed = [r for r in results if not r.success]
        if failed:
            logger.error("✗ %d clip(s) failed to download  session=%s", len(failed), session_id[:8])
            session.fail(f"{len(failed)} clip(s) failed to download")
            return
        logger.info("✓ All clips downloaded  total=%d", len(results))

        # 4. Queue for upload
        logger.info("── PIPELINE [4/5] queuing for upload  session=%s ──", session_id[:8])
        session.transition("queued_for_upload")
        storage = LocalStorageBackend(P.home() / "estia_uploads_mock")
        queue = UploadQueue(storage, db)

        fresh_clips = get_clips_for_session(session_id, db)
        for clip in fresh_clips:
            queue.enqueue(clip, storage_key_prefix=f"jobs/{session.job_id}")

        # 5. Upload
        logger.info("── PIPELINE [5/5] uploading  session=%s ──", session_id[:8])
        session.transition("uploading")
        queue.process_pending()

        # 6. Complete
        session.transition("complete")
        logger.info("══ PIPELINE COMPLETE  session=%s ══", session_id[:8])

    except Exception as exc:
        logger.exception("Post-stop pipeline error for session %s", session_id[:8])
        session = load_session(session_id, db)
        if session:
            session.fail(str(exc))
    finally:
        # Always clean up the adapter entry regardless of success or failure
        _active_adapters.pop(session_id, None)
        try:
            await adapter.disconnect()
        except Exception:
            pass


# ─── Helpers ─────────────────────────────────────────────────────────────────

# Behavior: Load a session by ID and raise 404 if not found.
#
# Exceptions: HTTPException(404) if session does not exist
#
# Return: Session object
#
# Parameters:
#       session_id: UUID string of the session to load
#
#       request: current FastAPI request (used to resolve DB path)
def _require_session(session_id: str, request: Request) -> Session:
    session = load_session(session_id, _db(request))
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


# Behavior: Look up an active adapter for a session and raise 409 if missing.
#           An adapter is absent when /connect has not been called yet.
#
# Exceptions: HTTPException(409) if no adapter is registered for this session
#
# Return: The adapter instance
#
# Parameters:
#       session_id: UUID string of the session whose adapter to retrieve
def _require_adapter(session_id: str):
    adapter = _active_adapters.get(session_id)
    if not adapter:
        raise HTTPException(
            status_code=409,
            detail="No active adapter for this session — call /connect first"
        )
    return adapter


# Behavior: Instantiate the correct adapter based on the session's adapter_type field.
#           "gopro" creates a real GoProAdapter; anything else creates a MockGoProAdapter.
#
# Exceptions: No exceptions
#
# Return: An adapter instance (MockGoProAdapter or GoProAdapter)
#
# Parameters:
#       session: Session object whose adapter_type determines which class to build
def _build_adapter(session: Session):
    from ..adapters.gopro import GoProAdapter
    return GoProAdapter()
