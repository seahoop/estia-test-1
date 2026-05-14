# Eric Du
# 05/13/2026
# Estia GoPro Capture
# SHA-256 Checksum Utilities

# This module provides SHA-256 hashing helpers used for file integrity
# verification after download and for generating deterministic upload
# idempotency keys that prevent duplicate DB records on retry.

import hashlib
from pathlib import Path


# Behavior: Compute the SHA-256 digest of a file by streaming it in chunks.
#           Handles arbitrarily large files without loading the whole file into memory.
#
# Exceptions: No exceptions (propagates OSError if the file is unreadable)
#
# Return: Hex-encoded SHA-256 digest string
#
# Parameters:
#       path: Path to the file to hash
#
#       chunk_size: bytes to read per iteration (default 64 KB)
def sha256_file(path: Path, chunk_size: int = 65536) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()


# Behavior: Compute the SHA-256 digest of an in-memory byte string.
#
# Exceptions: No exceptions
#
# Return: Hex-encoded SHA-256 digest string
#
# Parameters:
#       data: bytes to hash
def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Behavior: Generate a deterministic idempotency key for an upload job.
#           The same session_id + camera_filename + sha256 always produce the same key,
#           so retried uploads find the existing DB record instead of creating a duplicate.
#
# Exceptions: No exceptions
#
# Return: First 32 hex characters of the SHA-256 of the concatenated inputs
#
# Parameters:
#       session_id: UUID of the recording session
#
#       camera_filename: filename as it appears on the camera SD card (e.g. GX010001.MP4)
#
#       file_sha256: hex SHA-256 digest of the local downloaded file
def make_idempotency_key(session_id: str, camera_filename: str,
                         file_sha256: str) -> str:
    raw = f"{session_id}:{camera_filename}:{file_sha256}"
    return sha256_bytes(raw.encode())[:32]
