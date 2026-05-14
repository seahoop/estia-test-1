#!/usr/bin/env python3
"""
Standalone GoPro BLE diagnostic.
Runs independently of Estia — no app imports, no server, no session state.
This is the source of truth for whether the camera can connect at all.

Usage:
    cd /Users/ericdu/estia
    source venv/bin/activate
    python scripts/gopro_ble_diagnostic.py

Exit 0 = camera connected successfully.
Exit 1 = failure (see output for reason).
"""
import asyncio
import platform
import subprocess
import sys


# ── 1. Version info ───────────────────────────────────────────────────────────

def print_versions() -> bool:
    ok = True
    print(f"Python:     {sys.version.split()[0]}")
    print(f"macOS:      {platform.mac_ver()[0] or 'unknown'}")

    import importlib.metadata
    for pkg in ("open_gopro", "bleak"):
        try:
            ver = importlib.metadata.version(pkg.replace("_", "-"))
            print(f"{pkg:<12} {ver}")
        except importlib.metadata.PackageNotFoundError:
            print(f"{pkg:<12} NOT INSTALLED")
            ok = False

    return ok


# ── 2. BLE scan ───────────────────────────────────────────────────────────────

async def ble_scan(timeout: float = 5.0) -> list:
    from bleak import BleakScanner
    print(f"\nScanning BLE for {timeout:.0f}s…")
    devices = await BleakScanner.discover(timeout=timeout)
    gopros = [d for d in devices if d.name and "GoPro" in d.name]
    print(f"  Total BLE devices visible: {len(devices)}")
    print(f"  GoPro-like devices:        {len(gopros)}")
    for d in gopros:
        print(f"    {d.name!r}  {d.address}")
    return gopros


# ── 3. One clean open() attempt ───────────────────────────────────────────────

async def try_open(name: str, timeout: int = 90) -> bool:
    from open_gopro import WirelessGoPro

    print(f"\nAttempting WirelessGoPro.open() for {name!r}  (timeout={timeout}s)…")
    gopro = WirelessGoPro(
        name,
        interfaces={WirelessGoPro.Interface.BLE},
        maintain_state=False,
    )
    try:
        await asyncio.wait_for(gopro.open(), timeout=timeout)
    except asyncio.TimeoutError:
        print(f"FAIL  open() timed out after {timeout}s")
        return False
    except Exception as exc:
        print(f"FAIL  {type(exc).__name__}: {exc}")
        return False
    else:
        print("PASS  open() completed")
        try:
            resp = await gopro.ble_command.get_open_gopro_api_version()
            print(f"      Open GoPro API version: {resp.data}")
        except Exception as exc:
            print(f"      (could not read API version: {exc})")
        return True
    finally:
        print("Closing connection…")
        try:
            await asyncio.wait_for(gopro.close(), timeout=5)
            print("Closed.")
        except Exception as exc:
            print(f"Close error (non-fatal): {exc}")


# ── 4. macOS Bluetooth preference check ──────────────────────────────────────

def check_bt_prefs(target: str) -> None:
    try:
        out = subprocess.check_output(
            ["system_profiler", "SPBluetoothDataType"], timeout=10, text=True
        )
        if target in out:
            print(f"\nWARNING: '{target}' appears in macOS Bluetooth preferences.")
            print("         Remove it: System Settings → Bluetooth → forget the device.")
        else:
            print(f"\nBluetooth prefs: '{target}' not listed (clean state).")
    except Exception:
        pass


# ── main ──────────────────────────────────────────────────────────────────────

async def main() -> int:
    print("=" * 60)
    print("  Estia GoPro BLE Diagnostic")
    print("=" * 60)

    if not print_versions():
        print("\nInstall missing packages: pip install open-gopro bleak")
        return 1

    gopros = await ble_scan()
    if not gopros:
        print("\nNo GoPro devices found.")
        print("  → Power on the GoPro (hold Mode button).")
        print("  → Ensure Bluetooth is enabled on this Mac.")
        print("  → Close GoPro Quik — it holds the BLE slot.")
        return 1

    target = gopros[0].name
    check_bt_prefs(target)

    success = await try_open(target)

    print("\n" + "=" * 60)
    if success:
        print("  RESULT: PASS — camera connects cleanly outside Estia.")
        print("  The Estia connect route should work. Restart the server.")
    else:
        print("  RESULT: FAIL — camera does not connect at the BLE layer.")
        print("  Fix this first before debugging Estia.")
        print()
        print("  Checklist:")
        print("    1. Power-cycle the GoPro (hold Mode until screen off, then on).")
        print("    2. Forget 'GoPro 3073' in macOS System Settings → Bluetooth.")
        print("    3. Close GoPro Quik.")
        print("    4. Ensure no phone/tablet is connected to the camera.")
        print("    5. Re-run this script.")
    print("=" * 60)

    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
