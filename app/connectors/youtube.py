from __future__ import annotations

import json
from pathlib import Path

import requests
from google.auth.transport.requests import Request

from .base import BaseConnector, ConnectorError, PublishResult, require

YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
YOUTUBE_READ_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
YOUTUBE_SCOPES = (YOUTUBE_SCOPE, YOUTUBE_READ_SCOPE)


def _format_youtube_upload_error(exc: Exception) -> str:
    raw = str(exc)
    reason = ""
    api_message = ""
    content = getattr(exc, "content", None)
    if isinstance(content, (bytes, bytearray)):
        try:
            payload = json.loads(content.decode("utf-8", errors="ignore"))
            err = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(err, dict):
                api_message = str(err.get("message") or "")
                errors = err.get("errors")
                if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                    reason = str(errors[0].get("reason") or "")
        except Exception:
            pass
    if not reason:
        for known in ("uploadLimitExceeded", "quotaExceeded", "invalidPublishAt", "youtubeSignupRequired"):
            if known in raw:
                reason = known
                break

    if reason == "uploadLimitExceeded":
        return (
            "YouTube từ chối (uploadLimitExceeded): Kênh đã vượt giới hạn số video được phép tải lên trong 24 giờ qua. "
            "Hãy đợi YouTube mở lại hạn mức (thường sau ~24 giờ), giảm số video đăng/ngày hoặc giãn khoảng cách trong Auto-Loop."
        )
    if reason == "quotaExceeded":
        return (
            "YouTube từ chối (quotaExceeded): Dự án Google API đã hết hạn mức quota trong ngày (10.000 units/ngày). "
            "Hạn mức sẽ tự đặt lại lúc 0h giờ Thái Bình Dương (khoảng 14h–15h giờ Việt Nam)."
        )
    if reason == "invalidPublishAt":
        return (
            "YouTube từ chối (invalidPublishAt): Thời gian hẹn giờ công khai trên YouTube không hợp lệ "
            "(phải ở tương lai và đúng định dạng UTC)."
        )
    if reason:
        detail = api_message or raw
        return f"YouTube từ chối ({reason}): {detail}"
    return f"YouTube upload thất bại: {raw}"


def list_youtube_channels(access_token: str) -> list[dict[str, str]]:
    params = {"part": "id,snippet", "mine": "true", "maxResults": 50}
    channels = {}
    seen_pages = set()
    while True:
        try:
            response = requests.get(
                "https://www.googleapis.com/youtube/v3/channels",
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
                timeout=(5, 15),
                allow_redirects=False,
            )
            if response.status_code != 200:
                raise ConnectorError(f"Không đọc được danh sách kênh YouTube (HTTP {response.status_code}).")
            data = response.json()
        except (requests.RequestException, ValueError):
            raise ConnectorError("Không đọc được danh sách kênh YouTube.") from None
        if not isinstance(data, dict) or not isinstance(data.get("items", []), list):
            raise ConnectorError("YouTube trả về danh sách kênh không hợp lệ.")
        for item in data.get("items", []):
            if not isinstance(item, dict):
                raise ConnectorError("YouTube trả về danh sách kênh không hợp lệ.")
            channel_id = item.get("id")
            if not isinstance(channel_id, str) or not channel_id:
                raise ConnectorError("YouTube trả về kênh thiếu ID.")
            snippet = item.get("snippet")
            title = snippet.get("title") if isinstance(snippet, dict) else None
            channels[channel_id] = {"id": channel_id, "name": title if isinstance(title, str) and title else channel_id}
        next_page = data.get("nextPageToken")
        if not next_page:
            return list(channels.values())
        if not isinstance(next_page, str) or next_page in seen_pages:
            raise ConnectorError("YouTube trả về phân trang không hợp lệ.")
        seen_pages.add(next_page)
        params["pageToken"] = next_page


def _verified_channel(external_id: str, access_token: str) -> dict[str, str]:
    channels = list_youtube_channels(access_token)
    if len(channels) != 1 or channels[0]["id"] != external_id:
        raise ConnectorError("Quyền Google hiện tại không xác định đúng kênh đã lưu. Hãy kết nối lại kênh YouTube.")
    return channels[0]


