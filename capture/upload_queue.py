# Eric Du
# 05/13/2026
# Estia GoPro Capture
# Durable Upload Queue with Retry

# This module manages the lifecycle of upload jobs: creation, execution, and
# exponential-backoff retry scheduling. The queue is backed by SQLite so jobs
# survive process restarts. Multiple callers can safely call process_pending()
# concurrently because each call opens its own connection and commits atomically.

import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Callable

from .checksum import make_idempotency_key
from .db import store
from .clip import Clip

logger = logging.getLogger(__name__)

# Delay in seconds for each retry attempt (indexed by retry_count)
_RETRY_DELAYS_S = [0, 30, 120, 300, 900, 3600]


# Behavior: Compute the ISO-8601 timestamp at which the next retry is due.
#
# Exceptions: No exceptions
#
# Return: ISO-8601 UTC string for the next retry time
#
# Parameters:
#       retry_count: number of attempts already made
def _next_retry_at(retry_count: int) -> str:
    delay = _retry_delay(retry_count)
    return (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()


# Behavior: Return the backoff delay in seconds for the given retry attempt count.
#           Caps at the last entry in _RETRY_DELAYS_S for attempts beyond the table.
#
# Exceptions: No exceptions
#
# Return: Delay in seconds
#
# Parameters:
#       retry_count: number of attempts already made
def _retry_delay(retry_count: int) -> int:
    if retry_count < len(_RETRY_DELAYS_S):
        return _RETRY_DELAYS_S[retry_count]
    return _RETRY_DELAYS_S[-1]


# Manages upload job lifecycle: creation, idempotent enqueue, and retry scheduling
class UploadQueue:

    # Behavior: Initialise the queue with a storage backend and DB path.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       storage_backend: LocalStorageBackend or R2StorageBackend instance
    #
    #       db_path: Path to the SQLite database file
    def __init__(self, storage_backend, db_path: Path = store._DEFAULT_DB):
        self._storage = storage_backend
        self._db_path = db_path

    # Behavior: Create an upload job for the given clip (idempotent — safe to call
    #           multiple times for the same clip; returns the existing job on repeat calls).
    #           The clip must already have a sha256 and local_path (i.e. be downloaded).
    #
    # Exceptions: ValueError if clip has no sha256 or local_path
    #
    # Return: Upload job dict for the newly created or existing job
    #
    # Parameters:
    #       clip: Clip handle with sha256 and local_path populated
    #
    #       storage_key_prefix: optional prefix prepended to the storage key (e.g. "jobs/JOB-001")
    def enqueue(self, clip: Clip, storage_key_prefix: str = "") -> dict:
        if not clip.sha256:
            raise ValueError(f"Clip {clip.clip_id} has no sha256 — download it first")
        if not clip.local_path:
            raise ValueError(f"Clip {clip.clip_id} has no local_path — download it first")

        # Deterministic key prevents duplicate jobs on retry
        idem_key = make_idempotency_key(
            clip.session_id, clip.camera_filename, clip.sha256
        )
        storage_key = (
            f"{storage_key_prefix}/{clip.camera_filename}"
            if storage_key_prefix else clip.camera_filename
        )

        job = store.create_upload_job(
            clip_id=clip.clip_id,
            idempotency_key=idem_key,
            storage_provider=type(self._storage).__name__,
            file_sha256=clip.sha256,
            byte_size=clip.byte_size,
            db_path=self._db_path,
        )
        # Store storage_key in the job
        store.update_upload_job(
            job["upload_job_id"],
            self._db_path,
            storage_key=storage_key,
        )
        clip.mark_queued()
        logger.info("Enqueued upload job %s for clip %s",
                    job["upload_job_id"][:8], clip.camera_filename)
        return job

    # Behavior: Process all pending and retrying upload jobs that are due now.
    #           Runs synchronously; storage backends are blocking operations.
    #
    # Exceptions: No exceptions (individual job failures are caught and retried)
    #
    # Return: List of updated upload job dicts (one per processed job)
    #
    # Parameters:
    #       progress_cb: optional callback(storage_key, bytes_done, total_bytes)
    def process_pending(
        self,
        progress_cb: Optional[Callable[[str, int, int], None]] = None,
    ) -> list[dict]:
        jobs = store.get_pending_upload_jobs(self._db_path)
        results = []

        for job in jobs:
            result = self._process_one(job, progress_cb)
            results.append(result)

        return results

    # Behavior: Execute one upload job: update state to 'uploading', call the storage
    #           backend, record the attempt, and update state to 'complete' or schedule retry.
    #
    # Exceptions: No exceptions (errors result in retry scheduling or permanent failure)
    #
    # Return: Updated upload job dict after the attempt
    #
    # Parameters:
    #       job: upload job dict from store.get_pending_upload_jobs()
    #
    #       progress_cb: optional progress callback forwarded to the storage backend
    def _process_one(
        self,
        job: dict,
        progress_cb: Optional[Callable] = None,
    ) -> dict:
        upload_job_id = job["upload_job_id"]
        storage_key = job.get("storage_key") or job["upload_job_id"]
        local_path = self._get_local_path(job)

        if not local_path or not local_path.exists():
            error = f"Local file not found: {local_path}"
            logger.error("Upload job %s: %s", upload_job_id[:8], error)
            return self._fail_job(job, error)

        logger.info("Processing upload job %s → %s",
                    upload_job_id[:8], storage_key)

        store.update_upload_job(upload_job_id, self._db_path, state="uploading")
        started_at = datetime.now(timezone.utc).isoformat()

        try:
            def _prog(done: int, total: int) -> None:
                if progress_cb:
                    progress_cb(storage_key, done, total)

            self._storage.upload(local_path, storage_key, progress_cb=_prog,
                                 upload_job_id=upload_job_id)

            store.record_upload_attempt(
                upload_job_id, success=True,
                bytes_uploaded=job.get("byte_size") or 0,
                started_at=started_at,
                db_path=self._db_path,
            )
            updated = store.update_upload_job(
                upload_job_id, self._db_path,
                state="complete",
                uploaded_at=datetime.now(timezone.utc).isoformat(),
            )
            logger.info("Upload job %s complete", upload_job_id[:8])
            return updated

        except Exception as exc:
            error_msg = str(exc)
            store.record_upload_attempt(
                upload_job_id, success=False,
                error_message=error_msg,
                started_at=started_at,
                db_path=self._db_path,
            )
            return self._fail_job(job, error_msg)

    # Behavior: Increment retry_count and either mark the job 'failed' if retries are
    #           exhausted or schedule the next retry with exponential backoff.
    #
    # Exceptions: No exceptions
    #
    # Return: Updated upload job dict
    #
    # Parameters:
    #       job: upload job dict to update
    #
    #       error_msg: description of the error that caused this failure
    def _fail_job(self, job: dict, error_msg: str) -> dict:
        upload_job_id = job["upload_job_id"]
        retry_count = job.get("retry_count", 0) + 1
        max_retries = job.get("max_retries", 5)

        if retry_count > max_retries:
            logger.error("Upload job %s exhausted retries: %s",
                         upload_job_id[:8], error_msg)
            return store.update_upload_job(
                upload_job_id, self._db_path,
                state="failed",
                last_error=error_msg,
                retry_count=retry_count,
            )
        else:
            next_retry = _next_retry_at(retry_count)
            delay = _retry_delay(retry_count)
            logger.warning(
                "Upload job %s failed (attempt %d/%d), retry in %ds: %s",
                upload_job_id[:8], retry_count, max_retries, delay, error_msg
            )
            return store.update_upload_job(
                upload_job_id, self._db_path,
                state="retrying",
                last_error=error_msg,
                retry_count=retry_count,
                next_retry_at=next_retry,
            )

    # Behavior: Look up the local_path of the clip associated with an upload job.
    #
    # Exceptions: No exceptions
    #
    # Return: Path object, or None if the clip or path is missing
    #
    # Parameters:
    #       job: upload job dict containing clip_id
    def _get_local_path(self, job: dict) -> Optional[Path]:
        clip_row = store.get_clip(job["clip_id"], self._db_path)  # type: ignore
        if not clip_row:
            return None
        lp = clip_row.get("local_path")
        return Path(lp) if lp else None
