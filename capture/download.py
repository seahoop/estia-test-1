# Eric Du
# 05/13/2026
# Estia GoPro Capture
# Resumable Download Manager

# This module manages downloading GoPro clips from the camera to local disk.
# It persists a .download_state sidecar JSON file alongside each partial file
# so that interrupted downloads can be resumed from the last written byte after
# a process restart. SHA-256 integrity is verified after each completed download.

import json
import logging
from pathlib import Path
from typing import Callable, Optional

from .adapters.base import BaseGoProAdapter, ClipInfo, DownloadResult
from .clip import Clip, create_clip_record, get_clips_for_session
from .db import store
from .checksum import sha256_file

logger = logging.getLogger(__name__)

# Suffix appended to the video filename for the sidecar state file
_STATE_SUFFIX = ".download_state"


# Behavior: Return the path of the sidecar state file for a given destination file.
#
# Exceptions: No exceptions
#
# Return: Path to the .download_state file
#
# Parameters:
#       dest: Path to the video file being downloaded
def _state_file(dest: Path) -> Path:
    return dest.parent / (dest.name + _STATE_SUFFIX)


# Behavior: Read the sidecar state file for a partial download, if it exists.
#
# Exceptions: No exceptions
#
# Return: Dict with "bytes_written" and "total" keys, or empty dict if missing/corrupt
#
# Parameters:
#       dest: Path to the video file whose state to read
def _read_state(dest: Path) -> dict:
    sf = _state_file(dest)
    if sf.exists():
        try:
            return json.loads(sf.read_text())
        except Exception:
            pass
    return {}


# Behavior: Write progress state to the sidecar file so a restart can resume.
#
# Exceptions: No exceptions
#
# Return: Nothing
#
# Parameters:
#       dest: Path to the video file being downloaded
#
#       state: dict containing at least "bytes_written" and "total"
def _write_state(dest: Path, state: dict) -> None:
    _state_file(dest).write_text(json.dumps(state, indent=2))


# Behavior: Delete the sidecar state file after a successful download completes.
#
# Exceptions: No exceptions
#
# Return: Nothing
#
# Parameters:
#       dest: Path to the completed video file
def _clear_state(dest: Path) -> None:
    sf = _state_file(dest)
    if sf.exists():
        sf.unlink()


# Orchestrates sequential download of all clips for a session with resume support
class DownloadManager:

    # Behavior: Initialise the download manager with the adapter and destination directory.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       adapter: connected camera adapter to call download_clip() on
    #
    #       dest_dir: local directory where clips will be saved
    #
    #       db_path: Path to the SQLite database file for state updates
    #
    #       progress_cb: optional callback(camera_filename, bytes_done, total_bytes)
    def __init__(
        self,
        adapter: BaseGoProAdapter,
        dest_dir: Path,
        db_path: Path = store._DEFAULT_DB,
        progress_cb: Optional[Callable[[str, int, int], None]] = None,
    ):
        self._adapter = adapter
        self._dest_dir = dest_dir
        self._db_path = db_path
        self._progress_cb = progress_cb

    # Behavior: Download every clip in the list sequentially and return a DownloadResult
    #           per clip. Failed clips are logged but do not abort the remaining downloads.
    #
    # Exceptions: No exceptions
    #
    # Return: List of DownloadResult objects (one per clip, in input order)
    #
    # Parameters:
    #       session_id: UUID of the session (used for logging only)
    #
    #       clips: ordered list of Clip handles to download
    async def download_all(
        self,
        session_id: str,
        clips: list[Clip],
    ) -> list[DownloadResult]:
        results = []
        for clip in clips:
            result = await self._download_one(session_id, clip)
            results.append(result)
            if not result.success:
                logger.error(
                    "Download failed for %s: %s",
                    clip.camera_filename, result.error
                )
        return results

    # Behavior: Download a single clip, resuming from a partial file if a sidecar exists.
    #           Verifies the SHA-256 digest after the download completes.
    #           Updates the clip's DB state to 'downloading', then 'downloaded' or 'failed'.
    #
    # Exceptions: No exceptions (catches all errors and returns DownloadResult with error set)
    #
    # Return: DownloadResult with success, sha256, and byte_size fields populated
    #
    # Parameters:
    #       session_id: UUID of the session (used for logging)
    #
    #       clip: Clip handle to download
    async def _download_one(
        self,
        session_id: str,
        clip: Clip,
    ) -> DownloadResult:
        dest = self._dest_dir / clip.camera_filename
        clip_info = ClipInfo(
            camera_filename=clip.camera_filename,
            chapter_num=clip.chapter_num,
            recording_num=clip.recording_num,
            byte_size=clip.byte_size or 0,
        )

        # Check for partial download state from a previous run
        resume_from = 0
        state = _read_state(dest)
        if state.get("bytes_written") and dest.exists():
            resume_from = dest.stat().st_size
            logger.info(
                "Resuming %s from byte %d",
                clip.camera_filename, resume_from
            )

        clip.mark_downloading()

        try:
            def _progress(done: int, total: int) -> None:
                # Persist progress so a restart can resume from this point
                _write_state(dest, {"bytes_written": done, "total": total})
                if self._progress_cb:
                    self._progress_cb(clip.camera_filename, done, total)

            result = await self._adapter.download_clip(
                clip_info, dest,
                resume_from=resume_from,
                progress_cb=_progress,
            )

            # Verify file integrity after download
            if result.success:
                actual_sha = sha256_file(dest)
                if result.sha256 and result.sha256 != actual_sha:
                    raise ValueError(
                        f"SHA-256 mismatch for {clip.camera_filename}: "
                        f"expected {result.sha256}, got {actual_sha}"
                    )
                clip.mark_downloaded(dest, result.byte_size, actual_sha)
                # Remove sidecar now that the file is complete
                _clear_state(dest)
                logger.info(
                    "Downloaded %s (%d bytes, sha256=%s…)",
                    clip.camera_filename, result.byte_size, actual_sha[:16]
                )

            return result

        except Exception as exc:
            error_msg = str(exc)
            clip.mark_failed(error_msg)
            logger.error("Download error for %s: %s", clip.camera_filename, error_msg)
            return DownloadResult(
                clip_info=clip_info,
                local_path=dest,
                byte_size=0,
                sha256="",
                error=error_msg,
            )
