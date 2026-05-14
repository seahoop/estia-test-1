# Estia Capture

Professional job-site video capture system. Records with a GoPro, downloads clips wirelessly, and stores them locally or uploads to cloud storage.

---

## What works vs. what does not

| Feature | Status |
|---|---|
| BLE connection to GoPro HERO Lite (GoPro 3073) | Hardware-proven |
| Start / stop recording via BLE | Hardware-proven |
| WiFi AP credentials via BLE | Hardware-proven |
| Clip download over HTTP (10.5.5.9) | Implemented, not fully end-to-end proven |
| Session state machine + SQLite durability | Unit-tested (58 tests) |
| Mock adapter — full pipeline without camera | Tested |
| FastAPI capture service | Implemented |
| React dashboard | Implemented |
| Cloud upload (R2 / S3) | Not configured — clips saved locally only |
| Long-duration recording (4–8 h) | Not tested |
| Multi-camera | Not implemented |

---

## Requirements

- macOS (BLE via CoreBluetooth)
- Python 3.13 (hardware adapter) or 3.11+ (tests only)
- Node 18+
- Physical GoPro HERO Lite for hardware mode

---

## Install

```bash
# Python backend
python3.13 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Frontend
cd ui && npm install
```

---

## Run

### Frontend

```bash
cd ui && npm run dev
# Opens at http://localhost:5173
```

The dashboard connects to the capture service on startup.
If the service is offline, all controls are disabled and the exact command to start it is shown.

### Capture service (backend)

```bash
source venv/bin/activate
uvicorn capture.api.server:app --port 8000 --reload
```

The dashboard polls `GET /api/health` on load. If unreachable, controls stay disabled.

### Hardware smoke test (requires physical GoPro)

```bash
source venv/bin/activate
python -m capture.hardware_smoke --duration 30
```

Results print to console. A JSON report is written to `smoke_test_TIMESTAMP.json`.
Commit this file as evidence of a passing hardware validation.

### Mock simulation (no camera needed)

```bash
source venv/bin/activate
python -m capture.simulate --clips 2
```

Runs the full pipeline end-to-end using the mock adapter.

---

## Tests

```bash
source venv/bin/activate
python -m pytest tests/ -q        # 32 Python unit + integration tests

cd ui && npm test -- --run        # 10 React component tests
```

---

## Connect a real GoPro

1. Power on the GoPro HERO Lite.
2. Enable Bluetooth on this Mac.
3. Do not open GoPro Quik — it will steal the BLE connection slot.
4. In the dashboard, select **GoPro Hardware**, click **New Session**, then **Connect Camera**.

The camera is hard-coded to `GoPro 3073`. To use a different unit, change `DESIGNATED_CAMERA`
in `capture/adapters/gopro.py`.

Connection sequence (each step has a timeout and a clear failure message):
1. BLE scan — ≤ 6 s
2. BLE open — ≤ 20 s
3. WiFi credentials via BLE
4. Camera WiFi AP enabled; Mac joins via `networksetup`
5. Preflight: battery %, SD free, overheating, serial, model

---

## Cloud upload

Not configured by default. Clips are saved to `~/estia_downloads/<session_id>/`.

To enable:
1. Add R2 or S3 credentials to `.env` (backend).
2. Implement the upload call in `capture/storage/r2.py`.
3. The dashboard shows "Cloud upload not configured" until credentials are present.

---

## Project layout

```
capture/
  adapters/
    base.py           Abstract adapter interface + shared types
    gopro.py          Real GoPro hardware adapter (BLE + HTTP)
    mock.py           Mock adapter for dev and testing
  api/
    server.py         FastAPI app factory
    routes.py         REST endpoints + background pipeline
  db/
    schema.py         SQLite schema
    store.py          CRUD operations
  session.py          10-state session machine
  clip.py             Clip model and chapter grouping
  download.py         Chunked HTTP download with resume support
  upload_queue.py     Durable upload queue with exponential backoff
  storage/
    local.py          Local filesystem backend
    r2.py             Cloudflare R2 multipart upload
  checksum.py         SHA-256 utilities
  simulate.py         CLI mock simulation
  hardware_smoke.py   Manual hardware smoke test

ui/src/
  Dashboard.jsx       Main capture dashboard
  api.js              Typed API client
  hooks/useSession.js Session polling hook

tests/                58 Python unit and integration tests
```

---

## Known limitations

- `open-gopro` 0.23.0 (GitHub main, not on PyPI): Lit Hero support added in this version.
  One patch applied in `gopro_wireless.py`: `_ble_disconnect_event.clear()` at the start of
  each retry in `open()`. Without it, the Lit Hero's expected bonding disconnect (after
  `set_pairing_complete`) sets an event that is never cleared, causing `ConnectionTerminated`
  on all retries after the first.
- WiFi join via `networksetup` has no retry. If the camera AP is slow to start, the first
  HTTP download may fail. Re-run the smoke test or session to retry.
- SD card free space is an approximation from the raw SDK value.
- macOS CoreBluetooth reconnect (without camera in pairing mode) is unreliable on Hero 12+
  and Lit Hero per GoPro issue #597. Power-cycling the camera resets this.
