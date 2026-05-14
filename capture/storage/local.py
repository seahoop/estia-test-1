# Eric Du
# 05/13/2026
# Estia GoPro Capture
# Local Filesystem Storage Backend

# This module provides a local-disk "upload" backend used for testing and
# mock simulations. It copies the clip file to an uploads directory instead
# of sending it over the network. No credentials or network access required.

import hashlib
import shutil
from pathlib import Path
from typing import Optional


# Simulates cloud upload by copying files into a local directory; used for testing
class LocalStorageBackend:

    # Behavior: Initialise the backend with the directory where uploaded files will be placed.
    #           Creates the directory if it does not already exist.
    #
    # Exceptions: No exceptions
    #
    # Return: Nothing
    #
    # Parameters:
    #       dest_dir: local Path that acts as the "bucket" for this backend
    def __init__(self, dest_dir: Path):
        self.dest_dir = dest_dir
        self.dest_dir.mkdir(parents=True, exist_ok=True)

    # Behavior: Copy local_path to dest_dir/storage_key, streaming in 64 KB chunks
    #           and calling progress_cb periodically if provided.
    #
    # Exceptions: No exceptions (propagates OSError on disk failure)
    #
    # Return: The storage_key string on success
    #
    # Parameters:
    #       local_path: Path to the local file to "upload"
    #
    #       storage_key: relative path within dest_dir (used as the object key)
    #
    #       progress_cb: optional callback(bytes_done, total_bytes)
    #
    #       upload_job_id: unused in local backend; included for interface parity with R2
    def upload(
        self,
        local_path: Path,
        storage_key: str,
        progress_cb=None,
        upload_job_id: str = None,
    ) -> str:
        dest = self.dest_dir / storage_key
        dest.parent.mkdir(parents=True, exist_ok=True)

        total = local_path.stat().st_size
        written = 0
        chunk_size = 65536

        with open(local_path, "rb") as fsrc, open(dest, "wb") as fdst:
            while True:
                chunk = fsrc.read(chunk_size)
                if not chunk:
                    break
                fdst.write(chunk)
                written += len(chunk)
                if progress_cb:
                    progress_cb(written, total)

        return storage_key

    # Behavior: Check whether a file already exists at the given storage key.
    #
    # Exceptions: No exceptions
    #
    # Return: True if the file exists, False otherwise
    #
    # Parameters:
    #       storage_key: relative path within dest_dir to check
    def exists(self, storage_key: str) -> bool:
        return (self.dest_dir / storage_key).exists()

    # Behavior: Return a file:// URL for the stored object.
    #
    # Exceptions: No exceptions
    #
    # Return: file:// URL string pointing to the stored file
    #
    # Parameters:
    #       storage_key: relative path within dest_dir
    def get_url(self, storage_key: str) -> str:
        return f"file://{self.dest_dir / storage_key}"
