from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, facebook_oauth, youtube_oauth
from .config import APP_DIR, CHANNELS_VIDEO_ROOT, DEFAULT_META_VERSION, MAX_UPLOAD_BYTES, PORT, VIDEO_DIR
from .connectors.base import ConnectorError
from .connectors.facebook import FacebookConnector
from .connectors.tiktok import TikTokConnector
from .connectors.youtube import YouTubeConnector, list_youtube_channels
from .creator import router as creator_router_module
from .creator import service as creator_service
from .folder_scanner import natural_sort_key, scan_video_folder
from .media import probe_video
from .security import decrypt_json, encrypt_json
from .worker import CONNECTORS, recover_interrupted_jobs, set_auto_loop_tick, start_worker, stop_worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("shorts_manager")
logging.getLogger("uvicorn.access").addFilter(youtube_oauth.CallbackLogFilter())
logging.getLogger("uvicorn.access").addFilter(facebook_oauth.CallbackLogFilter())

CONNECTOR_MAP = {
    "youtube": YouTubeConnector(),
    "tiktok": TikTokConnector(),
    "facebook": FacebookConnector(),
}
ALLOWED_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm"}


def _on_creator_build_complete(output_dir: str) -> None:
    """Auto-rescan the matching Shorts Manager video folder when Creator finishes rendering."""
    target_path = Path(output_dir).resolve()
    with db.connect() as conn:
        rows = conn.execute("SELECT id, path FROM video_folders").fetchall()
    for row in rows:
        try:
            if Path(row["path"]).resolve() == target_path:
                res = _sync_video_folder(row["id"], Path(row["path"]))
                log.info("Auto-synced library after creator build (%s): +%d new, %d updated", row["path"], res["added"], res["updated"])
                return
        except Exception:
            continue


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    recover_interrupted_jobs()
    set_auto_loop_tick(_auto_loop_worker_tick)
    start_worker()
    facebook_oauth.start_https_callback_bridge()
    creator_service.set_on_build_complete(_on_creator_build_complete)
    creator_service.start_creator_background()
    yield
    creator_service.set_on_build_complete(None)
    creator_service.stop_creator_background()
    set_auto_loop_tick(None)
    facebook_oauth.stop_https_callback_bridge()
    stop_worker()


app = FastAPI(title="Shorts Manager", version="0.1.0", lifespan=lifespan)
app.include_router(creator_router_module.router)


@app.middleware("http")
async def local_origin_guard(request, call_next):
    host = request.headers.get("host", "").split(":", 1)[0].strip("[]").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return JSONResponse({"detail": "Shorts Manager chỉ chấp nhận kết nối local."}, status_code=403)
    origin = request.headers.get("origin")
    if origin:
        allowed = {f"http://{host}:{PORT}", f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
        if origin.rstrip("/") not in allowed:
            return JSONResponse({"detail": "Origin không được phép."}, status_code=403)
    return await call_next(request)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")


class AccountCreate(BaseModel):
    platform: str
    name: str = Field(min_length=1, max_length=120)
    external_id: str = ""
    settings: dict[str, Any]


class JobCreate(BaseModel):
    video_id: str
    account_ids: list[str] = Field(min_length=1)
    title: str = ""
    description: str = ""
    tags: str = ""
    scheduled_at: str | None = None
    publish_at: str | None = None
    video_filename: str = ""
    thumbnail_filename: str = ""


class BatchJobItem(BaseModel):
    video_id: str
    video_filename: str = ""
    thumbnail_filename: str = ""
    title: str = ""
    description: str = ""
    tags: str = ""


class BatchJobCreate(BaseModel):
    items: list[BatchJobItem] = Field(min_length=1, max_length=100)
    account_ids: list[str] = Field(min_length=1)
    mode: str = Field(default="later")
    start_at: str | None = None
    interval_minutes: int = Field(default=60, ge=0, le=43200)


class YouTubeOAuthStart(BaseModel):
    client_id: str = Field(default="", max_length=200)
    client_secret: str = Field(default="", max_length=500)
    client_type: str = Field(default="", max_length=20)
    privacy_status: str = Field(default="", max_length=20)
    login_hint: str = Field(default="", max_length=254)


class FacebookOAuthStart(BaseModel):
    app_id: str = Field(default="", max_length=200)
    app_secret: str = Field(default="", max_length=500)
    api_version: str = Field(default="", max_length=20)


class FacebookPageConnect(BaseModel):
    page_ids: list[str] = Field(min_length=1)


class AccountSettingsUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    language: str | None = None
    privacy_status: str | None = None
    category_id: str | None = None
    notify_subscribers: bool | None = None
    api_version: str | None = None
    auto_enabled: bool | None = None
    auto_interval_minutes: int | None = Field(default=None, ge=1, le=43200)
    auto_mode: str | None = None


class AutoLoopChannelConfig(BaseModel):
    account_id: str
    auto_enabled: bool
    auto_interval_minutes: int = Field(default=10, ge=1, le=43200)
    auto_mode: str = ""


class AutoLoopUpdate(BaseModel):
    enabled: bool | None = None
    sleep_minutes: int | None = Field(default=None, ge=1, le=10080)
    channels: list[AutoLoopChannelConfig] | None = None


class VideoFolderCreate(BaseModel):
    path: str = Field(min_length=1, max_length=1000)


class AccountFolderUpdate(BaseModel):
    path: str = Field(default="", max_length=1000)
    folder_name: str = Field(default="", max_length=160)


def _parse_schedule(value: str | None) -> str:
    if not value:
        return db.utc_now()
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    except ValueError as exc:
        raise HTTPException(400, "Thời gian lên lịch không hợp lệ.") from exc


def _parse_publish_at(value: str | None) -> str:
    if not value or not value.strip():
        return ""
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.astimezone()
        dt_utc = dt.astimezone(timezone.utc)
    except ValueError as exc:
        raise HTTPException(400, "Thời gian hẹn công khai trên YouTube không hợp lệ.") from exc
    if dt_utc <= datetime.now(timezone.utc):
        raise HTTPException(400, "Thời gian hẹn công khai trên YouTube phải ở tương lai.")
    return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_settings(platform: str, secret_enc: str) -> dict:
    try:
        settings = decrypt_json(secret_enc)
    except Exception:
        return {}
    if platform == "youtube":
        keys = ("privacy_status", "category_id", "notify_subscribers", "client_type")
    elif platform == "facebook":
        keys = ("api_version",)
    elif platform == "tiktok":
        keys = ("mode",)
    else:
        keys = ()
    return {key: settings[key] for key in keys if key in settings}


def _safe_channel_folder_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', " ", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or "channel"


def _folder_match_key(name: str) -> str:
    return re.sub(r"[^0-9a-zà-ỹ]+", "", (name or "").lower())


def _is_managed_channel_folder(path: Path) -> bool:
    try:
        root = CHANNELS_VIDEO_ROOT.expanduser().resolve()
        resolved = path.expanduser().resolve()
        return resolved != root and resolved.is_relative_to(root)
    except OSError:
        return False


PLATFORM_FOLDER_PREFIX = {
    "youtube": "YT",
    "facebook": "FB",
    "tiktok": "TT",
}


def _channel_default_folder_name(channel_name: str, platform: str = "") -> str:
    safe_name = _safe_channel_folder_name(channel_name)
    prefix = PLATFORM_FOLDER_PREFIX.get((platform or "").lower(), "")
    if not prefix:
        return safe_name
    if re.match(rf"^{prefix}\b", safe_name, re.IGNORECASE):
        return safe_name
    return f"{prefix} {safe_name}"


def _find_or_create_channel_folder(channel_name: str, existing_folder: str = "", platform: str = "") -> Path:
    root = CHANNELS_VIDEO_ROOT.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    if existing_folder:
        existing_path = Path(existing_folder).expanduser().resolve()
        if existing_path.is_dir():
            return existing_path

    prefixed_name = _channel_default_folder_name(channel_name, platform)
    candidate_keys = [k for k in (_folder_match_key(prefixed_name), _folder_match_key(channel_name)) if k]
    for target_key in candidate_keys:
        try:
            for entry in sorted(root.iterdir(), key=lambda p: natural_sort_key(p.name)):
                if entry.is_dir() and not entry.name.startswith("."):
                    if _folder_match_key(entry.name) == target_key:
                        return entry.resolve()
        except OSError:
            pass

    folder_path = root / prefixed_name
    folder_path.mkdir(parents=True, exist_ok=True)
    return folder_path.resolve()


def _ensure_video_folder_registered(folder_path: Path) -> str:
    resolved = folder_path.expanduser().resolve()
    path_str = str(resolved)
    now = db.utc_now()
    folder_id = ""
    with db.connect() as conn:
        existing = conn.execute("SELECT id FROM video_folders WHERE path=?", (path_str,)).fetchone()
        if existing:
            folder_id = existing["id"]
        else:
            # Reuse parent folder record if already registered to avoid duplicate scans
            for row in conn.execute("SELECT id, path FROM video_folders").fetchall():
                try:
                    existing_p = Path(row["path"]).resolve()
                except OSError:
                    continue
                if resolved.is_relative_to(existing_p):
                    folder_id = row["id"]
                    break
            if not folder_id:
                folder_id = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO video_folders(id, path, last_scanned_at, created_at) VALUES(?, ?, '', ?)",
                    (folder_id, path_str, now),
                )
    if resolved.is_dir():
        try:
            _sync_video_folder(folder_id, Path(path_str) if folder_id else resolved)
        except Exception:
            log.warning("Could not sync channel folder %s", resolved)
    return folder_id


def _infer_channel_language(name: str) -> str:
    tokens = set(re.findall(r"[a-z]+", (name or "").lower()))
    if "vn" in tokens or "vi" in tokens:
        return "vi"
    if "en" in tokens:
        return "en"
    return ""


def _account_public(row, settings: dict | None = None) -> dict:
    folder_str = row["folder_path"] if "folder_path" in row.keys() else ""
    folder_p = Path(folder_str) if folder_str else None
    return {
        "id": row["id"],
        "platform": row["platform"],
        "name": row["name"],
        "external_id": row["external_id"],
        "google_sub": row["google_sub"],
        "google_email": row["google_email"],
        "folder_path": folder_str,
        "folder_exists": bool(folder_p and folder_p.is_dir()),
        "folder_deletable": bool(folder_p and _is_managed_channel_folder(folder_p)),
        "language": row["language"] if "language" in row.keys() else "",
        "auto_enabled": bool(row["auto_enabled"]) if "auto_enabled" in row.keys() else True,
        "auto_interval_minutes": int(row["auto_interval_minutes"]) if "auto_interval_minutes" in row.keys() and row["auto_interval_minutes"] else 10,
        "auto_mode": (row["auto_mode"] if "auto_mode" in row.keys() else "") or ("youtube" if row["platform"] == "youtube" else "later"),
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        "has_credentials": bool(row["secret_enc"]),
        "settings": settings if settings is not None else _safe_settings(row["platform"], row["secret_enc"]),
    }


