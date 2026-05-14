# Eric Du
# 05/13/2026
# Estia GoPro Capture
# GoPro Real Hardware Adapter

# This module provides the real GoPro adapter that connects to a physical
# GoPro HERO camera via BLE, enables its WiFi AP, controls recording, and
# downloads clips over HTTP. Requires open-gopro>=0.21.0 and a macOS host.
# Cannot be used in CI without a physical camera.

import asyncio
import hashlib
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from .base import (
    BaseGoProAdapter,
    CameraStatus,
    CameraTelemetry,
    ClipInfo,
    DownloadResult,
    PreflightInfo,
)
logger = logging.getLogger(__name__)

# Only one BLE open() may run at a time — CoreBluetooth is process-wide and
# concurrent attempts corrupt each other's state.
_BLE_LOCK: asyncio.Lock = asyncio.Lock()


def _parse_gopro_filename(filename: str) -> tuple[int, str]:
    stem = filename.upper().replace(".MP4", "")
    if len(stem) == 8 and stem[0] == "G" and stem[1] in ("X", "H"):
        try:
            return int(stem[2:4]), stem[4:8]
        except ValueError:
            pass
    return 1, stem[-4:] if len(stem) >= 4 else "0001"

# Designated camera — GoPro 3073 (the HERO Lite on desk)
DESIGNATED_CAMERA = "GoPro 3073"

_GOPRO_HTTP_BASE = "http://10.5.5.9:8080/videos/DCIM/100GOPRO"
_DOWNLOAD_CHUNK = 512 * 1024   # 512 KB chunks
_ENCODING_POLL_INTERVAL = 2    # seconds between encoding status polls


