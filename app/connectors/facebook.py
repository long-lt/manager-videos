from __future__ import annotations

import mimetypes
import re
from pathlib import Path

import requests

from .base import BaseConnector, ConnectorError, PublishResult, require

TIMEOUT = (20, 240)
_TOKEN_RE = re.compile(r"(access_token=)[^&\s'\")]+", re.IGNORECASE)


def _clean_network_error(exc: Exception) -> str:
    raw = _TOKEN_RE.sub(r"\1***", str(exc))
    if "Failed to resolve" in raw or "NameResolutionError" in raw or "nodename nor servname" in raw:
        return "Facebook Reels upload thất bại do lỗi mạng: Không kết nối được graph.facebook.com (mất mạng hoặc máy đang sleep)."
    return f"Facebook Reels upload thất bại do lỗi mạng: {raw}"


class FacebookConnector(BaseConnector):
    platform = "facebook"

    def _base(self, settings: dict) -> str:
        version = settings.get("api_version", "v27.0").strip()
        if not version.startswith("v"):
            version = "v" + version
        return f"https://graph.facebook.com/{version}"

    def test(self, external_id: str, settings: dict) -> str:
        require(settings, "page_id", "page_access_token")
        try:
            response = requests.get(
                f"{self._base(settings)}/{settings['page_id']}",
                params={"fields": "id,name", "access_token": settings["page_access_token"]},
                timeout=TIMEOUT,
            )
            data = response.json()
            if not response.ok or data.get("error"):
                raise ConnectorError(data.get("error", {}).get("message") or response.text[:500])
            return f"{data.get('name', 'Facebook Page')} · {data.get('id', settings['page_id'])}"
        except requests.RequestException as exc:
            raise ConnectorError(f"Không kết nối được Meta Graph API: {exc}") from exc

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
        require(settings, "page_id", "page_access_token")
        page_id = settings["page_id"]
        token = settings["page_access_token"]
        base = self._base(settings)
        size = file_path.stat().st_size
        try:
            start = requests.post(
                f"{base}/{page_id}/video_reels",
                params={"upload_phase": "START", "access_token": token},
                timeout=TIMEOUT,
            )
            start_data = start.json()
            if not start.ok or start_data.get("error"):
                raise ConnectorError(start_data.get("error", {}).get("message") or start.text[:500])
            video_id = start_data.get("video_id")
            upload_url = start_data.get("upload_url")
            if not video_id or not upload_url:
                raise ConnectorError("Meta không trả về video_id/upload_url khi bắt đầu upload Reel.")

            with file_path.open("rb") as f:
                upload = requests.post(
                    upload_url,
                    data=f,
                    headers={
                        "Authorization": f"OAuth {token}",
                        "offset": "0",
                        "file_size": str(size),
                        "Content-Type": "application/octet-stream",
                    },
                    timeout=TIMEOUT,
                )
            upload_data = upload.json() if upload.content else {}
            if not upload.ok or upload_data.get("success") is False or upload_data.get("error"):
                raise ConnectorError(f"Meta upload thất bại: {upload_data.get('error', {}).get('message') or upload.text[:500]}")

            try:
                finish = requests.post(
                    f"{base}/{page_id}/video_reels",
                    params={
                        "upload_phase": "FINISH",
                        "video_id": video_id,
                        "video_state": "PUBLISHED",
                        "title": (title or file_path.stem)[:255],
                        "description": description or "",
                        "access_token": token,
                    },
                    timeout=TIMEOUT,
                )
            except (requests.ConnectionError, requests.Timeout):
                return PublishResult("processing", external_id=str(video_id))
            if finish.status_code >= 500:
                return PublishResult("processing", external_id=str(video_id))
            finish_data = finish.json()
            if not finish.ok or finish_data.get("error") or finish_data.get("success") is False:
                raise ConnectorError(f"Meta không thể xuất bản Reel: {finish_data.get('error', {}).get('message') or finish.text[:500]}")
            return PublishResult(status="processing", external_id=str(video_id))
        except requests.RequestException as exc:
            raise ConnectorError(_clean_network_error(exc)) from exc
        except ValueError as exc:
            raise ConnectorError(f"Facebook Reels upload thất bại do lỗi mạng: phản hồi không hợp lệ ({exc}).") from exc

    def check_status(self, video_id: str, settings: dict) -> PublishResult:
        require(settings, "page_access_token")
        response = requests.get(
            f"{self._base(settings)}/{video_id}",
            params={"fields": "status"},
            headers={"Authorization": f"Bearer {settings['page_access_token']}"},
            timeout=(5, 10),
        )
        if not response.ok:
            raise ConnectorError(f"Meta từ chối truy vấn trạng thái (HTTP {response.status_code}).")
        data = response.json()
        if data.get("error"):
            raise ConnectorError("Meta từ chối truy vấn trạng thái Reel.")
        details = data.get("status", {})
        video_status = details.get("video_status")
        publishing_phase = details.get("publishing_phase", {})
        publish_status = publishing_phase.get("publish_status")
        phases = ("uploading_phase", "processing_phase", "publishing_phase")
        if (
            video_status in {"error", "upload_failed", "expired"}
            or publish_status == "error"
            or any(details.get(phase, {}).get("status") == "error" for phase in phases)
        ):
            return PublishResult("failed", external_id=video_id, message="Meta báo không thể xuất bản Reel.")
        if publish_status == "published" or (
            publish_status is None and video_status == "ready" and publishing_phase.get("status") == "complete"
        ):
            return PublishResult("success", external_id=video_id, url=f"https://www.facebook.com/reel/{video_id}")
        return PublishResult("processing", external_id=video_id)

    def upload_thumbnail(self, video_id: str, settings: dict, thumbnail_path: Path) -> str:
        """Upload and set a preferred custom thumbnail on a published Facebook Reel."""
        require(settings, "page_access_token")
        if not thumbnail_path or not thumbnail_path.is_file():
            return ""
        if thumbnail_path.stat().st_size > 10 * 1024 * 1024:
            return " (Bỏ qua thumbnail Facebook vì vượt quá 10MB.)"
        mime = mimetypes.guess_type(thumbnail_path.name)[0] or "image/png"
        try:
            with thumbnail_path.open("rb") as f:
                resp = requests.post(
                    f"{self._base(settings)}/{video_id}/thumbnails",
                    headers={"Authorization": f"Bearer {settings['page_access_token']}"},
                    data={"is_preferred": "true"},
                    files={"source": (thumbnail_path.name, f, mime)},
                    timeout=(15, 60),
                )
            data = resp.json() if resp.content else {}
            if not resp.ok or data.get("error") or data.get("success") is False:
                err_msg = data.get("error", {}).get("message") if isinstance(data, dict) else ""
                return f" (Không thể đặt thumbnail Facebook: {err_msg or f'HTTP {resp.status_code}'}.)"
            return ""
        except Exception as exc:
            return f" (Không thể đặt thumbnail Facebook: {_clean_network_error(exc)})"