class YouTubeConnector(BaseConnector):
    platform = "youtube"

    def _credentials(self, settings: dict):
        require(settings, "client_id", "client_secret", "refresh_token")
        try:
            from google.oauth2.credentials import Credentials
        except ImportError as exc:
            raise ConnectorError("Thiếu thư viện Google. Chạy lại run.sh để cài dependencies.") from exc
        return Credentials(
            token=None,
            refresh_token=settings["refresh_token"],
            token_uri="https://oauth2.googleapis.com/token",
            client_id=settings["client_id"],
            client_secret=settings["client_secret"],
            scopes=YOUTUBE_SCOPES if settings.get("verify_channel") else (YOUTUBE_SCOPE,),
        )

    def _client(self, credentials):
        from googleapiclient.discovery import build

        return build("youtube", "v3", credentials=credentials, cache_discovery=False)

    def test(self, external_id: str, settings: dict) -> str:
        try:
            credentials = self._credentials(settings)
            credentials.refresh(Request())
            granted = credentials.granted_scopes
            upload_scopes = {
                YOUTUBE_SCOPE,
                "https://www.googleapis.com/auth/youtube",
                "https://www.googleapis.com/auth/youtube.force-ssl",
                "https://www.googleapis.com/auth/youtubepartner",
            }
            if granted is not None and upload_scopes.isdisjoint(granted):
                raise ConnectorError("OAuth chưa được cấp quyền tải video lên YouTube.")
            if settings.get("verify_channel"):
                channel = _verified_channel(external_id, credentials.token)
                return f"{channel['name']} ({channel['id']})"
            return "Đã xác thực quyền tải video lên YouTube qua OAuth"
        except ConnectorError:
            raise
        except Exception as exc:
            raise ConnectorError(f"Không xác thực được YouTube: {exc}") from exc

    def publish(
        self,
        file_path: Path,
        external_id: str,
        settings: dict,
        title: str,
        description: str,
        tags: list[str] | None = None,
        thumbnail_path: Path | None = None,
        publish_at: str | None = None,
    ) -> PublishResult:
        try:
            from googleapiclient.http import MediaFileUpload
            credentials = self._credentials(settings)
            if settings.get("verify_channel"):
                credentials.refresh(Request())
                _verified_channel(external_id, credentials.token)
            youtube = self._client(credentials)
            safe_title = (title or file_path.stem)[:100]
            status_body: dict = {
                "privacyStatus": "private" if publish_at else settings.get("privacy_status", "public"),
                "selfDeclaredMadeForKids": False,
            }
            if publish_at:
                status_body["publishAt"] = publish_at
            body = {
                "snippet": {
                    "title": safe_title,
                    "description": (description or "")[:5000],
                    "categoryId": settings.get("category_id", "22"),
                },
                "status": status_body,
            }
            clean_tags: list[str] = []
            total_tag_chars = 0
            for raw_tag in (tags or []):
                tag = raw_tag.strip().lstrip("#")
                if not tag:
                    continue
                cost = len(tag) + (1 if clean_tags else 0)
                if total_tag_chars + cost > 500:
                    break
                clean_tags.append(tag)
                total_tag_chars += cost
            if clean_tags:
                body["snippet"]["tags"] = clean_tags
            request = youtube.videos().insert(
                part="snippet,status",
                body=body,
                media_body=MediaFileUpload(str(file_path), chunksize=8 * 1024 * 1024, resumable=True),
                notifySubscribers=bool(settings.get("notify_subscribers", False)),
            )
            response = None
            while response is None:
                _, response = request.next_chunk()
            video_id = response.get("id")
            if not video_id:
                raise ConnectorError("YouTube không trả về video ID.")
            if publish_at:
                message = f"Video đã được tải lên YouTube và hẹn công khai lúc {publish_at}."
            else:
                message = "Video đã được gửi lên YouTube; trạng thái xử lý có thể tiếp tục cập nhật trên YouTube Studio."
            if thumbnail_path and thumbnail_path.is_file():
                try:
                    if thumbnail_path.stat().st_size <= 2 * 1024 * 1024:
                        youtube.thumbnails().set(
                            videoId=video_id,
                            media_body=MediaFileUpload(str(thumbnail_path)),
                        ).execute()
                    else:
                        message += " (Bỏ qua thumbnail vì vượt quá 2MB.)"
                except Exception:
                    message += " (Không thể đặt ảnh thumbnail tùy chỉnh; hãy kiểm tra xác minh kênh trên YouTube.)"
            return PublishResult(
                status="success",
                external_id=video_id,
                url=f"https://www.youtube.com/shorts/{video_id}",
                message=message,
            )
        except ConnectorError:
            raise
        except Exception as exc:
            raise ConnectorError(_format_youtube_upload_error(exc)) from exc
