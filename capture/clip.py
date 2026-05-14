# Eric Du
# 05/13/2026
# Estia GoPro Capture
# Clip Model and Chapter Grouping

# This module manages clip records in the database and provides helpers for
# grouping GoPro chapter files (GX010001, GX020001, ...) by recording number
# and validating that no chapters are missing in a sequence.

import logging
from pathlib import Path
from typing import Optional

from .adapters.base import ClipInfo
from .db import store

logger = logging.getLogger(__name__)


# In-process handle for a single clip DB row; all mutations write through to SQLite
class Clip:

    # Behavior: Wrap a raw DB row dict as a Clip handle.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       row: dict from store.get_clip containing all clip columns
    #
    #       db_path: Path to the SQLite file used for write-through updates
    def __init__(self, row: dict, db_path: Path):
        self._row = row
        self._db_path = db_path

    @property
    def clip_id(self) -> str:
        return self._row["clip_id"]

    @property
    def session_id(self) -> str:
        return self._row["session_id"]

    @property
    def camera_filename(self) -> str:
        return self._row["camera_filename"]

    @property
    def chapter_num(self) -> int:
        return self._row["chapter_num"]

    @property
    def recording_num(self) -> str:
        return self._row["recording_num"]

    @property
    def state(self) -> str:
        return self._row["state"]

    @property
    def local_path(self) -> Optional[str]:
        return self._row.get("local_path")

    @property
    def sha256(self) -> Optional[str]:
        return self._row.get("sha256")

    @property
    def byte_size(self) -> Optional[int]:
        return self._row.get("byte_size")

    # Behavior: Return a shallow copy of the DB row as a plain dict.
    #
    # Exceptions: No exceptions
    #
    # Return: dict of all clip columns
    def to_dict(self) -> dict:
        return dict(self._row)

    # ─── State updates ────────────────────────────────────────────────────────

    # Behavior: Transition clip state to "downloading".
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    def mark_downloading(self) -> None:
        self._update(state="downloading")

    # Behavior: Transition clip state to "downloaded" and persist file metadata.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       local_path: absolute path where the file was saved
    #
    #       byte_size: total bytes written to disk
    #
    #       sha256: hex SHA-256 digest of the downloaded file
    def mark_downloaded(self, local_path: Path, byte_size: int,
                        sha256: str) -> None:
        self._update(
            state="downloaded",
            local_path=str(local_path),
            byte_size=byte_size,
            sha256=sha256,
        )

    # Behavior: Transition clip state to "failed" and record the error message.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       error_message: human-readable description of what went wrong
    def mark_failed(self, error_message: str) -> None:
        self._update(state="failed", error_message=error_message)

    # Behavior: Transition clip state to "queued_for_upload".
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    def mark_queued(self) -> None:
        self._update(state="queued_for_upload")

    # Behavior: Transition clip state to "uploading".
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    def mark_uploading(self) -> None:
        self._update(state="uploading")

    # Behavior: Transition clip state to "complete".
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    def mark_complete(self) -> None:
        self._update(state="complete")

    # Behavior: Persist arbitrary field updates to the DB and refresh the local row cache.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    def _update(self, **fields) -> None:
        updated = store.update_clip(self.clip_id, self._db_path, **fields)
        if updated:
            self._row = updated

    # Behavior: Reload the row from the DB to pick up external changes.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    def refresh(self) -> None:
        fresh = store.get_clip(self.clip_id, self._db_path)
        if fresh:
            self._row = fresh


# ─── Factory functions ────────────────────────────────────────────────────────

# Behavior: Insert a new clip record into the DB from a ClipInfo and return a Clip handle.
#
# Exceptions: No exceptions
#
# Return: Clip handle wrapping the newly inserted row
#
# Parameters:
#       session_id: UUID of the parent recording session
#
#       clip_info: ClipInfo containing filename, chapter/recording numbers
#
#       db_path: Path to the SQLite database file
def create_clip_record(session_id: str, clip_info: ClipInfo,
                       db_path: Path = store._DEFAULT_DB) -> Clip:
    row = store.create_clip(
        session_id=session_id,
        camera_filename=clip_info.camera_filename,
        chapter_num=clip_info.chapter_num,
        recording_num=clip_info.recording_num,
        db_path=db_path,
    )
    return Clip(row, db_path)


# Behavior: Fetch all clip rows for a session from the DB and return Clip handles.
#
# Exceptions: No exceptions
#
# Return: List of Clip handles ordered by chapter_num
#
# Parameters:
#       session_id: UUID of the parent recording session
#
#       db_path: Path to the SQLite database file
def get_clips_for_session(session_id: str,
                          db_path: Path = store._DEFAULT_DB) -> list[Clip]:
    rows = store.get_clips_for_session(session_id, db_path)
    return [Clip(r, db_path) for r in rows]


# ─── Chapter grouping ─────────────────────────────────────────────────────────

# Behavior: Group a list of ClipInfo objects by their recording_num (NNNN).
#           Within each group, chapters are sorted by chapter_num.
#           Used to associate multi-chapter clips from the same recording together.
#
# Exceptions: No exceptions
#
# Return: Dict mapping recording_num → sorted list of ClipInfo
#
# Parameters:
#       clips: flat list of ClipInfo from get_new_clips()
def group_clips_by_recording(clips: list[ClipInfo]) -> dict[str, list[ClipInfo]]:
    groups: dict[str, list[ClipInfo]] = {}
    for clip in clips:
        groups.setdefault(clip.recording_num, []).append(clip)
    for key in groups:
        groups[key].sort(key=lambda c: c.chapter_num)
    return groups


# Behavior: Verify that the chapters in a clip list are sequential starting at 1
#           with no gaps (e.g. 1, 2, 3 is valid; 1, 3 is not).
#
# Exceptions: No exceptions
#
# Return: List of warning strings; empty list means the sequence is valid
#
# Parameters:
#       clips: list of ClipInfo to validate
def validate_chapter_sequence(clips: list[ClipInfo]) -> list[str]:
    warnings = []
    sorted_clips = sorted(clips, key=lambda c: c.chapter_num)
    for expected, clip in enumerate(sorted_clips, start=1):
        if clip.chapter_num != expected:
            warnings.append(
                f"Chapter gap: expected chapter {expected}, "
                f"got {clip.chapter_num} ({clip.camera_filename})"
            )
    return warnings
