# Eric Du
# 05/13/2026
# Estia GoPro Capture
# Cloudflare R2 Storage Backend

# This module provides crash-resumable multipart upload to Cloudflare R2
# via the S3-compatible boto3 API. Each part's upload state is persisted in a
# .upload_state.json sidecar file so that uploads survive process restarts.
# On resume, list_parts() confirms what the server already has and only the
# missing parts are re-uploaded.

import json
import logging
import os
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

_PART_SIZE = 100 * 1024 * 1024  # 100 MB per part
_STATE_SUFFIX = ".upload_state.json"


# Behavior: Return the path of the upload state sidecar file for a given local file.
#
# Exceptions: No exceptions
#
# Return: Path to the .upload_state.json sidecar
#
# Parameters:
#       local_path: Path to the video file being uploaded
def _state_file(local_path: Path) -> Path:
    return local_path.parent / (local_path.name + _STATE_SUFFIX)


# S3-compatible multipart upload to Cloudflare R2 with crash-resume via sidecar state
class R2StorageBackend:

    # Behavior: Initialise the R2 backend from explicit parameters or environment variables.
    #           Environment variables: R2_BUCKET, R2_ENDPOINT_URL, R2_ACCESS_KEY_ID,
    #           R2_SECRET_ACCESS_KEY.
    #
    # Exceptions: KeyError if a required env var is missing and no parameter is provided
    #
    # Return: Nothing
    #
    # Parameters:
    #       bucket: R2 bucket name (falls back to R2_BUCKET env var)
    #
    #       endpoint_url: R2 S3-compatible endpoint (falls back to R2_ENDPOINT_URL)
    #
    #       access_key_id: R2 access key (falls back to R2_ACCESS_KEY_ID)
    #
    #       secret_access_key: R2 secret key (falls back to R2_SECRET_ACCESS_KEY)
    def __init__(
        self,
        bucket: Optional[str] = None,
        endpoint_url: Optional[str] = None,
        access_key_id: Optional[str] = None,
        secret_access_key: Optional[str] = None,
    ):
        self.bucket = bucket or os.environ["R2_BUCKET"]
        self._endpoint_url = endpoint_url or os.environ["R2_ENDPOINT_URL"]
        self._access_key_id = access_key_id or os.environ["R2_ACCESS_KEY_ID"]
        self._secret_access_key = secret_access_key or os.environ["R2_SECRET_ACCESS_KEY"]

    # Behavior: Build and return a boto3 S3 client configured for R2.
    #           A new client is created per call to avoid sharing state across threads.
    #
    # Exceptions: No exceptions
    #
    # Return: boto3 S3 client
    def _client(self):
        import boto3
        return boto3.client(
            "s3",
            endpoint_url=self._endpoint_url,
            aws_access_key_id=self._access_key_id,
            aws_secret_access_key=self._secret_access_key,
            region_name="auto",
        )

    # Behavior: Upload local_path to R2 at storage_key using S3 multipart upload.
    #           Loads the sidecar to resume a previously interrupted upload, verifies
    #           completed parts server-side via list_parts(), and uploads only missing parts.
    #           Deletes the sidecar on success.
    #
    # Exceptions: RuntimeError or boto3 exceptions on unrecoverable error
    #
    # Return: storage_key string on success
    #
    # Parameters:
    #       local_path: Path to the local file to upload
    #
    #       storage_key: destination key within the R2 bucket
    #
    #       progress_cb: optional callback(bytes_done, total_bytes)
    #
    #       upload_job_id: stored in the sidecar for cross-referencing with the DB
    def upload(
        self,
        local_path: Path,
        storage_key: str,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        upload_job_id: Optional[str] = None,
    ) -> str:
        client = self._client()
        total_size = local_path.stat().st_size
        state_path = _state_file(local_path)

        # Load or initialise upload state
        state = self._load_state(state_path)
        upload_id = state.get("upload_id")
        completed_parts: list[dict] = state.get("completed_parts", [])
        completed_part_numbers: set[int] = {
            p["PartNumber"] for p in completed_parts
        }

        if upload_id:
            # Verify the multipart upload still exists server-side
            try:
                resp = client.list_parts(
                    Bucket=self.bucket,
                    Key=storage_key,
                    UploadId=upload_id,
                )
                server_parts = {
                    p["PartNumber"] for p in resp.get("Parts", [])
                }
                # Trust server-side state; drop local parts not confirmed by server
                completed_parts = [
                    p for p in completed_parts
                    if p["PartNumber"] in server_parts
                ]
                completed_part_numbers = {p["PartNumber"] for p in completed_parts}
                logger.info(
                    "Resuming multipart upload %s: %d/%d parts done",
                    upload_id[:8], len(completed_parts),
                    -(-total_size // _PART_SIZE)
                )
            except Exception as exc:
                logger.warning("Could not resume upload %s: %s — starting fresh",
                               upload_id[:8], exc)
                upload_id = None
                completed_parts = []
                completed_part_numbers = set()

        if not upload_id:
            # No existing upload — start a new multipart upload
            resp = client.create_multipart_upload(
                Bucket=self.bucket,
                Key=storage_key,
            )
            upload_id = resp["UploadId"]
            logger.info("Started multipart upload %s for %s",
                        upload_id[:8], storage_key)

        bytes_done = sum(
            min(_PART_SIZE, total_size - (p["PartNumber"] - 1) * _PART_SIZE)
            for p in completed_parts
        )

        # Upload parts
        part_number = 1
        offset = 0

        with open(local_path, "rb") as f:
            while offset < total_size:
                chunk = f.read(_PART_SIZE)
                if not chunk:
                    break

                if part_number not in completed_part_numbers:
                    resp = client.upload_part(
                        Bucket=self.bucket,
                        Key=storage_key,
                        UploadId=upload_id,
                        PartNumber=part_number,
                        Body=chunk,
                    )
                    completed_parts.append({
                        "PartNumber": part_number,
                        "ETag": resp["ETag"],
                    })
                    bytes_done += len(chunk)

                    # Persist state after each part so a crash here is resumable
                    self._save_state(state_path, {
                        "upload_job_id": upload_job_id,
                        "bucket": self.bucket,
                        "key": storage_key,
                        "upload_id": upload_id,
                        "completed_parts": completed_parts,
                    })

                    logger.debug("Uploaded part %d (%d bytes)", part_number, len(chunk))

                if progress_cb:
                    progress_cb(bytes_done, total_size)

                offset += len(chunk)
                part_number += 1

        # Finalise the multipart upload
        client.complete_multipart_upload(
            Bucket=self.bucket,
            Key=storage_key,
            UploadId=upload_id,
            MultipartUpload={"Parts": sorted(completed_parts, key=lambda p: p["PartNumber"])},
        )

        # Clean up sidecar now that upload is complete
        if state_path.exists():
            state_path.unlink()

        logger.info("Upload complete: s3://%s/%s", self.bucket, storage_key)
        return storage_key

    # Behavior: Return the public-style URL for an object in this bucket.
    #
    # Exceptions: No exceptions
    #
    # Return: URL string for the object
    #
    # Parameters:
    #       storage_key: key within the bucket
    def get_url(self, storage_key: str) -> str:
        return f"{self._endpoint_url}/{self.bucket}/{storage_key}"

    # Behavior: Check whether an object already exists at the given storage key.
    #           Uses head_object; returns False on any exception (including 404).
    #
    # Exceptions: No exceptions
    #
    # Return: True if the object exists, False otherwise
    #
    # Parameters:
    #       storage_key: key within the bucket to check
    def exists(self, storage_key: str) -> bool:
        client = self._client()
        try:
            client.head_object(Bucket=self.bucket, Key=storage_key)
            return True
        except Exception:
            return False

    # Behavior: Read a JSON sidecar state file and return its contents as a dict.
    #
    # Exceptions: No exceptions
    #
    # Return: Dict with upload state fields, or empty dict if missing/corrupt
    #
    # Parameters:
    #       path: Path to the sidecar file
    @staticmethod
    def _load_state(path: Path) -> dict:
        if path.exists():
            try:
                return json.loads(path.read_text())
            except Exception:
                pass
        return {}

    # Behavior: Write upload state to the sidecar JSON file.
    #
    # Exceptions: No exceptions (propagates OSError on disk write failure)
    #
    # Return: Nothing
    #
    # Parameters:
    #       path: Path to the sidecar file
    #
    #       state: dict to serialise
    @staticmethod
    def _save_state(path: Path, state: dict) -> None:
        path.write_text(json.dumps(state, indent=2))