def _job_dict(conn, job_row) -> dict:
    targets = conn.execute(
        """
        SELECT jt.*, a.name AS account_name, a.enabled AS account_enabled
        FROM job_targets jt JOIN accounts a ON a.id=jt.account_id
        WHERE jt.job_id=? ORDER BY jt.created_at
        """,
        (job_row["id"],),
    ).fetchall()
    video = conn.execute("SELECT filename FROM videos WHERE id=?", (job_row["video_id"],)).fetchone()
    selected_path = job_row["selected_video_path"] if "selected_video_path" in job_row.keys() else ""
    display_filename = Path(selected_path).name if selected_path else (video["filename"] if video else "(video đã xóa)")
    return {
        "id": job_row["id"],
        "video_id": job_row["video_id"],
        "filename": display_filename,
        "title": job_row["title"],
        "description": job_row["description"],
        "tags": job_row["tags"] if "tags" in job_row.keys() else "",
        "scheduled_at": job_row["scheduled_at"],
        "publish_at": job_row["publish_at"] if "publish_at" in job_row.keys() else "",
        "status": job_row["status"],
        "created_at": job_row["created_at"],
        "targets": [
            {
                "id": t["id"], "account_id": t["account_id"],
                "account_name": t["account_name"], "account_enabled": bool(t["account_enabled"]),
                "platform": t["platform"], "status": t["status"],
                "external_id": t["external_id"], "result_url": t["result_url"], "error": t["error"],
            } for t in targets
        ],
    }


@app.get("/", response_class=HTMLResponse)
def home(request: Request, state: str | None = None, code: str | None = None, error: str | None = None):
    if state and (code or error):
        return _complete_youtube_oauth(request, state, code, error, youtube_oauth.ORIGIN)
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/api/health")
async def health():
    return {"ok": True, "app": "Shorts Manager", "storage": str(APP_DIR), "local_only": True}


@app.get("/api/stats")
async def stats():
    with db.connect() as conn:
        videos = conn.execute("SELECT COUNT(*) AS n FROM videos WHERE archived=0").fetchone()["n"]
        accounts = conn.execute("SELECT COUNT(*) AS n FROM accounts WHERE enabled=1").fetchone()["n"]
        completed = conn.execute("SELECT COUNT(*) AS n FROM jobs WHERE status='completed'").fetchone()["n"]
        failed = conn.execute("SELECT COUNT(*) AS n FROM jobs WHERE status IN ('failed','partial')").fetchone()["n"]
        pending = conn.execute("SELECT COUNT(*) AS n FROM jobs WHERE status='pending'").fetchone()["n"]
    return {"videos": videos, "accounts": accounts, "completed": completed, "failed": failed, "pending": pending}


def _parse_video_files(row) -> list[dict]:
    raw = row["video_files_json"] if "video_files_json" in row.keys() else ""
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list) and parsed:
                return [item for item in parsed if isinstance(item, dict) and item.get("filename") and item.get("path")]
        except (ValueError, TypeError):
            pass
    return [{"filename": row["filename"], "path": row["path"], "size_bytes": row["size_bytes"]}]


def _parse_thumbnail_files(row) -> list[dict]:
    raw = row["thumbnail_files_json"] if "thumbnail_files_json" in row.keys() else ""
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list) and parsed:
                return [item for item in parsed if isinstance(item, dict) and item.get("filename") and item.get("path")]
        except (ValueError, TypeError):
            pass
    thumb_raw = row["thumbnail_path"] if "thumbnail_path" in row.keys() else ""
    if thumb_raw:
        p = Path(thumb_raw)
        if p.is_file():
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            return [{"filename": p.name, "path": str(p), "size_bytes": size}]
    return []


def _parse_title_options(row) -> list[str]:
    raw = row["title_options_json"] if "title_options_json" in row.keys() else ""
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item).strip()]
        except (ValueError, TypeError):
            pass
    title = (row["title"] or "").strip() if "title" in row.keys() else ""
    return [title] if title else []


def _video_public(row) -> dict:
    data = dict(row)
    thumb_raw = data.pop("thumbnail_path", "") or ""
    publish_md_raw = data.pop("publish_md_path", "") or ""
    data.pop("video_files_json", None)
    data.pop("title_options_json", None)
    data.pop("thumbnail_files_json", None)
    files = _parse_video_files(row)
    thumbs = _parse_thumbnail_files(row)
    data["path"] = None
    data["has_thumbnail"] = bool((thumb_raw and Path(thumb_raw).is_file()) or thumbs)
    data["has_publish_md"] = bool(publish_md_raw and Path(publish_md_raw).is_file())
    data["video_files"] = [
        {"filename": f["filename"], "size_bytes": int(f.get("size_bytes") or 0)}
        for f in files
    ]
    data["title_options"] = _parse_title_options(row)
    data["thumbnail_files"] = [
        {"filename": t["filename"], "size_bytes": int(t.get("size_bytes") or 0)}
        for t in thumbs
        if Path(t["path"]).is_file()
    ]
    return data


def _folder_public(conn, row) -> dict:
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM videos WHERE source_folder_id=? AND archived=0",
        (row["id"],),
    ).fetchone()["n"]
    linked = conn.execute(
        "SELECT id, name, platform FROM accounts WHERE enabled=1 AND folder_path=? ORDER BY created_at",
        (row["path"],),
    ).fetchall()
    return {
        "id": row["id"],
        "path": row["path"],
        "last_scanned_at": row["last_scanned_at"],
        "created_at": row["created_at"],
        "video_count": count,
        "exists": Path(row["path"]).is_dir(),
        "linked_accounts": [
            {"id": a["id"], "name": a["name"], "platform": a["platform"]}
            for a in linked
        ],
    }


