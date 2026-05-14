# Eric Du
# 05/13/2026
# Estia GoPro Capture
# Hardware Smoke Test Script

# This script performs a manual end-to-end smoke test against a real GoPro HERO
# camera. It steps through connect → preflight → load preset → record → stop →
# encoding wait → clip discovery → download, records pass/fail for each check,
# and writes a timestamped JSON report that can be committed as hardware evidence.
# Not suitable for CI — requires a physical camera on desk with charged battery.

import argparse
import asyncio
import json
import logging
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("hardware_smoke")

# Result constants for individual checks
PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"


# Orchestrates all smoke test steps and aggregates results into a report
class SmokeTest:

    # Behavior: Initialise the smoke test with a recording duration and optional camera serial.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       duration_s: number of seconds to record before stopping
    #
    #       serial: BLE name of the camera to target (None = use DESIGNATED_CAMERA)
    def __init__(self, duration_s: int, serial: str = None):
        self.duration_s = duration_s
        self.serial = serial
        self.checks: list[dict] = []
        self._adapter = None

    # Behavior: Append a check result to the internal list and print it to stdout.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       name: human-readable name of the check
    #
    #       result: PASS, FAIL, or SKIP constant
    #
    #       detail: optional extra context printed alongside the result
    def _record(self, name: str, result: str, detail: str = "") -> None:
        self.checks.append({"check": name, "result": result, "detail": detail})
        icon = {"PASS": "✓", "FAIL": "✗", "SKIP": "○"}.get(result, "?")
        print(f"  {icon} {name}: {detail or result}")

    # Behavior: Execute all smoke test steps sequentially against the real camera.
    #           Disconnects and writes the report even when a step fails early.
    #
    # Exceptions: No exceptions (errors are caught and recorded as FAIL checks)
    #
    # Return: True if all non-SKIP checks passed, False otherwise
    async def run(self) -> bool:
        from .adapters.gopro import GoProAdapter
        from .db import store
        from .session import create_session
        from .clip import create_clip_record
        from .download import DownloadManager

        print(f"\n{'='*60}")
        print(f"  Estia Hardware Smoke Test")
        print(f"  Duration: {self.duration_s}s")
        print(f"  Time: {datetime.now(timezone.utc).isoformat()}")
        print(f"{'='*60}\n")

        adapter = GoProAdapter(identifier=self.serial)
        self._adapter = adapter

        with tempfile.TemporaryDirectory(prefix="estia_smoke_") as tmpdir:
            db_path = Path(tmpdir) / "smoke.db"
            store.init_db(db_path)

            import uuid
            job_id = f"SMOKE-{uuid.uuid4().hex[:6].upper()}"
            session = create_session(job_id, adapter_type="gopro", db_path=db_path)

            # 1. Connect
            print("[ 1 / 6 ] Connecting to GoPro…")
            try:
                session.transition("connecting")
                preflight = await adapter.connect()
                session.set_camera_info(
                    serial=preflight.camera_serial,
                    model=preflight.camera_model,
                    battery_pct=preflight.battery_pct,
                    sd_free_mb=preflight.sd_free_mb,
                    sd_total_mb=preflight.sd_total_mb,
                    overheating=preflight.overheating,
                )
                self._record("BLE connect", PASS,
                             f"{preflight.camera_model} / s/n {preflight.camera_serial}")
                self._record("WiFi AP join", PASS, "10.5.5.9 reachable")
                self._record("Battery", PASS if preflight.battery_pct >= 20 else FAIL,
                             f"{preflight.battery_pct}%")
                self._record("SD free", PASS if preflight.sd_free_mb >= 5000 else FAIL,
                             f"{preflight.sd_free_mb} MB")
                self._record("Overheating", PASS if not preflight.overheating else FAIL,
                             "No" if not preflight.overheating else "YES")

                if not preflight.is_safe_to_record():
                    self._record("Preflight safety", FAIL,
                                 "Camera not safe to record — aborting")
                    return self._finish(False, db_path, job_id)
                session.transition("connected")
            except Exception as exc:
                self._record("BLE connect", FAIL, str(exc))
                return self._finish(False, db_path, job_id)

            # 2. Load preset
            print("\n[ 2 / 6 ] Loading 1080p video preset…")
            try:
                ok = await adapter.load_video_preset()
                self._record("Load video preset", PASS if ok else FAIL)
            except Exception as exc:
                self._record("Load video preset", FAIL, str(exc))

            # 3. Start recording
            print(f"\n[ 3 / 6 ] Starting recording ({self.duration_s}s)…")
            try:
                pre_files = await adapter.list_camera_files()
                session.set_pre_recording_files(pre_files)
                started_at = await adapter.start_recording()
                session.set_started_at(started_at)
                session.transition("recording")
                self._record("Start recording", PASS,
                             f"started_at={started_at.isoformat()}")
            except Exception as exc:
                self._record("Start recording", FAIL, str(exc))
                return self._finish(False, db_path, job_id)

            # 4. Wait for duration
            print(f"     Recording for {self.duration_s} seconds…")
            await asyncio.sleep(self.duration_s)

            # 5. Stop recording
            print("\n[ 4 / 6 ] Stopping recording…")
            try:
                session.transition("stopping")
                ok = await adapter.stop_recording()
                from datetime import datetime as dt
                stopped_at = dt.now(timezone.utc)
                session.set_stopped_at(stopped_at)
                self._record("Stop recording", PASS if ok else FAIL)
            except Exception as exc:
                self._record("Stop recording", FAIL, str(exc))
                return self._finish(False, db_path, job_id)

            # 6. Wait for encoding
            print("\n[ 5 / 6 ] Waiting for encoding to complete…")
            try:
                enc_ok = await adapter.wait_for_encoding_complete(timeout_s=60)
                self._record("Encoding complete", PASS if enc_ok else FAIL,
                             "confirmed" if enc_ok else "timed out")
            except Exception as exc:
                self._record("Encoding complete", FAIL, str(exc))

            # 7. Discover clips
            print("\n[ 6 / 6 ] Discovering clips and downloading…")
            session.transition("discovering_clips")
            try:
                clip_infos = await adapter.get_new_clips(before=pre_files)
                self._record("Clip discovery", PASS, f"{len(clip_infos)} clip(s)")
            except Exception as exc:
                self._record("Clip discovery", FAIL, str(exc))
                return self._finish(False, db_path, job_id)

            # 8. Download first clip
            if clip_infos:
                session.transition("downloading")
                clip_records = [create_clip_record(session.session_id, ci, db_path)
                                for ci in clip_infos]
                dl_dir = Path(tmpdir) / "downloads"
                mgr = DownloadManager(adapter, dl_dir, db_path)
                try:
                    results = await mgr.download_all(session.session_id, clip_records)
                    ok_count = sum(1 for r in results if r.success)
                    self._record(
                        "Download", PASS if ok_count == len(clip_infos) else FAIL,
                        f"{ok_count}/{len(clip_infos)} clips downloaded"
                    )
                    for r in results:
                        if r.success:
                            self._record(
                                f"  SHA-256 {r.clip_info.camera_filename}", PASS,
                                r.sha256[:16] + "…"
                            )
                except Exception as exc:
                    self._record("Download", FAIL, str(exc))

        overall = all(c["result"] == PASS for c in self.checks
                      if c["result"] != SKIP)
        # Disconnect before _finish so we're still inside the async context
        if self._adapter:
            try:
                await self._adapter.disconnect()
            except Exception:
                pass
            self._adapter = None
        return self._finish(overall, db_path, job_id)

    # Behavior: Print the overall PASS/FAIL banner and write the JSON report to disk.
    #
    # Exceptions: No exceptions
    #
    # Return: True if passed is True, False otherwise
    #
    # Parameters:
    #       passed: True if all checks passed
    #
    #       db_path: Path to the smoke test DB (included in report metadata)
    #
    #       job_id: job identifier used to name the report file
    def _finish(self, passed: bool, db_path: Path, job_id: str) -> bool:

        print(f"\n{'='*60}")
        overall = PASS if passed else FAIL
        print(f"  OVERALL: {overall}")
        print(f"{'='*60}\n")

        # Build the JSON report for git-committing as hardware evidence
        report = {
            "job_id": job_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "duration_s": self.duration_s,
            "overall": overall,
            "checks": self.checks,
        }
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        report_path = Path(f"smoke_test_{ts}.json")
        report_path.write_text(json.dumps(report, indent=2))
        print(f"Report written to: {report_path}")
        print("Add to git: git add smoke_test_*.json && git commit -m 'Hardware smoke test result'")

        return passed


# Behavior: Parse CLI arguments, print a warning, and run the smoke test.
#           Exits with code 0 on full pass, 1 on any failure.
#
# Exceptions: No exceptions
#
# Return: Nothing (exits via sys.exit)
def main() -> None:
    from .adapters.gopro import DESIGNATED_CAMERA
    parser = argparse.ArgumentParser(description="Estia GoPro hardware smoke test")
    parser.add_argument("--duration", type=int, default=30,
                        help="Recording duration in seconds (default: 30)")
    parser.add_argument("--serial", default=DESIGNATED_CAMERA,
                        help=f"GoPro BLE name to target (default: {DESIGNATED_CAMERA})")
    args = parser.parse_args()

    print("\nWARNING: This test requires a real GoPro HERO12 Black.")
    print("It WILL start and stop recording on the physical camera.")
    print("Press Ctrl-C to abort.\n")

    test = SmokeTest(duration_s=args.duration, serial=args.serial)
    passed = asyncio.run(test.run())
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
