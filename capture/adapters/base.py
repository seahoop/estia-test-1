# Eric Du
# 05/13/2026
# Estia GoPro Capture
# Adapter Base Classes and Shared Data Types

# This module defines the abstract interface that every camera adapter must implement,
# along with the shared dataclasses (PreflightInfo, ClipInfo, DownloadResult,
# CameraStatus) used across both the mock and real adapters.

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional


# Holds all pre-recording health data returned by connect()
@dataclass
class PreflightInfo:
    camera_serial: str
    camera_model: str
    battery_pct: int
    sd_free_mb: int
    sd_total_mb: int
    overheating: bool
    firmware_version: str = ""

    # Behavior: Check whether the camera is in a safe state to begin recording.
    #           Fails if overheating, battery too low, or SD free space too low.
    #
    # Exceptions: No exceptions
    #
    # Return: True if safe to record, False otherwise
    #
    # Parameters:
    #       min_battery: minimum acceptable battery percentage (default 20)
    #
    #       min_sd_free_mb: minimum acceptable free SD space in MB (default 10 000)
    def is_safe_to_record(self, min_battery: int = 20,
                          min_sd_free_mb: int = 10_000) -> bool:
        return (
            not self.overheating
            and self.battery_pct >= min_battery
            and self.sd_free_mb >= min_sd_free_mb
        )


# Represents a single MP4 chapter file on the camera's SD card
@dataclass
class ClipInfo:
    camera_filename: str   # e.g. GX010001.MP4
    chapter_num: int       # CC from filename (1, 2, 3…)
    recording_num: str     # NNNN from filename ("0001")
    byte_size: int = 0
    duration_seconds: float = 0.0


# Returned by download_clip() after a clip has been transferred to disk
@dataclass
class DownloadResult:
    clip_info: ClipInfo
    local_path: Path
    byte_size: int
    sha256: str
    resumed: bool = False
    error: Optional[str] = None

    # Behavior: Convenience property — True when no error was recorded during download.
    #
    # Exceptions: No exceptions
    #
    # Return: True if error is None, False otherwise
    @property
    def success(self) -> bool:
        return self.error is None


# Snapshot of live camera state polled via get_status()
@dataclass
class CameraStatus:
    recording: bool
    encoding: bool
    battery_pct: int
    overheating: bool
    sd_free_mb: int
    connected: bool = True


# Rich live telemetry polled via get_telemetry() — displayed on the monitoring panel
@dataclass
class CameraTelemetry:
    battery_pct: int            # 0–100; -1 if unknown
    encoding: bool              # True while actively recording
    busy: bool                  # True while camera is processing
    overheating: bool           # True if thermal limit exceeded
    recording_duration_s: int   # seconds of current clip; 0 when idle
    sd_free_mb: int             # free SD space in MB; -1 if unknown
    remaining_video_s: int      # estimated seconds of video space left; -1 if unknown
    connected: bool = True      # False when the read itself failed


# Abstract interface all camera adapters must satisfy; connect() must precede all other calls
class BaseGoProAdapter(ABC):

    # Behavior: Establish BLE + WiFi connection and run preflight checks.
    #           Raises RuntimeError on failure; must be called before any other method.
    #
    # Exceptions: RuntimeError if the connection cannot be established
    #
    # Return: PreflightInfo populated with camera health data
    @abstractmethod
    async def connect(self) -> PreflightInfo:
        ...

    # Behavior: Configure the camera for 1080p video recording.
    #
    # Exceptions: No exceptions (returns False on failure instead)
    #
    # Return: True if the preset was applied successfully
    @abstractmethod
    async def load_video_preset(self) -> bool:
        ...

    # Behavior: Start the camera shutter. Must be called after load_video_preset().
    #
    # Exceptions: RuntimeError if the shutter command is rejected
    #
    # Return: UTC datetime of when recording began
    @abstractmethod
    async def start_recording(self) -> datetime:
        ...

    # Behavior: Stop the camera shutter.
    #
    # Exceptions: No exceptions (returns False on failure instead)
    #
    # Return: True when the stop command is confirmed by the camera
    @abstractmethod
    async def stop_recording(self) -> bool:
        ...

    # Behavior: Poll the camera until encoding status reports False (file finalised).
    #           Must be called before get_new_clips() to avoid reading incomplete files.
    #
    # Exceptions: No exceptions (returns False on timeout instead)
    #
    # Return: True if encoding completed within timeout_s seconds, False if timed out
    #
    # Parameters:
    #       timeout_s: maximum seconds to wait before giving up (default 60)
    @abstractmethod
    async def wait_for_encoding_complete(self, timeout_s: int = 60) -> bool:
        ...

    # Behavior: Return ClipInfo for every new MP4 on the camera not present in `before`.
    #           Groups chapters by recording_num and orders by chapter_num.
    #
    # Exceptions: RuntimeError if the media list cannot be fetched
    #
    # Return: List of ClipInfo sorted by chapter_num
    #
    # Parameters:
    #       before: set of camera_filenames snapshotted before recording started
    @abstractmethod
    async def get_new_clips(self, before: set[str]) -> list[ClipInfo]:
        ...

    # Behavior: Download the given clip to dest on the local filesystem.
    #           Supports resuming a partial download via resume_from byte offset.
    #
    # Exceptions: RuntimeError on HTTP/file errors
    #
    # Return: DownloadResult with sha256, byte_size, and resumed flag populated
    #
    # Parameters:
    #       clip: ClipInfo describing the file to download
    #
    #       dest: local Path where the file will be written
    #
    #       resume_from: byte offset to resume from (0 = start fresh)
    #
    #       progress_cb: optional callback(bytes_done, total_bytes) called per chunk
    @abstractmethod
    async def download_clip(
        self,
        clip: ClipInfo,
        dest: Path,
        resume_from: int = 0,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> DownloadResult:
        ...

    # Behavior: Return the current live status of the camera.
    #
    # Exceptions: No exceptions (returns disconnected status on error)
    #
    # Return: CameraStatus snapshot (battery, encoding, overheating, etc.)
    @abstractmethod
    async def get_status(self) -> CameraStatus:
        ...

    # Behavior: Query rich live telemetry from the camera over BLE.
    #           Covers battery, encoding state, thermal, SD space, clip duration,
    #           and estimated remaining video time. All fields gracefully degrade to
    #           sentinel values (-1 / False) when a read fails.
    #
    # Exceptions: No exceptions (returns CameraTelemetry with connected=False on error)
    #
    # Return: CameraTelemetry snapshot
    @abstractmethod
    async def get_telemetry(self) -> CameraTelemetry:
        ...

    # Behavior: Gracefully close BLE and WiFi connections.
    #
    # Exceptions: No exceptions (logs warnings on error)
    #
    # Return: Nothing
    @abstractmethod
    async def disconnect(self) -> None:
        ...

    # Behavior: Return the set of filenames currently present on the camera's SD card.
    #           Default implementation returns an empty set; adapters may override.
    #           Used to snapshot the SD card before recording so get_new_clips() can diff.
    #
    # Exceptions: No exceptions
    #
    # Return: Set of filename strings (e.g. {"GX010001.MP4", "GX020001.MP4"})
    async def list_camera_files(self) -> set[str]:
        return set()