def _sync_video_folder(folder_id: str, folder_path: Path) -> dict[str, int]:
    scanned = scan_video_folder(folder_path)
    now = db.utc_now()
    added = 0
    updated = 0
    removed = 0
    seen_paths: set[str] = set()

    with db.connect() as conn:
        for item in scanned:
            try:
                size = item.video_path.stat().st_size
            except OSError:
                continue
            if size <= 0:
                continue
            path_str = str(item.video_path)
            seen_paths.add(path_str)
            thumb_str = str(item.thumbnail_path) if item.thumbnail_path else ""
            publish_md_str = str(item.publish_md_path) if item.publish_md_path else ""
            folder_str = str(item.folder_path)
            files_list = []
            for vf in (item.video_files or (item.video_path,)):
                try:
                    vf_size = vf.stat().st_size
                except OSError:
                    continue
                if vf_size > 0:
                    files_list.append({"filename": vf.name, "path": str(vf), "size_bytes": vf_size})
            video_files_json = json.dumps(files_list, ensure_ascii=False)
            title_options_json = json.dumps(list(item.title_options or ()), ensure_ascii=False)
            thumbs_list = []
            for tf in (item.thumbnail_files or ()):
                try:
                    tf_size = tf.stat().st_size
                except OSError:
                    continue
                if tf_size > 0:
                    thumbs_list.append({"filename": tf.name, "path": str(tf), "size_bytes": tf_size})
            thumbnail_files_json = json.dumps(thumbs_list, ensure_ascii=False)

            existing = conn.execute(
                "SELECT id, size_bytes, duration, width, height FROM videos WHERE path=?",
                (path_str,),
            ).fetchone()
            if existing:
                if existing["size_bytes"] != size or existing["duration"] is None:
                    meta = probe_video(item.video_path)
                    duration, width, height = meta["duration"], meta["width"], meta["height"]
                else:
                    duration, width, height = existing["duration"], existing["width"], existing["height"]
                conn.execute(
                    """UPDATE videos
                       SET filename=?, size_bytes=?, duration=?, width=?, height=?,
                           title=?, description=?, tags=?,
                           thumbnail_path=?, publish_md_path=?, source_folder_id=?, folder_path=?,
                           video_files_json=?, title_options_json=?, thumbnail_files_json=?, language=?, archived=0
                       WHERE id=?""",
                    (
                        item.video_path.name, size, duration, width, height,
                        item.title, item.description, item.tags,
                        thumb_str, publish_md_str, folder_id, folder_str,
                        video_files_json, title_options_json, thumbnail_files_json, item.language,
                        existing["id"],
                    ),
                )
                updated += 1
            else:
                meta = probe_video(item.video_path)
                conn.execute(
                    """INSERT INTO videos(
                           id,filename,path,size_bytes,duration,width,height,
                           title,description,tags,
                           thumbnail_path,publish_md_path,source_folder_id,folder_path,
                           video_files_json,title_options_json,thumbnail_files_json,language,created_at
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        str(uuid.uuid4()), item.video_path.name, path_str, size,
                        meta["duration"], meta["width"], meta["height"],
                        item.title, item.description, item.tags,
                        thumb_str, publish_md_str, folder_id, folder_str,
                        video_files_json, title_options_json, thumbnail_files_json, item.language, now,
                    ),
                )
                added += 1

        # Clean up videos from this folder whose files no longer exist
        old_rows = conn.execute(
            "SELECT id, path FROM videos WHERE source_folder_id=? AND archived=0",
            (folder_id,),
        ).fetchall()
        for old in old_rows:
            if old["path"] in seen_paths and Path(old["path"]).is_file():
                continue
            has_job = conn.execute(
                "SELECT 1 FROM jobs WHERE video_id=? LIMIT 1",
                (old["id"],),
            ).fetchone()
            if has_job:
                conn.execute("UPDATE videos SET archived=1 WHERE id=?", (old["id"],))
            else:
                conn.execute("DELETE FROM videos WHERE id=?", (old["id"],))
            removed += 1

        conn.execute(
            "UPDATE video_folders SET last_scanned_at=? WHERE id=?",
            (now, folder_id),
        )

    return {"added": added, "updated": updated, "removed": removed, "total": len(seen_paths)}


def _is_internal_upload_file(path: Path) -> bool:
    try:
        return path.expanduser().resolve().is_relative_to(VIDEO_DIR.expanduser().resolve())
    except OSError:
        return False


def _remove_or_archive_video(conn, row, *, delete_internal_file: bool = True) -> str:
    video_id = row["id"]
    active_job = conn.execute(
        "SELECT 1 FROM jobs WHERE video_id=? AND status IN ('pending','running','processing') LIMIT 1",
        (video_id,),
    ).fetchone()
    if active_job:
        raise HTTPException(409, "Video đang có lịch đăng chờ hoặc đang chạy. Hãy hủy lịch trước khi xóa.")

    if delete_internal_file and row["path"]:
        file_p = Path(row["path"])
        if _is_internal_upload_file(file_p) and file_p.is_file():
            try:
                file_p.unlink(missing_ok=True)
            except OSError:
                pass

    has_job = conn.execute("SELECT 1 FROM jobs WHERE video_id=? LIMIT 1", (video_id,)).fetchone()
    if has_job:
        conn.execute("UPDATE videos SET archived=1, source_folder_id='' WHERE id=?", (video_id,))
        return "archived"
    conn.execute("DELETE FROM videos WHERE id=?", (video_id,))
    return "deleted"


@app.get("/api/videos")
async def list_videos():
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM videos WHERE archived=0 ORDER BY created_at DESC").fetchall()
    videos = [_video_public(row) for row in rows]
    videos.sort(
        key=lambda v: (
            0 if v.get("folder_path") else 1,
            natural_sort_key(v.get("folder_path") or ""),
            natural_sort_key(v.get("filename") or ""),
        )
    )
    return videos


@app.delete("/api/videos/{video_id}")
async def delete_video(video_id: str):
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM videos WHERE id=? AND archived=0", (video_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Không tìm thấy video.")
        action = _remove_or_archive_video(conn, row, delete_internal_file=True)
    return {"ok": True, "action": action}


@app.post("/api/videos/cleanup")
def cleanup_missing_videos():
    """Verify every active video still exists on disk; remove/archive missing ones."""
    removed = 0
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM videos WHERE archived=0").fetchall()
        for row in rows:
            files = _parse_video_files(row)
            existing_files = [f for f in files if f.get("path") and Path(f["path"]).is_file()]
            primary_exists = bool(row["path"] and Path(row["path"]).is_file())
            if primary_exists:
                if len(existing_files) != len(files) and existing_files:
                    conn.execute(
                        "UPDATE videos SET video_files_json=? WHERE id=?",
                        (json.dumps(existing_files, ensure_ascii=False), row["id"]),
                    )
                continue
            if existing_files:
                new_primary = existing_files[0]
                conn.execute(
                    "UPDATE videos SET filename=?, path=?, size_bytes=?, video_files_json=? WHERE id=?",
                    (
                        new_primary["filename"],
                        new_primary["path"],
                        int(new_primary.get("size_bytes") or 0),
                        json.dumps(existing_files, ensure_ascii=False),
                        row["id"],
                    ),
                )
                continue
            # No video file exists on disk anymore
            active_job = conn.execute(
                "SELECT 1 FROM jobs WHERE video_id=? AND status IN ('pending','running','processing') LIMIT 1",
                (row["id"],),
            ).fetchone()
            if active_job:
                continue
            has_job = conn.execute("SELECT 1 FROM jobs WHERE video_id=? LIMIT 1", (row["id"],)).fetchone()
            if has_job:
                conn.execute("UPDATE videos SET archived=1, source_folder_id='' WHERE id=?", (row["id"],))
            else:
                conn.execute("DELETE FROM videos WHERE id=?", (row["id"],))
            removed += 1
    return {"ok": True, "removed": removed}


@app.post("/api/videos")
async def upload_video(
    file: UploadFile = File(...),
    title: str = Form(""),
    description: str = Form(""),
    tags: str = Form(""),
):
    filename = Path(file.filename or "video.mp4").name
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, "Chỉ hỗ trợ video MP4, MOV, M4V hoặc WEBM.")
    video_id = str(uuid.uuid4())
    target_path = VIDEO_DIR / f"{video_id}{suffix}"
    size = 0
    try:
        with target_path.open("wb") as dest:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, f"File vượt quá giới hạn {MAX_UPLOAD_BYTES // (1024**3)} GB.")
                dest.write(chunk)
        if size == 0:
            raise HTTPException(400, "File video rỗng.")
        metadata = probe_video(target_path)
        now = db.utc_now()
        with db.connect() as conn:
            conn.execute(
                """INSERT INTO videos(id,filename,path,size_bytes,duration,width,height,title,description,tags,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (video_id, filename, str(target_path), size, metadata["duration"], metadata["width"], metadata["height"],
                 title.strip(), description.strip(), tags.strip(), now),
            )
        return {"id": video_id, "filename": filename, "size_bytes": size, **metadata}
    except Exception:
        target_path.unlink(missing_ok=True)
        raise
    finally:
        await file.close()


@app.get("/api/videos/{video_id}/file")
async def video_file(video_id: str):
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()
    if not row or not Path(row["path"]).exists():
        raise HTTPException(404, "Không tìm thấy video.")
    return FileResponse(row["path"], filename=row["filename"])


@app.get("/api/videos/{video_id}/thumbnail")
async def video_thumbnail(video_id: str, filename: str | None = None):
    with db.connect() as conn:
        row = conn.execute(
            "SELECT thumbnail_path, thumbnail_files_json FROM videos WHERE id=?",
            (video_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Video chưa có ảnh thumbnail.")
    if filename:
        thumbs = _parse_thumbnail_files(row)
        matched = next((t for t in thumbs if t["filename"] == filename), None)
        if not matched or not Path(matched["path"]).is_file():
            raise HTTPException(404, "Không tìm thấy file ảnh thumbnail đã chọn.")
        return FileResponse(matched["path"])
    if not row["thumbnail_path"]:
        raise HTTPException(404, "Video chưa có ảnh thumbnail.")
    thumb_path = Path(row["thumbnail_path"])
    if not thumb_path.is_file():
        raise HTTPException(404, "Không tìm thấy file ảnh thumbnail.")
    return FileResponse(thumb_path)


@app.get("/api/video-folders")
async def list_video_folders():
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM video_folders ORDER BY created_at DESC").fetchall()
        folders = [_folder_public(conn, row) for row in rows]
    folders.sort(key=lambda f: natural_sort_key(f["path"]))
    return folders


@app.post("/api/video-folders/browse")
def browse_video_folder():
    if sys.platform != "darwin":
        raise HTTPException(400, "Chọn thư mục trực tiếp chỉ hỗ trợ trên macOS; hãy dán đường dẫn thư mục.")
    try:
        result = subprocess.run(
            ["osascript", "-e", 'POSIX path of (choose folder with prompt "Chọn thư mục chứa video")'],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(408, "Hết thời gian chờ chọn thư mục.") from exc
    except OSError as exc:
        raise HTTPException(500, f"Không mở được hộp thoại chọn thư mục: {exc}") from exc

    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        if "-128" in stderr or "canceled" in stderr.lower():
            return {"path": "", "cancelled": True}
        raise HTTPException(400, f"Không thể mở hộp thoại chọn thư mục: {stderr or 'lỗi không xác định'}")
    selected = (result.stdout or "").strip().rstrip("/") or "/"
    return {"path": selected, "cancelled": False}


@app.post("/api/video-folders")
def add_video_folder(payload: VideoFolderCreate):
    raw_path = payload.path.strip()
    if not raw_path:
        raise HTTPException(400, "Hãy nhập đường dẫn thư mục chứa video.")
    resolved = Path(raw_path).expanduser().resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise HTTPException(400, f"Thư mục không tồn tại hoặc không hợp lệ: {raw_path}")

    path_str = str(resolved)
    now = db.utc_now()
    with db.connect() as conn:
        existing_rows = conn.execute("SELECT id, path FROM video_folders").fetchall()
        folder_id = None
        for row in existing_rows:
            existing_path = Path(row["path"]).resolve()
            if existing_path == resolved:
                folder_id = row["id"]
                break
            if resolved.is_relative_to(existing_path):
                raise HTTPException(
                    400,
                    f"Thư mục này đã nằm trong thư mục đã liên kết ({row['path']}). Hãy bấm Quét lại thay vì thêm trùng.",
                )
            if existing_path.is_relative_to(resolved):
                raise HTTPException(
                    400,
                    f"Thư mục này chứa thư mục con đã liên kết ({row['path']}). Hãy gỡ thư mục con trước để tránh quét trùng.",
                )

        if not folder_id:
            folder_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO video_folders(id, path, last_scanned_at, created_at) VALUES(?, ?, '', ?)",
                (folder_id, path_str, now),
            )

    try:
        scan_stats = _sync_video_folder(folder_id, resolved)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    with db.connect() as conn:
        row = conn.execute("SELECT * FROM video_folders WHERE id=?", (folder_id,)).fetchone()
        return {"folder": _folder_public(conn, row), "scan": scan_stats}


@app.post("/api/video-folders/{folder_id}/scan")
def rescan_video_folder(folder_id: str):
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM video_folders WHERE id=?", (folder_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Không tìm thấy thư mục video.")
    folder_path = Path(row["path"])
    if not folder_path.exists() or not folder_path.is_dir():
        raise HTTPException(400, f"Thư mục không còn tồn tại trên máy: {row['path']}")
    scan_stats = _sync_video_folder(folder_id, folder_path)
    with db.connect() as conn:
        updated_row = conn.execute("SELECT * FROM video_folders WHERE id=?", (folder_id,)).fetchone()
        return {"folder": _folder_public(conn, updated_row), "scan": scan_stats}


@app.delete("/api/video-folders/{folder_id}")
async def remove_video_folder(folder_id: str):
    with db.connect() as conn:
        existing = conn.execute("SELECT id FROM video_folders WHERE id=?", (folder_id,)).fetchone()
        if not existing:
            raise HTTPException(404, "Không tìm thấy thư mục video.")
        video_rows = conn.execute(
            "SELECT id FROM videos WHERE source_folder_id=?",
            (folder_id,),
        ).fetchall()
        for v in video_rows:
            has_job = conn.execute("SELECT 1 FROM jobs WHERE video_id=? LIMIT 1", (v["id"],)).fetchone()
            if has_job:
                conn.execute("UPDATE videos SET archived=1, source_folder_id='' WHERE id=?", (v["id"],))
            else:
                conn.execute("DELETE FROM videos WHERE id=?", (v["id"],))
        conn.execute("DELETE FROM video_folders WHERE id=?", (folder_id,))
    return {"ok": True}


@app.get("/api/accounts")
async def list_accounts():
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM accounts WHERE enabled=1 ORDER BY created_at DESC").fetchall()
    return [
        _account_public(row, _safe_settings(row["platform"], row["secret_enc"]))
        for row in rows
    ]


@app.post("/api/accounts")
async def create_account(payload: AccountCreate):
    platform = payload.platform.lower().strip()
    if platform not in CONNECTOR_MAP:
        raise HTTPException(400, "Nền tảng không được hỗ trợ.")
    settings = payload.settings or {}
    required = {
        "youtube": ("client_id", "client_secret", "refresh_token"),
        "tiktok": ("access_token", "open_id"),
        "facebook": ("page_id", "page_access_token"),
    }[platform]
    missing = [key for key in required if not str(settings.get(key, "")).strip()]
    if missing:
        raise HTTPException(400, "Thiếu trường bắt buộc: " + ", ".join(missing))
    if platform == "tiktok":
        settings["mode"] = "draft_upload"
    if platform == "facebook":
        settings.setdefault("api_version", DEFAULT_META_VERSION)
    return _save_account(platform, payload.name.strip(), payload.external_id.strip(), settings)


def _save_account(
    platform: str,
    name: str,
    external_id: str,
    settings: dict,
    *,
    reconnect: bool = False,
    google_sub: str = "",
    google_email: str = "",
) -> dict:
    account_id = str(uuid.uuid4())
    now = db.utc_now()
    try:
        encrypted = encrypt_json(settings)
    except Exception as exc:
        raise HTTPException(500, "Không thể mã hóa thông tin tài khoản.") from exc
    with db.connect() as conn:
        existing = None
        if reconnect:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id, name, google_sub, google_email, folder_path, language FROM accounts "
                "WHERE platform=? AND external_id=? ORDER BY enabled DESC, created_at DESC LIMIT 1",
                (platform, external_id),
            ).fetchone()
        existing_folder = existing["folder_path"] if existing else ""
        display_name = (existing["name"] if existing and existing["name"].strip() else name).strip()
        lang = (existing["language"] if existing and existing["language"].strip() else _infer_channel_language(display_name))
        channel_folder = _find_or_create_channel_folder(display_name, existing_folder=existing_folder, platform=platform)
        folder_str = str(channel_folder)
        if existing:
            account_id = existing["id"]
            conn.execute(
                "UPDATE accounts SET name=?, secret_enc=?, enabled=1, google_sub=?, google_email=?, folder_path=?, language=? WHERE id=?",
                (
                    display_name,
                    encrypted,
                    google_sub or existing["google_sub"],
                    google_email or existing["google_email"],
                    folder_str,
                    lang,
                    account_id,
                ),
            )
        else:
            conn.execute(
                "INSERT INTO accounts(id,platform,name,external_id,google_sub,google_email,folder_path,language,secret_enc,enabled,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,1,?)",
                (account_id, platform, name, external_id, google_sub, google_email, folder_str, lang, encrypted, now),
            )
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    _ensure_video_folder_registered(channel_folder)
    return _account_public(row)


def _client_type_for(config: youtube_oauth.ClientConfig) -> str:
    return "desktop" if config.redirect_uri == youtube_oauth.ORIGIN else "web"


def _youtube_client_config(payload: YouTubeOAuthStart | None) -> youtube_oauth.ClientConfig:
    payload = payload or YouTubeOAuthStart()
    client_id = payload.client_id.strip()
    client_secret = payload.client_secret.strip()
    if bool(client_id) != bool(client_secret):
        raise HTTPException(
            400,
            "Hãy nhập cả YouTube Client ID và Client Secret, hoặc để trống cả hai để dùng cấu hình đã lưu.",
        )

    if client_id and client_secret:
        kind = payload.client_type.strip().lower() or "desktop"
        privacy = payload.privacy_status.strip().lower() or "private"
        if kind not in {"desktop", "web"}:
            raise HTTPException(400, "Loại OAuth client phải là desktop hoặc web.")
        if privacy not in {"private", "unlisted", "public"}:
            raise HTTPException(400, "Quyền riêng tư phải là private, unlisted hoặc public.")
        redirect_uri = youtube_oauth.ORIGIN if kind == "desktop" else youtube_oauth.REDIRECT_URI
        return youtube_oauth.ClientConfig(client_id, client_secret, redirect_uri, privacy)

    try:
        return youtube_oauth.load_client_config()
    except ValueError:
        pass

    with db.connect() as conn:
        rows = conn.execute(
            "SELECT secret_enc FROM accounts WHERE platform='youtube' AND enabled=1 "
            "ORDER BY created_at DESC"
        ).fetchall()
    for row in rows:
        try:
            settings = decrypt_json(row["secret_enc"])
        except Exception:
            continue
        stored_id = str(settings.get("client_id", "")).strip()
        stored_secret = str(settings.get("client_secret", "")).strip()
        if not stored_id or not stored_secret:
            continue
        kind = str(settings.get("client_type", "desktop")).lower()
        if kind not in {"desktop", "web"}:
            kind = "desktop"
        privacy = str(settings.get("privacy_status", "private")).lower()
        if privacy not in {"private", "unlisted", "public"}:
            privacy = "private"
        redirect_uri = youtube_oauth.ORIGIN if kind == "desktop" else youtube_oauth.REDIRECT_URI
        return youtube_oauth.ClientConfig(stored_id, stored_secret, redirect_uri, privacy)

    raise HTTPException(
        400,
        "Chưa có cấu hình YouTube OAuth. Hãy nhập Client ID và Client Secret, "
        "hoặc điền YOUTUBE_CLIENT_ID và YOUTUBE_CLIENT_SECRET trong file .env.",
    )


@app.post(f"{youtube_oauth.ROUTE_PREFIX}/start")
def start_youtube_oauth(request: Request, payload: YouTubeOAuthStart | None = None):
    origin = f"{request.url.scheme}://{request.url.netloc}"
    if origin != youtube_oauth.ORIGIN:
        raise HTTPException(400, f"Hãy mở Shorts Manager tại {youtube_oauth.ORIGIN} để kết nối Google.")

    config = _youtube_client_config(payload)
    login_hint = (payload.login_hint if payload else "").strip()
    if login_hint and (len(login_hint) > 254 or "@" not in login_hint or any(c.isspace() for c in login_hint)):
        raise HTTPException(400, "Email gợi ý đăng nhập Google không hợp lệ.")

    if youtube_oauth.detect_redirect_uri_error(config):
        if config.redirect_uri == youtube_oauth.ORIGIN:
            fix = (
                "Client ID này không phải loại Desktop app (hoặc chưa được cấu hình đúng). "
                "Nếu bạn đã tạo Web application, hãy chọn 'Web application' trong mục "
                "Loại OAuth client và thêm chính xác "
                f"{youtube_oauth.REDIRECT_URI} vào Authorized redirect URIs. "
                "Nếu muốn dùng Desktop app, hãy tạo OAuth client loại Desktop app và dán lại Client ID/Secret."
            )
        else:
            fix = (
                "Hãy thêm chính xác URI này vào Authorized redirect URIs của "
                "Web application trong Google Cloud Console (đợi vài phút sau khi lưu), "
                "hoặc tạo OAuth client loại Desktop app."
            )
        raise HTTPException(
            400,
            f"Google từ chối redirect URI {config.redirect_uri} (redirect_uri_mismatch). {fix}",
        )

    state, url = youtube_oauth.start_connection(
        config, request.cookies.get(youtube_oauth.STATE_COOKIE), login_hint=login_hint,
    )
    response = JSONResponse({"authorization_url": url}, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        youtube_oauth.STATE_COOKIE, state, max_age=youtube_oauth.FLOW_TTL,
        path="/", httponly=True, samesite="lax",
    )
    return response


def _youtube_oauth_return(status: str, clear_state: bool = False) -> RedirectResponse:
    response = RedirectResponse(
        f"/?youtube_oauth={status}#accounts", status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
    if clear_state:
        response.delete_cookie(
            youtube_oauth.STATE_COOKIE, path="/", httponly=True, samesite="lax",
        )
    return response


@app.get(youtube_oauth.CALLBACK_PATH)
def finish_youtube_oauth(
    request: Request, state: str | None = None, code: str | None = None, error: str | None = None,
):
    return _complete_youtube_oauth(request, state, code, error, youtube_oauth.REDIRECT_URI)


def _complete_youtube_oauth(
    request: Request, state: str | None, code: str | None, error: str | None, redirect_uri: str,
):
    flow = youtube_oauth.consume_connection(state, request.cookies.get(youtube_oauth.STATE_COOKIE), redirect_uri)
    if flow is None:
        return _youtube_oauth_return("expired")
    if error or not code:
        return _youtube_oauth_return("denied", clear_state=True)

    try:
        token, access_token, identity = youtube_oauth.exchange_code(flow, code)
    except youtube_oauth.ExchangeError as exc:
        return _youtube_oauth_return(str(exc), clear_state=True)

    try:
        channels = list_youtube_channels(access_token)
    except ConnectorError:
        return _youtube_oauth_return("channels_failed", clear_state=True)
    if not channels:
        return _youtube_oauth_return("no_channels", clear_state=True)
    if len(channels) > 1:
        youtube_oauth.remember_channels(state, channels, identity)
        return _youtube_oauth_return("multiple_channels")

    channel = channels[0]
    try:
        _save_account("youtube", channel["name"], channel["id"], {
            "client_id": flow.client.client_id,
            "client_secret": flow.client.client_secret,
            "refresh_token": token,
            "privacy_status": flow.client.privacy_status,
            "client_type": _client_type_for(flow.client),
            "verify_channel": True,
        }, reconnect=True, google_sub=identity.get("sub", ""), google_email=identity.get("email", ""))
    except Exception:
        log.error("Could not save YouTube account after OAuth")
        return _youtube_oauth_return("save_failed", clear_state=True)
    return _youtube_oauth_return("connected", clear_state=True)


@app.post(f"{youtube_oauth.ROUTE_PREFIX}/channels")
def youtube_oauth_channels(request: Request):
    state = request.cookies.get(youtube_oauth.STATE_COOKIE)
    preview = youtube_oauth.take_channels(state)
    response = JSONResponse(preview, headers={"Cache-Control": "no-store"})
    if preview["channels"]:
        response.delete_cookie(youtube_oauth.STATE_COOKIE, path="/", httponly=True, samesite="lax")
    return response


def _facebook_client_config(payload: FacebookOAuthStart | None) -> facebook_oauth.ClientConfig:
    payload = payload or FacebookOAuthStart()
    app_id = payload.app_id.strip()
    app_secret = payload.app_secret.strip()
    if bool(app_id) != bool(app_secret):
        raise HTTPException(
            400,
            "Hãy nhập cả Facebook App ID và App Secret, hoặc để trống cả hai để dùng cấu hình đã lưu.",
        )

    if app_id and app_secret:
        api_version = facebook_oauth.normalize_api_version(payload.api_version)
        return facebook_oauth.ClientConfig(
            app_id=app_id,
            app_secret=app_secret,
            api_version=api_version,
            redirect_uri=facebook_oauth.active_redirect_uri(),
        )

    try:
        return facebook_oauth.load_client_config()
    except ValueError:
        pass

    with db.connect() as conn:
        rows = conn.execute(
            "SELECT secret_enc FROM accounts WHERE platform='facebook' AND enabled=1 ORDER BY created_at DESC"
        ).fetchall()
    for row in rows:
        try:
            settings = decrypt_json(row["secret_enc"])
        except Exception:
            continue
        stored_id = str(settings.get("app_id", "")).strip()
        stored_secret = str(settings.get("app_secret", "")).strip()
        if not stored_id or not stored_secret:
            continue
        api_version = facebook_oauth.normalize_api_version(str(settings.get("api_version", DEFAULT_META_VERSION)))
        return facebook_oauth.ClientConfig(
            app_id=stored_id,
            app_secret=stored_secret,
            api_version=api_version,
            redirect_uri=facebook_oauth.active_redirect_uri(),
        )

    raise HTTPException(
        400,
        "Chưa có cấu hình Facebook OAuth. Hãy nhập App ID và App Secret, "
        "hoặc điền FACEBOOK_APP_ID và FACEBOOK_APP_SECRET trong file .env.",
    )


def _facebook_oauth_return(status: str, clear_state: bool = False) -> RedirectResponse:
    response = RedirectResponse(
        f"/?facebook_oauth={status}#accounts",
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
    if clear_state:
        response.delete_cookie(
            facebook_oauth.STATE_COOKIE, path="/", httponly=True, samesite="lax",
        )
    return response


@app.post(f"{facebook_oauth.ROUTE_PREFIX}/start")
def start_facebook_oauth(request: Request, payload: FacebookOAuthStart | None = None):
    origin = f"{request.url.scheme}://{request.url.netloc}"
    if origin != facebook_oauth.ORIGIN:
        raise HTTPException(400, f"Hãy mở Shorts Manager tại {facebook_oauth.ORIGIN} để kết nối Facebook.")

    config = _facebook_client_config(payload)
    state, url = facebook_oauth.start_connection(config, request.cookies.get(facebook_oauth.STATE_COOKIE))
    response = JSONResponse({"authorization_url": url}, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        facebook_oauth.STATE_COOKIE,
        state,
        max_age=facebook_oauth.FLOW_TTL,
        path="/",
        httponly=True,
        samesite="lax",
    )
    return response


@app.get(facebook_oauth.CALLBACK_PATH)
def finish_facebook_oauth(
    request: Request,
    state: str | None = None,
    code: str | None = None,
    error: str | None = None,
):
    flow = facebook_oauth.consume_connection(state, request.cookies.get(facebook_oauth.STATE_COOKIE))
    if flow is None:
        return _facebook_oauth_return("expired")
    if error or not code:
        return _facebook_oauth_return("denied", clear_state=True)

    try:
        user_token = facebook_oauth.exchange_code(flow, code)
        pages = facebook_oauth.list_facebook_pages(user_token, flow.client.api_version)
    except facebook_oauth.ExchangeError as exc:
        return _facebook_oauth_return(str(exc), clear_state=True)

    if not pages:
        return _facebook_oauth_return("no_pages", clear_state=True)

    if len(pages) == 1:
        page = pages[0]
        try:
            _save_account(
                "facebook",
                page["name"],
                page["id"],
                {
                    "page_id": page["id"],
                    "page_access_token": page["access_token"],
                    "api_version": flow.client.api_version,
                    "app_id": flow.client.app_id,
                    "app_secret": flow.client.app_secret,
                },
                reconnect=True,
            )
        except Exception:
            log.error("Could not save Facebook Page after OAuth")
            return _facebook_oauth_return("save_failed", clear_state=True)
        return _facebook_oauth_return("connected", clear_state=True)

    user_name = facebook_oauth.fetch_user_name(user_token, flow.client.api_version)
    facebook_oauth.remember_pages(state, flow.client, pages, user_name=user_name)
    return _facebook_oauth_return("select_pages")


@app.post(f"{facebook_oauth.ROUTE_PREFIX}/pages")
def facebook_oauth_pages(request: Request):
    state = request.cookies.get(facebook_oauth.STATE_COOKIE)
    selection = facebook_oauth.peek_pages(state)
    if not selection:
        return JSONResponse({"user_name": "", "pages": []}, headers={"Cache-Control": "no-store"})
    public_pages = [
        {"id": p["id"], "name": p["name"], "can_publish": bool(p.get("can_publish", True))}
        for p in selection.pages
    ]
    return JSONResponse(
        {"user_name": selection.user_name, "pages": public_pages},
        headers={"Cache-Control": "no-store"},
    )


@app.post(f"{facebook_oauth.ROUTE_PREFIX}/connect")
def facebook_oauth_connect(request: Request, payload: FacebookPageConnect):
    state = request.cookies.get(facebook_oauth.STATE_COOKIE)
    selection = facebook_oauth.take_pages(state)
    if not selection:
        raise HTTPException(400, "Danh sách Facebook Page đã hết hạn. Hãy đăng nhập Facebook lại.")

    pages_by_id = {p["id"]: p for p in selection.pages}
    chosen_ids = list(dict.fromkeys(pid.strip() for pid in payload.page_ids if pid.strip()))
    missing = [pid for pid in chosen_ids if pid not in pages_by_id]
    if missing:
        raise HTTPException(400, "Có Facebook Page không hợp lệ trong danh sách đã chọn.")

    connected = []
    for pid in chosen_ids:
        page = pages_by_id[pid]
        account = _save_account(
            "facebook",
            page["name"],
            page["id"],
            {
                "page_id": page["id"],
                "page_access_token": page["access_token"],
                "api_version": selection.client.api_version,
                "app_id": selection.client.app_id,
                "app_secret": selection.client.app_secret,
            },
            reconnect=True,
        )
        connected.append(account)

    response = JSONResponse({"connected": connected}, headers={"Cache-Control": "no-store"})
    response.delete_cookie(
        facebook_oauth.STATE_COOKIE, path="/", httponly=True, samesite="lax",
    )
    return response


@app.post("/api/accounts/{account_id}/test")
async def test_account(account_id: str):
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=? AND enabled=1", (account_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Không tìm thấy tài khoản đang hoạt động.")
    try:
        settings = decrypt_json(row["secret_enc"])
        connector = CONNECTOR_MAP[row["platform"]]
        if row["platform"] == "tiktok":
            settings, refreshed = connector.refresh_if_needed(settings)
            if refreshed:
                with db.connect() as conn:
                    conn.execute("UPDATE accounts SET secret_enc=? WHERE id=?", (encrypt_json(settings), account_id))
        identity = connector.test(row["external_id"], settings)
        return {"ok": True, "identity": identity, "remote_verified": row["platform"] != "tiktok"}
    except ConnectorError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        log.exception("Account test failed")
        raise HTTPException(400, f"Kiểm tra tài khoản thất bại: {exc}") from exc


@app.delete("/api/accounts/{account_id}")
async def disable_account(account_id: str, delete_folder: bool = False):
    folder_to_delete: Path | None = None
    folder_deleted = False
    folder_kept_reason = ""

    with db.connect() as conn:
        row = conn.execute("SELECT id, folder_path FROM accounts WHERE id=?", (account_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Không tìm thấy tài khoản.")
        conn.execute("UPDATE accounts SET enabled=0 WHERE id=?", (account_id,))
        folder_str = (row["folder_path"] or "").strip()
        if delete_folder and folder_str:
            others = conn.execute(
                "SELECT COUNT(*) AS n FROM accounts WHERE enabled=1 AND folder_path=?",
                (folder_str,),
            ).fetchone()["n"]
            candidate = Path(folder_str).expanduser().resolve()
            if others > 0:
                folder_kept_reason = "Thư mục vẫn đang được kênh khác sử dụng nên được giữ lại."
            elif not _is_managed_channel_folder(candidate):
                folder_kept_reason = "Thư mục nằm ngoài thư mục videos/ của ứng dụng nên không tự xóa."
            elif candidate.is_dir():
                folder_to_delete = candidate

    if folder_to_delete is not None:
        try:
            shutil.rmtree(folder_to_delete)
            folder_deleted = True
        except OSError as exc:
            raise HTTPException(500, f"Đã ngắt kết nối kênh nhưng không thể xóa thư mục: {exc}") from exc

        path_str = str(folder_to_delete)
        with db.connect() as conn:
            vf = conn.execute("SELECT id FROM video_folders WHERE path=?", (path_str,)).fetchone()
            if vf:
                video_rows = conn.execute(
                    "SELECT id FROM videos WHERE source_folder_id=?",
                    (vf["id"],),
                ).fetchall()
                for v in video_rows:
                    has_job = conn.execute("SELECT 1 FROM jobs WHERE video_id=? LIMIT 1", (v["id"],)).fetchone()
                    if has_job:
                        conn.execute("UPDATE videos SET archived=1, source_folder_id='' WHERE id=?", (v["id"],))
                    else:
                        conn.execute("DELETE FROM videos WHERE id=?", (v["id"],))
                conn.execute("DELETE FROM video_folders WHERE id=?", (vf["id"],))

    return {
        "ok": True,
        "folder_deleted": folder_deleted,
        "folder_kept_reason": folder_kept_reason,
    }


@app.get("/api/channel-folders")
async def list_channel_folders():
    root = CHANNELS_VIDEO_ROOT.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    folders = []
    with db.connect() as conn:
        active_accounts = conn.execute(
            "SELECT id, name, platform, folder_path FROM accounts WHERE enabled=1"
        ).fetchall()
        by_path: dict[str, list[dict]] = {}
        for acc in active_accounts:
            fp = (acc["folder_path"] or "").strip()
            if fp:
                by_path.setdefault(fp, []).append(
                    {"id": acc["id"], "name": acc["name"], "platform": acc["platform"]}
                )
        for entry in sorted(root.iterdir(), key=lambda p: natural_sort_key(p.name)):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            resolved = str(entry.resolve())
            vf = conn.execute("SELECT id FROM video_folders WHERE path=?", (resolved,)).fetchone()
            count = (
                conn.execute(
                    "SELECT COUNT(*) AS n FROM videos WHERE source_folder_id=? AND archived=0",
                    (vf["id"],),
                ).fetchone()["n"]
                if vf
                else 0
            )
            folders.append(
                {
                    "name": entry.name,
                    "path": resolved,
                    "video_count": count,
                    "linked_accounts": by_path.get(resolved, []),
                }
            )
    return {"root": str(root), "folders": folders}


@app.post("/api/channel-folders/open-root")
def open_channels_video_root():
    root = CHANNELS_VIDEO_ROOT.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    if sys.platform != "darwin":
        raise HTTPException(400, f"Mở Finder chỉ hỗ trợ trên macOS. Đường dẫn: {root}")
    subprocess.Popen(["open", str(root)])
    return {"ok": True, "path": str(root)}


@app.patch("/api/accounts/{account_id}/folder")
def update_account_folder(account_id: str, payload: AccountFolderUpdate):
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=? AND enabled=1", (account_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Không tìm thấy tài khoản đang hoạt động.")

    root = CHANNELS_VIDEO_ROOT.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    if payload.folder_name.strip():
        target = (root / _safe_channel_folder_name(payload.folder_name)).resolve()
        if not target.is_relative_to(root):
            raise HTTPException(400, "Tên thư mục không hợp lệ.")
        target.mkdir(parents=True, exist_ok=True)
    elif payload.path.strip():
        target = Path(payload.path.strip()).expanduser().resolve()
        if not target.exists() or not target.is_dir():
            raise HTTPException(400, f"Thư mục không tồn tại hoặc không hợp lệ: {payload.path.strip()}")
    else:
        raise HTTPException(400, "Hãy chọn một thư mục hoặc nhập tên thư mục mới.")

    path_str = str(target)
    with db.connect() as conn:
        conn.execute("UPDATE accounts SET folder_path=? WHERE id=?", (path_str, account_id))
        updated = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()

    _ensure_video_folder_registered(target)
    return _account_public(updated)


@app.delete("/api/accounts/{account_id}/folder")
async def unlink_account_folder(account_id: str):
    with db.connect() as conn:
        row = conn.execute("SELECT id, folder_path FROM accounts WHERE id=? AND enabled=1", (account_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Không tìm thấy tài khoản đang hoạt động.")
        conn.execute("UPDATE accounts SET folder_path='' WHERE id=?", (account_id,))
        updated = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    return _account_public(updated)


@app.post("/api/accounts/{account_id}/open-folder")
def open_account_folder(account_id: str):
    with db.connect() as conn:
        row = conn.execute("SELECT name, folder_path FROM accounts WHERE id=? AND enabled=1", (account_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Không tìm thấy tài khoản đang hoạt động.")
    folder_str = (row["folder_path"] or "").strip()
    target = Path(folder_str).expanduser().resolve() if folder_str else _find_or_create_channel_folder(row["name"])
    if not target.is_dir():
        target.mkdir(parents=True, exist_ok=True)
    if sys.platform != "darwin":
        raise HTTPException(400, f"Mở Finder chỉ hỗ trợ trên macOS. Đường dẫn: {target}")
    subprocess.Popen(["open", str(target)])
    return {"ok": True, "path": str(target)}


@app.patch("/api/accounts/{account_id}")
async def update_account_settings(account_id: str, payload: AccountSettingsUpdate):
    updates = payload.model_dump(exclude_none=True)
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=? AND enabled=1", (account_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Không tìm thấy tài khoản đang hoạt động.")

    new_name: str | None = None
    if "name" in updates:
        candidate_name = str(updates.pop("name")).strip()
        if not candidate_name:
            raise HTTPException(400, "Tên hiển thị kênh không được để trống.")
        new_name = candidate_name

    new_language: str | None = None
    if "language" in updates:
        cand_lang = str(updates.pop("language")).strip().lower()
        if cand_lang not in {"", "en", "vi"}:
            raise HTTPException(400, "Ngôn ngữ kênh phải là rỗng (tất cả), en hoặc vi.")
        new_language = cand_lang

    new_auto_enabled: int | None = None
    if "auto_enabled" in updates:
        new_auto_enabled = 1 if updates.pop("auto_enabled") else 0

    new_auto_interval: int | None = None
    if "auto_interval_minutes" in updates:
        new_auto_interval = int(updates.pop("auto_interval_minutes"))

    new_auto_mode: str | None = None
    if "auto_mode" in updates:
        cand_mode = str(updates.pop("auto_mode")).strip().lower()
        if cand_mode not in {"", "youtube", "later"}:
            raise HTTPException(400, "Chế độ tự động phải là youtube hoặc later.")
        if cand_mode == "youtube" and row["platform"] != "youtube":
            cand_mode = "later"
        new_auto_mode = cand_mode

    platform = row["platform"]
    if platform == "youtube":
        updates.pop("api_version", None)
        if "privacy_status" in updates and updates["privacy_status"] not in {"private", "unlisted", "public"}:
            raise HTTPException(400, "Quyền riêng tư phải là private, unlisted hoặc public.")
        if "category_id" in updates:
            category = str(updates["category_id"]).strip()
            if not re.fullmatch(r"\d{1,3}", category):
                raise HTTPException(400, "Category ID phải là số, ví dụ 22.")
            updates["category_id"] = category
    elif platform == "facebook":
        for yt_only in ("privacy_status", "category_id", "notify_subscribers"):
            updates.pop(yt_only, None)
        if "api_version" in updates:
            updates["api_version"] = facebook_oauth.normalize_api_version(str(updates["api_version"]))
    else:
        updates.clear()

    if (
        new_name is None
        and new_language is None
        and new_auto_enabled is None
        and new_auto_interval is None
        and new_auto_mode is None
        and not updates
    ):
        return _account_public(row, _safe_settings(platform, row["secret_enc"]))

    encrypted = row["secret_enc"]
    if updates:
        try:
            settings = decrypt_json(row["secret_enc"])
        except Exception as exc:
            raise HTTPException(400, "Không giải mã được thông tin tài khoản để cập nhật.") from exc
        settings.update(updates)
        encrypted = encrypt_json(settings)

    with db.connect() as conn:
        conn.execute(
            "UPDATE accounts SET name=?, language=?, auto_enabled=?, auto_interval_minutes=?, auto_mode=?, secret_enc=? WHERE id=?",
            (
                new_name if new_name is not None else row["name"],
                new_language if new_language is not None else (row["language"] if "language" in row.keys() else ""),
                new_auto_enabled if new_auto_enabled is not None else (row["auto_enabled"] if "auto_enabled" in row.keys() else 1),
                new_auto_interval if new_auto_interval is not None else (row["auto_interval_minutes"] if "auto_interval_minutes" in row.keys() else 10),
                new_auto_mode if new_auto_mode is not None else (row["auto_mode"] if "auto_mode" in row.keys() else ""),
                encrypted,
                account_id,
            ),
        )
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    return _account_public(row, _safe_settings(row["platform"], row["secret_enc"]))


@app.post("/api/jobs")
async def create_job(payload: JobCreate):
    job_id = str(uuid.uuid4())
    now = db.utc_now()
    publish_at = _parse_publish_at(payload.publish_at)
    scheduled_at = now if publish_at else _parse_schedule(payload.scheduled_at)
    unique_ids = list(dict.fromkeys(payload.account_ids))
    with db.connect() as conn:
        video = conn.execute(
            "SELECT id, filename, path, size_bytes, video_files_json, thumbnail_path, thumbnail_files_json FROM videos WHERE id=?",
            (payload.video_id,),
        ).fetchone()
        if not video:
            raise HTTPException(404, "Không tìm thấy video.")
        video_files = _parse_video_files(video)
        chosen_name = payload.video_filename.strip()
        if len(video_files) > 1:
            if not chosen_name:
                raise HTTPException(400, "Thư mục này có nhiều video. Hãy chọn file video cần đăng.")
            matched = next((f for f in video_files if f["filename"] == chosen_name), None)
            if not matched:
                raise HTTPException(400, "File video đã chọn không thuộc thư mục này.")
            selected_video_path = matched["path"]
        else:
            selected_video_path = video_files[0]["path"]

        thumb_files = _parse_thumbnail_files(video)
        chosen_thumb = payload.thumbnail_filename.strip()
        if chosen_thumb:
            matched_thumb = next((t for t in thumb_files if t["filename"] == chosen_thumb), None)
            if not matched_thumb:
                raise HTTPException(400, "Ảnh thumbnail đã chọn không thuộc thư mục này.")
            selected_thumbnail_path = matched_thumb["path"]
        else:
            selected_thumbnail_path = thumb_files[0]["path"] if thumb_files else (video["thumbnail_path"] or "")

        placeholders = ",".join("?" for _ in unique_ids)
        rows = conn.execute(
            f"SELECT id, platform FROM accounts WHERE enabled=1 AND id IN ({placeholders})",
            unique_ids,
        ).fetchall()
        if len(rows) != len(unique_ids):
            raise HTTPException(400, "Có tài khoản không tồn tại hoặc đã bị vô hiệu hóa.")
        if publish_at and any(r["platform"] != "youtube" for r in rows):
            raise HTTPException(
                400,
                "Lên lịch trực tiếp trên YouTube chỉ áp dụng cho tài khoản YouTube; với TikTok/Facebook hãy dùng Lên lịch cục bộ.",
            )
        conn.execute(
            "INSERT INTO jobs(id,video_id,selected_video_path,selected_thumbnail_path,title,description,tags,scheduled_at,publish_at,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?)",
            (job_id, payload.video_id, selected_video_path, selected_thumbnail_path, payload.title.strip(), payload.description.strip(), payload.tags.strip(), scheduled_at, publish_at, now, now),
        )
        for row in rows:
            conn.execute(
                "INSERT INTO job_targets(id,job_id,account_id,platform,status,created_at,updated_at) VALUES(?,?,?,?,'pending',?,?)",
                (str(uuid.uuid4()), job_id, row["id"], row["platform"], now, now),
            )
        created = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _job_dict(conn, created)


@app.post("/api/jobs/batch")
async def create_batch_jobs(payload: BatchJobCreate):
    mode = (payload.mode or "later").strip().lower()
    if mode not in {"now", "later", "youtube"}:
        raise HTTPException(400, "Chế độ đăng hàng loạt phải là now, later hoặc youtube.")

    now_dt = datetime.now(timezone.utc)
    now_str = now_dt.isoformat(timespec="seconds")
    start_dt = now_dt

    if mode in {"later", "youtube"}:
        if not payload.start_at or not payload.start_at.strip():
            raise HTTPException(400, "Hãy chọn thời gian bắt đầu cho lịch đăng hàng loạt.")
        try:
            parsed = datetime.fromisoformat(payload.start_at.strip().replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.astimezone()
            start_dt = parsed.astimezone(timezone.utc)
        except ValueError as exc:
            raise HTTPException(400, "Thời gian bắt đầu không hợp lệ.") from exc
        if start_dt <= now_dt:
            raise HTTPException(400, "Thời gian bắt đầu phải ở tương lai.")

    unique_account_ids = list(dict.fromkeys(payload.account_ids))
    created_jobs: list[dict] = []

    with db.connect() as conn:
        placeholders = ",".join("?" for _ in unique_account_ids)
        account_rows = conn.execute(
            f"SELECT id, platform FROM accounts WHERE enabled=1 AND id IN ({placeholders})",
            unique_account_ids,
        ).fetchall()
        if len(account_rows) != len(unique_account_ids):
            raise HTTPException(400, "Có tài khoản không tồn tại hoặc đã bị vô hiệu hóa.")
        if mode == "youtube" and any(r["platform"] != "youtube" for r in account_rows):
            raise HTTPException(
                400,
                "Lên lịch trực tiếp trên YouTube chỉ áp dụng cho tài khoản YouTube; với Facebook/TikTok hãy chọn Lên lịch cục bộ.",
            )

        for idx, item in enumerate(payload.items):
            video = conn.execute(
                "SELECT id, filename, path, size_bytes, title, description, tags, video_files_json, thumbnail_path, thumbnail_files_json "
                "FROM videos WHERE id=? AND archived=0",
                (item.video_id,),
            ).fetchone()
            if not video:
                raise HTTPException(404, f"Không tìm thấy video ở vị trí #{idx + 1}.")

            video_files = _parse_video_files(video)
            chosen_name = item.video_filename.strip()
            if chosen_name:
                matched = next((f for f in video_files if f["filename"] == chosen_name), None)
                if not matched:
                    raise HTTPException(400, f"File video '{chosen_name}' không thuộc thư mục của video #{idx + 1}.")
                selected_video_path = matched["path"]
            else:
                selected_video_path = video_files[0]["path"]

            thumb_files = _parse_thumbnail_files(video)
            chosen_thumb = item.thumbnail_filename.strip()
            if chosen_thumb:
                matched_thumb = next((t for t in thumb_files if t["filename"] == chosen_thumb), None)
                if not matched_thumb:
                    raise HTTPException(400, f"Ảnh thumbnail '{chosen_thumb}' không thuộc thư mục của video #{idx + 1}.")
                selected_thumbnail_path = matched_thumb["path"]
            else:
                selected_thumbnail_path = thumb_files[0]["path"] if thumb_files else (video["thumbnail_path"] or "")

            slot_dt = start_dt + timedelta(minutes=idx * payload.interval_minutes)
            if mode == "youtube":
                scheduled_at = (now_dt + timedelta(seconds=idx)).isoformat(timespec="seconds")
                publish_at = slot_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            elif mode == "later":
                scheduled_at = slot_dt.isoformat(timespec="seconds")
                publish_at = ""
            else:
                # Stagger by 1 second so the worker claims them in the exact user-chosen order
                scheduled_at = (now_dt + timedelta(seconds=idx)).isoformat(timespec="seconds")
                publish_at = ""

            job_id = str(uuid.uuid4())
            title = item.title.strip() or (video["title"] or "").strip()
            description = item.description.strip() or (video["description"] or "").strip()
            tags = item.tags.strip() or (video["tags"] or "").strip()

            conn.execute(
                "INSERT INTO jobs(id,video_id,selected_video_path,selected_thumbnail_path,title,description,tags,scheduled_at,publish_at,status,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?)",
                (job_id, item.video_id, selected_video_path, selected_thumbnail_path, title, description, tags, scheduled_at, publish_at, now_str, now_str),
            )
            for acc in account_rows:
                conn.execute(
                    "INSERT INTO job_targets(id,job_id,account_id,platform,status,created_at,updated_at) VALUES(?,?,?,?,'pending',?,?)",
                    (str(uuid.uuid4()), job_id, acc["id"], acc["platform"], now_str, now_str),
                )
            created_row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            created_jobs.append(_job_dict(conn, created_row))

    return {"count": len(created_jobs), "jobs": created_jobs}


@app.get("/api/jobs")
async def list_jobs():
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM jobs ORDER BY scheduled_at DESC LIMIT 5000").fetchall()
        return [_job_dict(conn, row) for row in rows]


class RetryFailedRequest(BaseModel):
    account_id: str = ""


class PublishNowRequest(BaseModel):
    account_id: str = ""


@app.post("/api/videos/{video_id}/publish-now")
async def publish_video_now(video_id: str, payload: PublishNowRequest | None = None):
    account_filter = (payload.account_id or "").strip() if payload else ""
    now_str = db.utc_now()

    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        v = conn.execute("SELECT * FROM videos WHERE id=? AND archived=0", (video_id,)).fetchone()
        if not v:
            raise HTTPException(404, "Không tìm thấy video.")

        v_lang = (v["language"] or "").strip().lower() if "language" in v.keys() else ""
        if account_filter:
            acc_rows = conn.execute(
                "SELECT * FROM accounts WHERE id=? AND enabled=1",
                (account_filter,),
            ).fetchall()
            if not acc_rows:
                raise HTTPException(404, "Không tìm thấy kênh đã chọn.")
        else:
            # Find pending targets for this video first, or all linked accounts matching language
            pending_acc_ids = [
                r["account_id"]
                for r in conn.execute(
                    """SELECT DISTINCT jt.account_id FROM job_targets jt
                       JOIN jobs j ON j.id = jt.job_id
                       WHERE j.video_id=? AND j.status='pending' AND jt.status='pending'""",
                    (video_id,),
                ).fetchall()
            ]
            if pending_acc_ids:
                placeholders = ",".join("?" for _ in pending_acc_ids)
                acc_rows = conn.execute(
                    f"SELECT * FROM accounts WHERE enabled=1 AND id IN ({placeholders}) ORDER BY created_at",
                    pending_acc_ids,
                ).fetchall()
            else:
                vf = (
                    conn.execute("SELECT path FROM video_folders WHERE id=?", (v["source_folder_id"],)).fetchone()
                    if v["source_folder_id"]
                    else None
                )
                if vf:
                    all_linked = conn.execute(
                        "SELECT * FROM accounts WHERE enabled=1 AND folder_path=? ORDER BY created_at",
                        (vf["path"],),
                    ).fetchall()
                    acc_rows = [
                        a for a in all_linked
                        if not (a["language"] or "").strip() or not v_lang or (a["language"] or "").strip().lower() == v_lang
                    ]
                else:
                    acc_rows = conn.execute("SELECT * FROM accounts WHERE enabled=1 ORDER BY created_at").fetchall()

        if not acc_rows:
            raise HTTPException(400, "Không tìm thấy kênh phù hợp để đăng video này.")

        target_accounts = []
        cancelled_pending = 0
        for acc in acc_rows:
            # Cancel any pending jobs/targets for this video on this account
            pending_jobs = conn.execute(
                """SELECT DISTINCT j.id AS job_id, jt.id AS target_id
                   FROM jobs j
                   JOIN job_targets jt ON jt.job_id = j.id
                   WHERE j.video_id=? AND jt.account_id=? AND j.status='pending' AND jt.status='pending'""",
                (video_id, acc["id"]),
            ).fetchall()
            for pj in pending_jobs:
                conn.execute(
                    "UPDATE job_targets SET status='cancelled', updated_at=? WHERE id=?",
                    (now_str, pj["target_id"]),
                )
                remaining = conn.execute(
                    "SELECT COUNT(*) AS n FROM job_targets WHERE job_id=? AND status != 'cancelled'",
                    (pj["job_id"],),
                ).fetchone()["n"]
                if remaining == 0:
                    conn.execute(
                        "UPDATE jobs SET status='cancelled', updated_at=? WHERE id=?",
                        (now_str, pj["job_id"]),
                    )
                cancelled_pending += 1

            # Avoid duplicate upload if already running/processing
            in_flight = conn.execute(
                """SELECT 1 FROM jobs j JOIN job_targets jt ON jt.job_id=j.id
                   WHERE j.video_id=? AND jt.account_id=? AND jt.status IN ('running','processing') LIMIT 1""",
                (video_id, acc["id"]),
            ).fetchone()
            if in_flight:
                continue
            target_accounts.append(acc)

        if not target_accounts:
            raise HTTPException(409, "Video này đang được tải lên hoặc đang xử lý trên kênh đã chọn.")

        vfiles = _parse_video_files(v)
        selected_video_path = vfiles[0]["path"] if vfiles else v["path"]
        tfiles = _parse_thumbnail_files(v)
        selected_thumb_path = tfiles[0]["path"] if tfiles else (v["thumbnail_path"] or "")

        job_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO jobs(id,video_id,selected_video_path,selected_thumbnail_path,title,description,tags,scheduled_at,publish_at,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?)",
            (
                job_id,
                v["id"],
                selected_video_path,
                selected_thumb_path,
                (v["title"] or "").strip(),
                (v["description"] or "").strip(),
                (v["tags"] or "").strip(),
                now_str,
                "",
                now_str,
                now_str,
            ),
        )
        for acc in target_accounts:
            conn.execute(
                "INSERT INTO job_targets(id,job_id,account_id,platform,status,created_at,updated_at) VALUES(?,?,?,?,'pending',?,?)",
                (str(uuid.uuid4()), job_id, acc["id"], acc["platform"], now_str, now_str),
            )

    ch_names = [a["name"] for a in target_accounts]
    cancel_note = f" và đã hủy {cancelled_pending} lịch chờ trước đó" if cancelled_pending else ""
    summary = f"Đang đăng ngay lên {', '.join(ch_names)}{cancel_note}."
    return {
        "job_id": job_id,
        "cancelled_pending": cancelled_pending,
        "channels": ch_names,
        "summary": summary,
    }


@app.post("/api/jobs/retry-failed")
async def retry_failed_jobs(payload: RetryFailedRequest | None = None):
    account_filter = (payload.account_id or "").strip() if payload else ""
    now_dt = datetime.now(timezone.utc)
    now_str = now_dt.isoformat(timespec="seconds")
    rescheduled = 0
    per_channel: list[str] = []

    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if account_filter:
            accounts = conn.execute(
                "SELECT * FROM accounts WHERE id=? AND enabled=1",
                (account_filter,),
            ).fetchall()
        else:
            accounts = conn.execute(
                "SELECT * FROM accounts WHERE enabled=1 ORDER BY created_at"
            ).fetchall()

        for acc in accounts:
            failed_rows = conn.execute(
                """SELECT j.id AS job_id, jt.id AS target_id, v.folder_path, v.filename
                   FROM jobs j
                   JOIN job_targets jt ON jt.job_id = j.id
                   LEFT JOIN videos v ON v.id = j.video_id
                   WHERE jt.account_id = ? AND jt.status = 'failed'
                     AND j.status NOT IN ('running', 'processing', 'cancelled')""",
                (acc["id"],),
            ).fetchall()
            if not failed_rows:
                continue

            failed_sorted = sorted(
                failed_rows,
                key=lambda r: (
                    natural_sort_key(r["folder_path"] or ""),
                    natural_sort_key(r["filename"] or ""),
                ),
            )
            interval = max(1, int(acc["auto_interval_minutes"] or 10))
            raw_mode = (acc["auto_mode"] or "").strip().lower()
            mode = raw_mode if raw_mode in {"youtube", "later"} else ("youtube" if acc["platform"] == "youtube" else "later")
            if acc["platform"] != "youtube":
                mode = "later"

            latest_rows = conn.execute(
                """SELECT j.scheduled_at, j.publish_at FROM jobs j
                   JOIN job_targets jt ON jt.job_id = j.id
                   WHERE jt.account_id = ? AND j.status IN ('pending', 'running', 'processing', 'completed')
                     AND jt.status != 'cancelled'""",
                (acc["id"],),
            ).fetchall()
            latest_future: datetime | None = None
            for lr in latest_rows:
                candidate_dt = _parse_iso_utc(lr["publish_at"]) or _parse_iso_utc(lr["scheduled_at"])
                if candidate_dt and candidate_dt > now_dt:
                    if latest_future is None or candidate_dt > latest_future:
                        latest_future = candidate_dt

            base_dt = (latest_future + timedelta(minutes=interval)) if latest_future else (now_dt + timedelta(minutes=2))
            ch_count = 0
            for idx, r in enumerate(failed_sorted):
                slot_dt = base_dt + timedelta(minutes=idx * interval)
                if mode == "youtube":
                    if interval >= 60:
                        upload_dt = max(now_dt + timedelta(seconds=rescheduled), slot_dt - timedelta(minutes=60))
                    else:
                        upload_dt = now_dt + timedelta(seconds=rescheduled)
                    scheduled_at = upload_dt.isoformat(timespec="seconds")
                    publish_at = slot_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                else:
                    scheduled_at = slot_dt.isoformat(timespec="seconds")
                    publish_at = ""
                conn.execute(
                    "UPDATE jobs SET status='pending', scheduled_at=?, publish_at=?, updated_at=? WHERE id=?",
                    (scheduled_at, publish_at, now_str, r["job_id"]),
                )
                conn.execute(
                    "UPDATE job_targets SET status='pending', error='', updated_at=? WHERE id=?",
                    (now_str, r["target_id"]),
                )
                rescheduled += 1
                ch_count += 1
            if ch_count:
                per_channel.append(f"{acc['name']}: {ch_count} video ({interval}p/video)")

    summary = (
        f"Đã xếp lịch lại {rescheduled} video lỗi ({', '.join(per_channel)})."
        if rescheduled
        else "Không có video lỗi nào cần xếp lịch lại."
    )
    return {"count": rescheduled, "summary": summary}


@app.post("/api/jobs/{job_id}/retry")
async def retry_job(job_id: str):
    now = db.utc_now()
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        job = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(404, "Không tìm thấy lịch đăng.")
        if job["status"] in ("running", "processing"):
            raise HTTPException(409, "Lịch đang xử lý, chưa thể thử lại.")
        failed = conn.execute("SELECT COUNT(*) AS n FROM job_targets WHERE job_id=? AND status='failed'", (job_id,)).fetchone()["n"]
        if not failed:
            raise HTTPException(400, "Không có tác vụ thất bại để thử lại.")
        conn.execute(
            "UPDATE job_targets SET status='pending', error='', updated_at=? WHERE job_id=? AND status='failed'",
            (now, job_id),
        )
        conn.execute("UPDATE jobs SET status='pending', scheduled_at=?, updated_at=? WHERE id=?", (now, now, job_id))
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _job_dict(conn, row)


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    with db.connect() as conn:
        now = db.utc_now()
        changed = conn.execute(
            "UPDATE jobs SET status='cancelled', updated_at=? WHERE id=? AND status='pending'",
            (now, job_id),
        ).rowcount
        if not changed:
            if not conn.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone():
                raise HTTPException(404, "Không tìm thấy lịch đăng.")
            raise HTTPException(409, "Chỉ có thể hủy lịch đang chờ.")
        conn.execute(
            "UPDATE job_targets SET status='cancelled', updated_at=? WHERE job_id=? AND status='pending'",
            (now, job_id),
        )
    return {"ok": True}


def _youtube_configured() -> bool:
    try:
        youtube_oauth.load_client_config()
        return True
    except ValueError:
        pass
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT secret_enc FROM accounts WHERE platform='youtube' AND enabled=1 LIMIT 20"
        ).fetchall()
    for row in rows:
        try:
            settings = decrypt_json(row["secret_enc"])
        except Exception:
            continue
        if settings.get("client_id") and settings.get("client_secret"):
            return True
    return False


def _facebook_configured() -> bool:
    try:
        facebook_oauth.load_client_config()
        return True
    except ValueError:
        pass
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT secret_enc FROM accounts WHERE platform='facebook' AND enabled=1 LIMIT 20"
        ).fetchall()
    for row in rows:
        try:
            settings = decrypt_json(row["secret_enc"])
        except Exception:
            continue
        if settings.get("app_id") and settings.get("app_secret"):
            return True
    return False


_auto_loop_lock = threading.Lock()
_auto_loop_running = False


def _get_auto_loop_row(conn):
    row = conn.execute("SELECT * FROM auto_loop_state WHERE id=1").fetchone()
    if not row:
        conn.execute(
            "INSERT OR IGNORE INTO auto_loop_state(id, enabled, sleep_minutes, updated_at) VALUES(1, 0, 120, ?)",
            (db.utc_now(),),
        )
        row = conn.execute("SELECT * FROM auto_loop_state WHERE id=1").fetchone()
    return row


def _auto_loop_public(row) -> dict:
    return {
        "enabled": bool(row["enabled"]),
        "sleep_minutes": int(row["sleep_minutes"] or 120),
        "last_run_at": row["last_run_at"] or "",
        "next_run_at": row["next_run_at"] or "",
        "last_summary": row["last_summary"] or "",
        "running": _auto_loop_running,
    }


def _parse_iso_utc(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def run_auto_loop_cycle(*, force: bool = False) -> dict:
    global _auto_loop_running
    if not _auto_loop_lock.acquire(blocking=False):
        with db.connect() as conn:
            return {"ran": False, "state": _auto_loop_public(_get_auto_loop_row(conn))}
    try:
        now_dt = datetime.now(timezone.utc)
        now_str = now_dt.isoformat(timespec="seconds")
        with db.connect() as conn:
            row = _get_auto_loop_row(conn)
            if not force:
                if not row["enabled"]:
                    return {"ran": False, "state": _auto_loop_public(row)}
                next_dt = _parse_iso_utc(row["next_run_at"])
                if next_dt and next_dt > now_dt:
                    return {"ran": False, "state": _auto_loop_public(row)}
            sleep_minutes = max(1, int(row["sleep_minutes"] or 120))

        _auto_loop_running = True
        scanned_folders = 0
        new_videos_found = 0
        with db.connect() as conn:
            folder_rows = conn.execute("SELECT id, path FROM video_folders").fetchall()
        for frow in folder_rows:
            fp = Path(frow["path"])
            if not fp.is_dir():
                continue
            try:
                res = _sync_video_folder(frow["id"], fp)
                scanned_folders += 1
                new_videos_found += res["added"]
            except Exception:
                log.warning("Auto-loop could not scan folder %s", fp)
        cleanup_missing_videos()

        scheduled_total = 0
        per_channel: list[str] = []

        with db.connect() as conn:
            accounts = conn.execute(
                "SELECT * FROM accounts WHERE enabled=1 AND auto_enabled=1 AND folder_path != '' ORDER BY created_at"
            ).fetchall()
            for acc in accounts:
                vf = conn.execute("SELECT id FROM video_folders WHERE path=?", (acc["folder_path"],)).fetchone()
                if not vf:
                    continue
                acc_lang = (acc["language"] or "").strip().lower()
                video_rows = conn.execute(
                    "SELECT * FROM videos WHERE source_folder_id=? AND archived=0",
                    (vf["id"],),
                ).fetchall()
                candidates = []
                for v in video_rows:
                    v_lang = (v["language"] or "").strip().lower() if "language" in v.keys() else ""
                    if acc_lang and v_lang and v_lang != acc_lang:
                        continue
                    already = conn.execute(
                        """SELECT 1 FROM jobs j
                           JOIN job_targets jt ON jt.job_id=j.id
                           WHERE j.video_id=? AND jt.account_id=? AND j.status != 'cancelled' AND jt.status != 'cancelled'
                           LIMIT 1""",
                        (v["id"], acc["id"]),
                    ).fetchone()
                    if already:
                        continue
                    candidates.append(v)

                if not candidates:
                    continue

                candidates.sort(
                    key=lambda v: (
                        natural_sort_key(v["folder_path"] or ""),
                        natural_sort_key(v["filename"] or ""),
                    )
                )

                interval = max(1, int(acc["auto_interval_minutes"] or 10))
                raw_mode = (acc["auto_mode"] or "").strip().lower()
                mode = raw_mode if raw_mode in {"youtube", "later"} else ("youtube" if acc["platform"] == "youtube" else "later")
                if acc["platform"] != "youtube":
                    mode = "later"

                # Chain after the latest future scheduled/publish slot on this channel to avoid overlap
                latest_rows = conn.execute(
                    """SELECT j.scheduled_at, j.publish_at FROM jobs j
                       JOIN job_targets jt ON jt.job_id=j.id
                       WHERE jt.account_id=? AND j.status IN ('pending','running','processing','completed')
                         AND jt.status != 'cancelled'""",
                    (acc["id"],),
                ).fetchall()
                latest_future: datetime | None = None
                for lr in latest_rows:
                    candidate_dt = _parse_iso_utc(lr["publish_at"]) or _parse_iso_utc(lr["scheduled_at"])
                    if candidate_dt and candidate_dt > now_dt:
                        if latest_future is None or candidate_dt > latest_future:
                            latest_future = candidate_dt

                base_dt = (latest_future + timedelta(minutes=interval)) if latest_future else (now_dt + timedelta(minutes=2))

                channel_count = 0
                for idx, v in enumerate(candidates):
                    slot_dt = base_dt + timedelta(minutes=idx * interval)
                    vfiles = _parse_video_files(v)
                    selected_video_path = vfiles[0]["path"] if vfiles else v["path"]
                    tfiles = _parse_thumbnail_files(v)
                    selected_thumb_path = tfiles[0]["path"] if tfiles else (v["thumbnail_path"] or "")

                    if mode == "youtube":
                        if interval >= 60:
                            upload_dt = max(now_dt + timedelta(seconds=scheduled_total), slot_dt - timedelta(minutes=60))
                        else:
                            upload_dt = now_dt + timedelta(seconds=scheduled_total)
                        scheduled_at = upload_dt.isoformat(timespec="seconds")
                        publish_at = slot_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                    else:
                        scheduled_at = slot_dt.isoformat(timespec="seconds")
                        publish_at = ""

                    jid = str(uuid.uuid4())
                    conn.execute(
                        "INSERT INTO jobs(id,video_id,selected_video_path,selected_thumbnail_path,title,description,tags,scheduled_at,publish_at,status,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?)",
                        (
                            jid, v["id"], selected_video_path, selected_thumb_path,
                            (v["title"] or "").strip(), (v["description"] or "").strip(), (v["tags"] or "").strip(),
                            scheduled_at, publish_at, now_str, now_str,
                        ),
                    )
                    conn.execute(
                        "INSERT INTO job_targets(id,job_id,account_id,platform,status,created_at,updated_at) VALUES(?,?,?,?,'pending',?,?)",
                        (str(uuid.uuid4()), jid, acc["id"], acc["platform"], now_str, now_str),
                    )
                    channel_count += 1
                    scheduled_total += 1
                if channel_count:
                    per_channel.append(f"{acc['name']}: +{channel_count} ({interval}p/video)")

            next_run_str = (datetime.now(timezone.utc) + timedelta(minutes=sleep_minutes)).isoformat(timespec="seconds")
            if scheduled_total:
                summary = f"Quét {scanned_folders} thư mục (+{new_videos_found} video mới), đã lập lịch {scheduled_total} video ({', '.join(per_channel)}). Nghỉ {sleep_minutes} phút."
            else:
                summary = f"Quét {scanned_folders} thư mục (+{new_videos_found} video mới), không có video mới cần lập lịch. Nghỉ {sleep_minutes} phút."

            conn.execute(
                "UPDATE auto_loop_state SET last_run_at=?, next_run_at=?, last_summary=?, updated_at=? WHERE id=1",
                (now_str, next_run_str, summary, now_str),
            )
            updated_row = _get_auto_loop_row(conn)

        log.info("Auto-loop cycle finished: %s", summary)
        return {"ran": True, "scheduled": scheduled_total, "state": _auto_loop_public(updated_row)}
    finally:
        _auto_loop_running = False
        _auto_loop_lock.release()


def _auto_loop_worker_tick() -> None:
    run_auto_loop_cycle(force=False)


@app.get("/api/auto-loop")
async def get_auto_loop():
    with db.connect() as conn:
        row = _get_auto_loop_row(conn)
    return _auto_loop_public(row)


@app.patch("/api/auto-loop")
async def update_auto_loop(payload: AutoLoopUpdate):
    now_str = db.utc_now()
    with db.connect() as conn:
        row = _get_auto_loop_row(conn)
        was_enabled = bool(row["enabled"])
        new_enabled = payload.enabled if payload.enabled is not None else was_enabled
        new_sleep = payload.sleep_minutes if payload.sleep_minutes is not None else int(row["sleep_minutes"] or 120)
        next_run_at = row["next_run_at"] or ""
        if new_enabled and (not was_enabled or not next_run_at):
            next_run_at = now_str
        elif not new_enabled:
            next_run_at = ""
        conn.execute(
            "UPDATE auto_loop_state SET enabled=?, sleep_minutes=?, next_run_at=?, updated_at=? WHERE id=1",
            (1 if new_enabled else 0, new_sleep, next_run_at, now_str),
        )
        if payload.channels is not None:
            for ch in payload.channels:
                acc = conn.execute("SELECT platform FROM accounts WHERE id=? AND enabled=1", (ch.account_id,)).fetchone()
                if not acc:
                    continue
                mode = (ch.auto_mode or "").strip().lower()
                if mode not in {"", "youtube", "later"}:
                    mode = ""
                if mode == "youtube" and acc["platform"] != "youtube":
                    mode = "later"
                conn.execute(
                    "UPDATE accounts SET auto_enabled=?, auto_interval_minutes=?, auto_mode=? WHERE id=?",
                    (1 if ch.auto_enabled else 0, ch.auto_interval_minutes, mode, ch.account_id),
                )
        updated = _get_auto_loop_row(conn)
    return _auto_loop_public(updated)


@app.post("/api/auto-loop/run-now")
def trigger_auto_loop_now():
    return run_auto_loop_cycle(force=True)


@app.get("/api/system")
async def system_info():
    return {
        "app_version": app.version,
        "storage_dir": str(APP_DIR),
        "video_dir": str(VIDEO_DIR),
        "channels_video_root": str(CHANNELS_VIDEO_ROOT.resolve()),
        "max_upload_bytes": MAX_UPLOAD_BYTES,
        "timezone": datetime.now().astimezone().tzname(),
        "meta_graph_version": DEFAULT_META_VERSION,
        "youtube_configured": _youtube_configured(),
        "facebook_configured": _facebook_configured(),
        "facebook_redirect_uri": facebook_oauth.active_redirect_uri(),
    }
