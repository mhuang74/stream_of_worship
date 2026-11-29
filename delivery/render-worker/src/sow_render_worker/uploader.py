from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sow_render_worker.chapters import ChaptersManifest
from sow_render_worker.r2_client import R2Client, create_r2_client_from_env

logger = logging.getLogger(__name__)


CONTENT_TYPE_MAP: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".mp4": "video/mp4",
    ".json": "application/json",
    ".lrc": "text/plain; charset=utf-8",
    ".txt": "text/plain",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}

DEFAULT_CACHE_CONTROL = "public, max-age=3600"


@dataclass
class RenderArtifacts:
    mp3_path: str | None = None
    mp4_path: str | None = None
    chapters: ChaptersManifest | None = None


@dataclass
class UploadArtifactsResult:
    mp3_r2_key: str | None = None
    mp4_r2_key: str | None = None
    chapters_r2_key: str | None = None
    uploaded_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


def infer_content_type(key: str) -> str:
    ext = Path(key).suffix.lower()
    return CONTENT_TYPE_MAP.get(ext, "application/octet-stream")


class R2Uploader:
    def __init__(self, r2_client: R2Client | None = None):
        client = r2_client or create_r2_client_from_env()
        self._client = client.client
        self._bucket_name = client.bucket_name

    def upload_file(
        self,
        key: str,
        file_path: str,
        content_type: str | None = None,
        cache_control: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> str:
        file_path_obj = Path(file_path)
        file_size = file_path_obj.stat().st_size
        ct = content_type or infer_content_type(key)
        logger.info(
            "Uploading %s (%s, %d bytes)", key, ct, file_size
        )
        extra_args: dict[str, Any] = {
            "ContentType": ct,
            "CacheControl": cache_control or DEFAULT_CACHE_CONTROL,
        }
        if metadata:
            extra_args["Metadata"] = metadata
        self._client.upload_file(
            str(file_path_obj),
            self._bucket_name,
            key,
            ExtraArgs=extra_args,
        )
        logger.info("Upload complete: %s", key)
        return key

    def upload_buffer(
        self,
        key: str,
        buffer: bytes,
        content_type: str | None = None,
        cache_control: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> str:
        logger.info(
            "Uploading %s (%s, %d bytes)", key, content_type or infer_content_type(key), len(buffer)
        )
        self._put_object(key, buffer, content_type, cache_control, metadata)
        logger.info("Upload complete: %s", key)
        return key

    def upload_render_artifacts(
        self,
        render_job_id: str,
        artifacts: RenderArtifacts,
    ) -> UploadArtifactsResult:
        logger.info(
            "Uploading render artifacts for job %s: mp3=%s, mp4=%s, chapters=%s",
            render_job_id,
            "yes" if artifacts.mp3_path else "no",
            "yes" if artifacts.mp4_path else "no",
            "yes" if artifacts.chapters is not None else "no",
        )
        result = UploadArtifactsResult()

        if artifacts.mp3_path:
            key = f"renders/{render_job_id}/output.mp3"
            self.upload_file(
                key,
                artifacts.mp3_path,
                content_type="audio/mpeg",
                cache_control="public, max-age=3600",
                metadata={
                    "render-job-id": render_job_id,
                    "content-type": "audio",
                },
            )
            result.mp3_r2_key = key

        if artifacts.mp4_path:
            key = f"renders/{render_job_id}/output.mp4"
            self.upload_file(
                key,
                artifacts.mp4_path,
                content_type="video/mp4",
                cache_control="public, max-age=3600",
                metadata={
                    "render-job-id": render_job_id,
                    "content-type": "video",
                },
            )
            result.mp4_r2_key = key

        if artifacts.chapters is not None:
            key = f"renders/{render_job_id}/chapters.json"
            json_content = json.dumps(
                artifacts.chapters.to_camel_case_dict(), indent=2, ensure_ascii=False
            )
            buffer = json_content.encode("utf-8")

            self.upload_buffer(
                key,
                buffer,
                content_type="application/json",
                cache_control="public, max-age=3600",
                metadata={
                    "render-job-id": render_job_id,
                    "content-type": "chapters",
                },
            )
            result.chapters_r2_key = key

        logger.info("All render artifacts uploaded for job %s", render_job_id)
        return result

    def delete_render_artifacts(self, render_job_id: str) -> None:
        keys = [
            f"renders/{render_job_id}/output.mp3",
            f"renders/{render_job_id}/output.mp4",
            f"renders/{render_job_id}/chapters.json",
        ]

        for key in keys:
            try:
                self._client.delete_object(Bucket=self._bucket_name, Key=key)
            except Exception as e:
                logger.warning("Failed to delete %s: %s", key, e)

    def delete_render_glue_artifacts(self, render_job_id: str) -> None:
        """Delete only this Render's frozen Glue snapshot copies.

        Lists the exact `renders/{renderJobId}/glue/` prefix (never a sibling
        such as `renders/{id}/glue-other/`) and deletes the returned keys in
        bounded batches through the configured client. Successful outputs live
        outside the prefix and are untouched.
        """
        prefix = f"renders/{render_job_id}/glue/"
        keys: list[str] = []
        continuation_token: str | None = None
        while True:
            params: dict[str, Any] = {
                "Bucket": self._bucket_name,
                "Prefix": prefix,
            }
            if continuation_token is not None:
                params["ContinuationToken"] = continuation_token
            response = self._client.list_objects_v2(**params)
            for entry in response.get("Contents") or []:
                key = entry.get("Key")
                if isinstance(key, str) and key.startswith(prefix):
                    keys.append(key)
            if not response.get("IsTruncated"):
                break
            continuation_token = response.get("NextContinuationToken")
            if not continuation_token:
                break

        for start in range(0, len(keys), 1000):
            batch = keys[start:start + 1000]
            result = self._client.delete_objects(
                Bucket=self._bucket_name,
                Delete={
                    "Objects": [{"Key": key} for key in batch],
                    "Quiet": True,
                },
            )
            errors = (result or {}).get("Errors") or []
            if errors:
                detail = ", ".join(
                    f"{error.get('Key', '?')}:{error.get('Code', 'unknown')}"
                    for error in errors
                )
                raise RuntimeError(
                    f"Failed to delete {len(errors)} render Glue object(s): {detail}"
                )

    def _put_object(
        self,
        key: str,
        body: bytes,
        content_type: str | None = None,
        cache_control: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> None:
        ct = content_type or infer_content_type(key)
        cc = cache_control or DEFAULT_CACHE_CONTROL

        put_kwargs: dict[str, Any] = {
            "Bucket": self._bucket_name,
            "Key": key,
            "Body": body,
            "ContentType": ct,
            "CacheControl": cc,
        }

        if metadata:
            put_kwargs["Metadata"] = metadata

        self._client.put_object(**put_kwargs)
