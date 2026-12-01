from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class PublishResult:
    status: str
    external_id: str = ""
    url: str = ""
    message: str = ""


class ConnectorError(RuntimeError):
    pass


def require(settings: dict, *keys: str) -> None:
    missing = [key for key in keys if not settings.get(key)]
    if missing:
        raise ConnectorError("Thiếu cấu hình: " + ", ".join(missing))


class BaseConnector:
    platform = "base"

    def test(self, external_id: str, settings: dict) -> str:
        raise NotImplementedError

    def check_status(self, external_id: str, settings: dict) -> PublishResult:
        raise NotImplementedError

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
        raise NotImplementedError