# Real hardware adapter; communicates with a physical GoPro via BLE and HTTP
class GoProAdapter(BaseGoProAdapter):

    # Behavior: Initialise the adapter. Does not connect to the camera yet.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       identifier: BLE display name of the camera to target (default: DESIGNATED_CAMERA)
    def __init__(self, identifier: Optional[str] = None):
        # Default to the designated camera; caller can override for future use
        self._identifier = identifier or DESIGNATED_CAMERA
        self._gopro = None
        self._connected = False
        self._pre_recording_files: set[str] = set()
        self._wifi_ssid: Optional[str] = None
        self._wifi_password: Optional[str] = None

    # ─── Lifecycle ────────────────────────────────────────────────────────────

    _BLE_SCAN_TIMEOUT = 6   # seconds for preflight scan
    _BLE_OPEN_TIMEOUT = 90  # hard limit on gopro.open(); not the primary fix

    # Behavior: Quick BLE scan to confirm the camera is advertising before
    #           attempting the full open(). Fails fast with a clear message
    #           instead of hanging for minutes if the camera is off.
    #
    # Exceptions: RuntimeError if the camera is not found within BLE_SCAN_TIMEOUT
    #
    # Return: Nothing
    async def _preflight_ble_scan(self) -> None:
        import re
        from bleak import BleakScanner

        name_pattern = re.compile(r"GoPro [A-Z0-9]{4}", re.IGNORECASE)
        logger.info("Scanning for %s (%.0fs)…", self._identifier, self._BLE_SCAN_TIMEOUT)

        # Filter by name pattern and optional exact identifier match
        found = await BleakScanner.find_device_by_filter(
            lambda d, _adv: bool(d.name and name_pattern.match(d.name))
                            and (self._identifier in ("", d.name) or d.name == self._identifier),
            timeout=self._BLE_SCAN_TIMEOUT,
        )
        if found is None:
            raise RuntimeError(
                f"BLE scan: '{self._identifier}' not found after {self._BLE_SCAN_TIMEOUT}s. "
                "Make sure the camera is powered on and not asleep."
            )
        logger.info("BLE scan: found %s (%s)", found.name, found.address)

    # Behavior: Scan for the camera, open a BLE-only connection, retrieve WiFi
    #           credentials via BLE, join the camera's WiFi AP, and collect
    #           preflight data (battery, SD, overheating, serial, model, firmware).
    #
    # Exceptions: RuntimeError if open-gopro is not installed, camera not found,
    #             or BLE connection times out
    #
    # Return: PreflightInfo with all camera health fields populated
    async def connect(self) -> PreflightInfo:
        try:
            from open_gopro import WirelessGoPro
        except ImportError as exc:
            raise RuntimeError(
                "open-gopro is not installed. Run: pip install open-gopro>=0.21.0"
            ) from exc

        # Fail fast if camera is not advertising — avoids hanging in open().
        logger.info("BLE scan — looking for %s…", self._identifier)
        await self._preflight_ble_scan()
        logger.info("Camera found on BLE")

        # One BLE open() at a time. CoreBluetooth is process-wide; concurrent
        # attempts corrupt each other's state and produce zombie tasks.
        async with _BLE_LOCK:
            gopro = WirelessGoPro(
                self._identifier,
                interfaces={WirelessGoPro.Interface.BLE},
                maintain_state=False,
            )
            try:
                await asyncio.wait_for(gopro.open(), timeout=self._BLE_OPEN_TIMEOUT)
            except Exception as exc:
                # Always close the object on any failure — never reuse a gopro
                # instance whose open() did not complete cleanly.
                try:
                    await asyncio.wait_for(gopro.close(), timeout=5.0)
                except Exception:
                    pass
                if isinstance(exc, asyncio.TimeoutError):
                    raise RuntimeError(
                        "GoPro BLE handshake timed out. Run scripts/gopro_ble_diagnostic.py "
                        "to confirm the camera can connect outside Estia, then retry.\n"
                        "  → Power-cycle the GoPro (hold Mode until screen turns off).\n"
                        "  → Forget 'GoPro 3073' in macOS Bluetooth preferences.\n"
                        "  → Close GoPro Quik if open."
                    ) from exc
                raise RuntimeError(f"BLE open failed: {exc}") from exc

            # open() completed cleanly — safe to mark connected.
            self._gopro = gopro
            self._connected = True
        logger.info("BLE open complete")

        logger.info("▶ STEP 3/7  Fetching WiFi credentials over BLE…")
        ap_resp = await self._gopro.ble_command.get_wifi_ssid()
        ssid = ap_resp.data if ap_resp.ok else None
        pw_resp = await self._gopro.ble_command.get_wifi_password()
        password = pw_resp.data if pw_resp.ok else None
        logger.info("✓ STEP 3/7  WiFi credentials: ssid=%s password=%s",
                    ssid or "(none)", "ok" if password else "(none)")

        if ssid and password:
            logger.info("▶ STEP 4/7  Enabling WiFi AP on camera…")
            await self._gopro.ble_command.enable_wifi_ap(enable=True)
            await asyncio.sleep(2)
            logger.info("✓ STEP 4/7  WiFi AP enabled — joining %s…", ssid)
            await self._connect_mac_wifi(ssid, password)
            logger.info("✓ STEP 4/7  Mac joined camera WiFi AP")
        else:
            logger.warning("⚠ STEP 4/7  No WiFi credentials — HTTP download will fail")

        self._wifi_ssid = ssid
        self._wifi_password = password

        logger.info("▶ STEP 5/7  Reading battery level…")
        try:
            batt_resp = await self._gopro.ble_status.internal_battery_percentage.get_value()
            battery_pct = batt_resp.data if batt_resp.data is not None else -1
        except Exception:
            battery_pct = -1
        logger.info("✓ STEP 5/7  Battery: %d%%", battery_pct)

        logger.info("▶ STEP 6/7  Reading SD card + thermal status…")
        try:
            sd_resp = await self._gopro.ble_status.sd_card_remaining.get_value()
            sd_free_mb = (sd_resp.data or 0) // (1024 * 1024)
        except Exception:
            sd_free_mb = 0
        try:
            heat_resp = await self._gopro.ble_status.overheating.get_value()
            overheating = bool(heat_resp.data)
        except Exception:
            overheating = False
        logger.info("✓ STEP 6/7  SD free: %d MB  overheating: %s", sd_free_mb, overheating)

        logger.info("▶ STEP 7/7  Fetching camera info over HTTP…")
        try:
            info_resp = await self._gopro.http_command.get_camera_info()
            info = info_resp.data.get("info", {})
            serial = info.get("serial_number", "unknown")
            model = info.get("model_name", "GoPro")
            firmware = info.get("firmware_version", "unknown")
        except Exception:
            serial = "unknown"
            model = "GoPro"
            firmware = "unknown"
        logger.info("✓ STEP 7/7  Camera: model=%s serial=%s firmware=%s", model, serial, firmware)
        logger.info("═══ CONNECT COMPLETE: %s  battery=%d%%  SD=%dMB ═══",
                    model, battery_pct, sd_free_mb)

        return PreflightInfo(
            camera_serial=serial,
            camera_model=model,
            battery_pct=battery_pct,
            sd_free_mb=sd_free_mb,
            sd_total_mb=0,
            overheating=overheating,
            firmware_version=firmware,
        )

    # Behavior: Switch the camera to its video preset group then set resolution to 1080p.
    #
    # Exceptions: No exceptions (returns False on failure instead)
    #
    # Return: True if both the preset group and resolution were applied successfully
    async def load_video_preset(self) -> bool:
        self._assert_connected()
        from open_gopro.models import proto
        from open_gopro.models.constants.settings import VideoResolution

        logger.info("▶ Loading video preset (HERO Video group + 1080p)…")
        try:
            resp = await self._gopro.ble_command.load_preset_group(
                group=proto.EnumPresetGroup.PRESET_GROUP_ID_VIDEO
            )
            if not resp.ok:
                logger.warning("⚠ load_preset_group not ok: %s", resp)
                return False

            resp = await self._gopro.ble_setting.resolution.set(VideoResolution.NUM_1080)
            if resp.ok:
                logger.info("✓ Video preset loaded (1080p)")
            return resp.ok
        except Exception as exc:
            logger.error("✗ load_video_preset failed: %s", exc)
            return False

    # Behavior: Snapshot pre-recording files, then send the shutter-enable command.
    #
    # Exceptions: RuntimeError if the shutter command is rejected
    #
    # Return: UTC datetime when recording started
    async def start_recording(self) -> datetime:
        self._assert_connected()
        from open_gopro.models.constants.constants import Toggle

        # Snapshot before recording so get_new_clips() can diff afterward
        logger.info("▶ Snapshotting SD card file list before recording…")
        self._pre_recording_files = await self.list_camera_files()
        logger.info("  Pre-recording files on SD: %d", len(self._pre_recording_files))
        started_at = datetime.now(timezone.utc)
        logger.info("▶ Sending shutter ON…")
        resp = await self._gopro.ble_command.set_shutter(shutter=Toggle.ENABLE)
        if not resp.ok:
            raise RuntimeError(f"set_shutter(ENABLE) failed: {resp}")
        logger.info("✓ Recording started at %s", started_at.isoformat())
        return started_at

    # Behavior: Send the shutter-disable command to stop the active recording.
    #
    # Exceptions: No exceptions (returns False on failure instead)
    #
    # Return: True if the stop command was confirmed
    async def stop_recording(self) -> bool:
        self._assert_connected()
        from open_gopro.models.constants.constants import Toggle

        logger.info("▶ Sending shutter OFF…")
        resp = await self._gopro.ble_command.set_shutter(shutter=Toggle.DISABLE)
        if not resp.ok:
            logger.warning("⚠ set_shutter(DISABLE) not ok: %s", resp)
            return False
        logger.info("✓ Recording stopped — camera encoding clip…")
        return True

    # Behavior: Poll BLE encoding status every _ENCODING_POLL_INTERVAL seconds until
    #           the camera reports encoding=False, meaning the MP4 is fully written.
    #
    # Exceptions: No exceptions (returns False on timeout)
    #
    # Return: True if encoding finished within timeout_s, False if timed out
    #
    # Parameters:
    #       timeout_s: maximum seconds to wait before giving up
    async def wait_for_encoding_complete(self, timeout_s: int = 60) -> bool:
        self._assert_connected()
        logger.info("Waiting for encoding to finish (max %ds)…", timeout_s)
        deadline = asyncio.get_event_loop().time() + timeout_s
        while asyncio.get_event_loop().time() < deadline:
            try:
                resp = await self._gopro.ble_status.encoding.get_value()
                if not resp.data:
                    logger.info("Encoding complete")
                    return True
            except Exception as exc:
                logger.warning("Encoding poll error: %s", exc)
            await asyncio.sleep(_ENCODING_POLL_INTERVAL)
        logger.error("Encoding wait timed out after %ds", timeout_s)
        return False

    # Behavior: Fetch the full media list over HTTP and return ClipInfo for every
    #           new MP4 not present in `before`, sorted by chapter number.
    #
    # Exceptions: RuntimeError if get_media_list fails
    #
    # Return: List of ClipInfo sorted by chapter_num
    #
    # Parameters:
    #       before: set of filenames present on the SD card before recording started
    async def get_new_clips(self, before: set[str]) -> list[ClipInfo]:
        self._assert_connected()
        logger.info("Fetching media list…")
        try:
            resp = await self._gopro.http_command.get_media_list()
            all_files = []
            for folder in resp.data.files:
                for f in folder.file_system:
                    all_files.append({
                        "n": f.filename,
                        "s": getattr(f, "size", 0),
                    })
        except Exception as exc:
            raise RuntimeError(f"get_media_list failed: {exc}") from exc

        new_clips = []
        for f in all_files:
            name = f["n"]
            # Skip non-MP4 files (thumbnails, LRV proxies, etc.)
            if not name.upper().endswith(".MP4"):
                continue
            if name in before:
                continue
            chapter_num, recording_num = _parse_gopro_filename(name)
            new_clips.append(ClipInfo(
                camera_filename=name,
                chapter_num=chapter_num,
                recording_num=recording_num,
                byte_size=f.get("s", 0),
            ))

        # Sort so callers always get chapters in order
        result = sorted(new_clips, key=lambda c: c.chapter_num)
        logger.info("Found %d new clip(s): %s", len(result),
                    [c.camera_filename for c in result])
        return result

    # Behavior: Download a single clip from the camera's HTTP server to a local path.
    #           Supports resuming a partial download by seeking to resume_from bytes.
    #           Computes SHA-256 over the entire final file.
    #
    # Exceptions: RuntimeError on non-200/206 HTTP status
    #
    # Return: DownloadResult with sha256, byte_size, and resumed flag populated
    #
    # Parameters:
    #       clip: ClipInfo for the file to download
    #
    #       dest: local Path where the file will be written
    #
    #       resume_from: byte offset to resume from (0 = start fresh)
    #
    #       progress_cb: optional callback(bytes_done, total_bytes)
    async def download_clip(
        self,
        clip: ClipInfo,
        dest: Path,
        resume_from: int = 0,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> DownloadResult:
        self._assert_connected()
        import aiohttp

        url = f"{_GOPRO_HTTP_BASE}/{clip.camera_filename}"
        dest.parent.mkdir(parents=True, exist_ok=True)

        logger.info("Downloading %s → %s (offset=%d)", clip.camera_filename, dest, resume_from)

        total_size = clip.byte_size or 0
        written = resume_from
        sha = hashlib.sha256()

        # Re-hash already-downloaded bytes so the final digest is correct
        if resume_from > 0 and dest.exists():
            with open(dest, "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    sha.update(chunk)

        mode = "ab" if resume_from > 0 else "wb"
        headers = {}
        if resume_from > 0:
            # Request only the missing bytes via HTTP Range header
            headers["Range"] = f"bytes={resume_from}-"

        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=headers) as resp:
                if resp.status not in (200, 206):
                    raise RuntimeError(f"HTTP {resp.status} downloading {url}")
                if total_size == 0:
                    # Derive total from Content-Length when clip.byte_size was unknown
                    cl = resp.headers.get("Content-Length")
                    if cl:
                        total_size = resume_from + int(cl)
                with open(dest, mode) as fdst:
                    async for chunk in resp.content.iter_chunked(_DOWNLOAD_CHUNK):
                        # Write chunk to disk and update running hash
                        fdst.write(chunk)
                        sha.update(chunk)
                        written += len(chunk)
                        if progress_cb and total_size > 0:
                            progress_cb(written, total_size)

        digest = sha.hexdigest()
        logger.info("Download complete: %d bytes sha256=%s…", written, digest[:16])
        return DownloadResult(
            clip_info=clip,
            local_path=dest,
            byte_size=written,
            sha256=digest,
            resumed=resume_from > 0,
        )

    # Behavior: Query BLE status registers to get a live snapshot of camera state.
    #
    # Exceptions: No exceptions (returns disconnected status on error)
    #
    # Return: CameraStatus with recording, encoding, battery, overheating, and SD fields
    async def get_status(self) -> CameraStatus:
        if not self._connected or not self._gopro:
            return CameraStatus(False, False, -1, False, 0, connected=False)
        try:
            enc = await self._gopro.ble_status.encoding.get_value()
            batt = await self._gopro.ble_status.internal_battery_percentage.get_value()
            heat = await self._gopro.ble_status.overheating.get_value()
            sd = await self._gopro.ble_status.sd_card_remaining.get_value()
            return CameraStatus(
                recording=bool(enc.data),
                encoding=bool(enc.data),
                battery_pct=batt.data or -1,
                overheating=bool(heat.data),
                sd_free_mb=(sd.data or 0) // (1024 * 1024),
                connected=True,
            )
        except Exception as exc:
            logger.warning("get_status error: %s", exc)
            return CameraStatus(False, False, -1, False, 0, connected=False)

    # Behavior: Query rich live telemetry — battery, encoding, thermal, SD, clip timing.
    #           Each BLE read is independently try/excepted so a single failing status
    #           does not block the rest. Returns connected=False only when the adapter
    #           is fully disconnected.
    #
    # Exceptions: No exceptions
    #
    # Return: CameraTelemetry with all available fields populated
    async def get_telemetry(self) -> CameraTelemetry:
        if not self._connected or not self._gopro:
            return CameraTelemetry(
                battery_pct=-1, encoding=False, busy=False, overheating=False,
                recording_duration_s=0, sd_free_mb=-1, remaining_video_s=-1,
                connected=False,
            )
        async def _read(coro):
            try:
                resp = await coro
                return resp.data
            except Exception:
                return None

        battery_pct       = await _read(self._gopro.ble_status.internal_battery_percentage.get_value())
        encoding          = await _read(self._gopro.ble_status.encoding.get_value())
        busy              = await _read(self._gopro.ble_status.busy.get_value())
        overheating       = await _read(self._gopro.ble_status.overheating.get_value())
        rec_duration      = await _read(self._gopro.ble_status.video_encoding_duration.get_value())
        sd_bytes          = await _read(self._gopro.ble_status.sd_card_remaining.get_value())
        remaining_video   = await _read(self._gopro.ble_status.remaining_video_time.get_value())

        return CameraTelemetry(
            battery_pct=int(battery_pct) if battery_pct is not None else -1,
            encoding=bool(encoding),
            busy=bool(busy),
            overheating=bool(overheating),
            recording_duration_s=int(rec_duration) if rec_duration is not None else 0,
            sd_free_mb=int(sd_bytes) // (1024 * 1024) if sd_bytes is not None else -1,
            remaining_video_s=int(remaining_video) if remaining_video is not None else -1,
            connected=True,
        )

    # Behavior: Close the open-gopro connection and release BLE resources.
    #
    # Exceptions: No exceptions (logs warnings on error)
    #
    # Return: Nothing
    async def disconnect(self) -> None:
        self._connected = False
        if self._gopro:
            try:
                await self._gopro.close()
            except Exception as exc:
                logger.warning("disconnect error: %s", exc)
            self._gopro = None

    # Behavior: Fetch the current set of filenames on the camera's SD card via HTTP.
    #
    # Exceptions: No exceptions (returns empty set on error)
    #
    # Return: Set of filename strings present on the SD card
    async def list_camera_files(self) -> set[str]:
        if not self._connected or not self._gopro:
            return set()
        try:
            resp = await self._gopro.http_command.get_media_list()
            names = set()
            for folder in resp.data.files:
                for f in folder.file_system:
                    names.add(f.filename)
            return names
        except Exception:
            return set()

    # Behavior: Guard that raises if connect() has not been called successfully.
    #
    # Exceptions: RuntimeError if not connected
    #
    # Return: Nothing
    def _assert_connected(self) -> None:
        if not self._connected or not self._gopro:
            raise RuntimeError("GoProAdapter: not connected — call connect() first")

    # Behavior: Use macOS networksetup to join the camera's WiFi AP so that HTTP
    #           downloads can proceed. Discovers the Wi-Fi interface name dynamically.
    #
    # Exceptions: No exceptions (logs warnings on failure)
    #
    # Return: Nothing
    #
    # Parameters:
    #       ssid: the WiFi SSID broadcast by the camera
    #
    #       password: the WiFi password provided by the camera via BLE
    async def _connect_mac_wifi(self, ssid: str, password: str) -> None:
        import subprocess

        # Find the Wi-Fi interface name (usually en0, but discover it to be safe)
        wifi_iface = "en0"
        try:
            out = subprocess.check_output(
                ["networksetup", "-listallhardwareports"], timeout=10
            ).decode()
            lines = out.splitlines()
            for i, line in enumerate(lines):
                if "Wi-Fi" in line or "AirPort" in line:
                    for j in range(i + 1, min(i + 3, len(lines))):
                        if lines[j].startswith("Device:"):
                            wifi_iface = lines[j].split(":", 1)[1].strip()
                            break
                    break
        except Exception:
            pass

        logger.info("Connecting Mac WiFi (%s) to AP: %s", wifi_iface, ssid)
        try:
            result = subprocess.run(
                ["networksetup", "-setairportnetwork", wifi_iface, ssid, password],
                capture_output=True,
                text=True,
                timeout=25,
            )
            if result.returncode != 0:
                logger.warning(
                    "networksetup returned %d: %s", result.returncode, result.stderr.strip()
                )
            else:
                logger.info("Mac WiFi joined %s", ssid)
        except subprocess.TimeoutExpired:
            logger.warning("networksetup timed out — WiFi may not be connected")
        except Exception as exc:
            logger.warning("WiFi connect error: %s", exc)
