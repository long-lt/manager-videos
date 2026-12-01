from __future__ import annotations

import mimetypes
import time
from pathlib import Path

import requests

from .base import BaseConnector, ConnectorError, PublishResult, require

API = "https://open.tiktokapis.com"
TIMEOUT = (15, 180)


class TikTokConnector(BaseConnector):
    platform = "tiktok"

    def refresh_if_needed(self, settings: dict) -> tuple[dict, bool]:
        """Refresh a user's token shortly before expiry when refresh credentials are available."""
        required = ("client_key", "client_secret", "refresh_token")
        if not all(settings.get(key) for key in required):
            return settings, False
        expires_at = int(settings.get("expires_at", 0) or 0)
        if expires_at and expires_at > int(time.time()) + 300:
            return settings, False
        try:
            response = requests.post(
                f"{API}/v2/oauth/token/",
                data={
                    "client_key": settings["client_key"],
                    "client_secret": settings["client_secret"],
                    "grant_type": "refresh_token",
                    "refresh_token": settings["refresh_token"],
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=TIMEOUT,
            )
            data = response.json()
            if not response.ok or data.get("error") not in (None, "", "ok"):
                raise ConnectorError(data.get("error_description") or data.get("error") or response.text[:500])
            # TikTok commonly wraps the OAuth payload inside data.
            token_data = data.get("data", data)
            access_token = token_data.get("access_token")
            refresh_token = token_data.get("refresh_token")
            if not access_token:
                raise ConnectorError("TikTok refresh không trả về access_token.")
            updated = dict(settings)
            updated["access_token"] = access_token
            if refresh_token:
                updated["refresh_token"] = refresh_token
            updated["expires_at"] = int(time.time()) + int(token_data.get("expires_in", 86400))
            if token_data.get("open_id"):
                updated["open_id"] = token_data["open_id"]
            return updated, True
        except requests.RequestException as exc:
            raise ConnectorError(f"Không thể làm mới TikTok token: {exc}") from exc

    def _headers(self, settings: dict) -> dict:
        require(settings, "access_token", "open_id")
        return {
            "Authorization": f"Bearer {settings['access_token']}",
            "Content-Type": "application/json; charset=UTF-8",
        }

    def test(self, external_id: str, settings: dict) -> str:
        # The draft-upload scope (video.upload) does not provide a general profile
        # lookup endpoint. Avoid testing with creator_info/query, which belongs to
        # the Direct Post UX and may require additional scopes.
        require(settings, "access_token", "open_id")
        return f"TikTok Open ID {external_id} · thông tin lưu hợp lệ; API sẽ xác thực khi gửi draft"

    def publish(
        self,
        file_path: Path,
        external_id: str,
        settings: dict,
        title: str,
        description: str,
        tags: list[str] | None = None,
        thumbnail_path: Path | None = None,
    ) -> PublishResult:
        """Upload to TikTok Inbox. User must review and finish publishing inside TikTok."""
        headers = self._headers(settings)
        size = file_path.stat().st_size
        if size <= 0:
            raise ConnectorError("Video rỗng.")
        if size > 4 * 1024 * 1024 * 1024:
            raise ConnectorError("TikTok Content Posting API giới hạn video tối đa 4 GB.")
        if file_path.suffix.lower() not in {".mp4", ".mov", ".webm"}:
            raise ConnectorError("TikTok draft upload hỗ trợ MP4, MOV hoặc WEBM; hãy chuyển M4V sang MP4 trước khi đăng.")
        # TikTok requires at least 5 MB per chunk except a small complete file;
        # final chunk may absorb the remaining bytes (up to 128 MB).
        if size <= 10 * 1024 * 1024:
            chunk_size = size
            chunk_count = 1
        else:
            chunk_size = min(10 * 1024 * 1024, 64 * 1024 * 1024)
            chunk_count = max(1, size // chunk_size)
        payload = {
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk_size,
                "total_chunk_count": chunk_count,
            }
        }
        try:
            init = requests.post(
                f"{API}/v2/post/publish/inbox/video/init/",
                headers=headers, json=payload, timeout=TIMEOUT,
            )
            init_data = init.json()
            if not init.ok or init_data.get("error", {}).get("code") != "ok":
                error = init_data.get("error", {})
                raise ConnectorError(f"TikTok không khởi tạo được draft: {error.get('message') or init.text[:500]}")
            result = init_data.get("data", {})
            upload_url = result.get("upload_url")
            publish_id = result.get("publish_id")
            if not upload_url or not publish_id:
                raise ConnectorError("TikTok không trả về upload_url/publish_id.")

            mime_type = mimetypes.guess_type(file_path.name)[0] or "video/mp4"
            with file_path.open("rb") as file:
                for index in range(chunk_count):
                    start = index * chunk_size
                    # Last chunk includes any tail bytes so every non-final chunk is exact-size.
                    end_exclusive = size if index == chunk_count - 1 else start + chunk_size
                    file.seek(start)
                    chunk = file.read(end_exclusive - start)
                    end_inclusive = end_exclusive - 1
                    chunk_headers = {
                        "Content-Type": mime_type,
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {start}-{end_inclusive}/{size}",
                    }
                    is_final_chunk = index == chunk_count - 1
                    try:
                        upload = requests.put(upload_url, data=chunk, headers=chunk_headers, timeout=TIMEOUT)
                    except (requests.ConnectionError, requests.Timeout):
                        if is_final_chunk:
                            return PublishResult("processing", external_id=publish_id)
                        raise
                    if is_final_chunk and upload.status_code >= 500:
                        return PublishResult("processing", external_id=publish_id)
                    if upload.status_code not in (200, 201, 206):
                        raise ConnectorError(f"TikTok upload chunk {index + 1}/{chunk_count} thất bại: HTTP {upload.status_code} {upload.text[:300]}")

            return PublishResult(status="processing", external_id=publish_id)
        except requests.RequestException as exc:
            raise ConnectorError(f"TikTok upload thất bại do lỗi mạng: {exc}") from exc

    def check_status(self, publish_id: str, settings: dict) -> PublishResult:
        response = requests.post(
            f"{API}/v2/post/publish/status/fetch/",
            headers=self._headers(settings),
            json={"publish_id": publish_id},
            timeout=(5, 10),
        )
        if not response.ok:
            raise ConnectorError(f"TikTok từ chối truy vấn trạng thái (HTTP {response.status_code}).")
        data = response.json()
        error = data.get("error", {})
        if error.get("code") != "ok":
            raise ConnectorError(f"TikTok từ chối truy vấn trạng thái: {error.get('code', 'unknown')}.")
        details = data.get("data", {})
        status = details.get("status")
        if status == "FAILED":
            reason = details.get("fail_reason") or "không rõ lý do"
            return PublishResult("failed", external_id=publish_id, message=f"TikTok xử lý thất bại: {reason}.")
        if status == "PUBLISH_COMPLETE":
            return PublishResult("success", external_id=publish_id)
        if status == "SEND_TO_USER_INBOX":
            return PublishResult("draft_uploaded", external_id=publish_id)
        return PublishResult("processing", external_id=publish_id)
