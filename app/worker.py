from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import db
from .connectors.base import PublishResult
from .connectors.facebook import FacebookConnector
from .connectors.tiktok import TikTokConnector
from .connectors.youtube import YouTubeConnector
from .security import decrypt_json, encrypt_json

log = logging.getLogger("shorts_manager.worker")
CONNECTORS = {
    "youtube": YouTubeConnector(),
    "tiktok": TikTokConnector(),
    "facebook": FacebookConnector(),
}

_stop_event = threading.Event()
_worker_thread: threading.Thread | None = None
_worker_lock = threading.Lock()
_auto_loop_tick: Callable[[], None] | None = None


def set_auto_loop_tick(callback: Callable[[], None] | None) -> None:
    global _auto_loop_tick
    _auto_loop_tick = callback


def recover_interrupted_jobs() -> None:
    """Never auto-retry an in-flight network upload after a restart; it may duplicate a post."""
    now = db.utc_now()
    with db.connect() as conn:
        conn.execute(
            "UPDATE job_targets SET status='failed', error=?, updated_at=? WHERE status='running'",
            ("Ứng dụng đã dừng khi đang đăng. Hãy kiểm tra trên nền tảng trước khi thử lại để tránh đăng trùng.", now),
        )
        for job in conn.execute("SELECT id FROM jobs WHERE status='running'").fetchall():
            _finalize_job(conn, job["id"])


def _claim_due_job() -> str | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT id FROM jobs WHERE status='pending' AND scheduled_at <= ? ORDER BY scheduled_at LIMIT 1",
            (db.utc_now(),),
        ).fetchone()
        if not row:
            return None
        job_id = row["id"]
        changed = conn.execute(
            "UPDATE jobs SET status='running', updated_at=? WHERE id=? AND status='pending'",
            (db.utc_now(), job_id),
        ).rowcount
        return job_id if changed else None


def _finalize_job(conn, job_id: str) -> None:
    rows = conn.execute("SELECT status FROM job_targets WHERE job_id=?", (job_id,)).fetchall()
    statuses = {row["status"] for row in rows}
    successful = {"success", "draft_uploaded"}
    if "pending" in statuses:
        overall = "pending"
    elif "running" in statuses:
        overall = "running"
    elif "processing" in statuses:
        overall = "processing"
    elif statuses and statuses <= successful:
        overall = "completed"
    elif statuses & successful:
        overall = "partial"
    elif "failed" in statuses:
        overall = "failed"
    else:
        overall = "cancelled"
    conn.execute(
        "UPDATE jobs SET status=?, updated_at=? WHERE id=? AND status != 'cancelled'",
        (overall, db.utc_now(), job_id),
    )


def _account_settings(account_id: str, platform: str, secret_enc: str) -> dict:
    settings = decrypt_json(secret_enc)
    if platform == "tiktok":
        settings, refreshed = CONNECTORS[platform].refresh_if_needed(settings)
        if refreshed:
            with db.connect() as conn:
                conn.execute("UPDATE accounts SET secret_enc=? WHERE id=?", (encrypt_json(settings), account_id))
    return settings


def process_job(job_id: str) -> None:
    with db.connect() as conn:
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            return
        video = conn.execute("SELECT * FROM videos WHERE id=?", (job["video_id"],)).fetchone()
        targets = conn.execute(
            "SELECT * FROM job_targets WHERE job_id=? AND status='pending' ORDER BY created_at",
            (job_id,),
        ).fetchall()
    selected_path = job["selected_video_path"] if "selected_video_path" in job.keys() else ""
    actual_video_path = Path(selected_path) if selected_path else (Path(video["path"]) if video else None)
    if not video or not actual_video_path or not actual_video_path.exists():
        with db.connect() as conn:
            conn.execute(
                "UPDATE job_targets SET status='failed', error=?, updated_at=? WHERE job_id=? AND status='pending'",
                ("Không tìm thấy file video cục bộ.", db.utc_now(), job_id),
            )
            _finalize_job(conn, job_id)
        return

    for target in targets:
        target_id = target["id"]
        now = db.utc_now()
        with db.connect() as conn:
            claimed = conn.execute(
                "UPDATE job_targets SET status='running', error='', updated_at=? WHERE id=? AND status='pending'",
                (now, target_id),
            ).rowcount
            if not claimed:
                continue
            account = conn.execute(
                "SELECT * FROM accounts WHERE id=? AND enabled=1",
                (target["account_id"],),
            ).fetchone()
        if not account:
            _save_target(target_id, "failed", error="Tài khoản đã bị vô hiệu hóa hoặc không còn tồn tại.")
            continue
        try:
            settings = _account_settings(account["id"], target["platform"], account["secret_enc"])
            connector = CONNECTORS[target["platform"]]
            job_tags = job["tags"] if "tags" in job.keys() else ""
            tags = [tag.strip() for tag in (job_tags or video["tags"] or "").split(",") if tag.strip()]
            job_thumb_raw = job["selected_thumbnail_path"] if "selected_thumbnail_path" in job.keys() else ""
            thumb_raw = job_thumb_raw or (video["thumbnail_path"] if "thumbnail_path" in video.keys() else "")
            thumb_path = Path(thumb_raw) if thumb_raw else None
            publish_kwargs = {
                "file_path": actual_video_path,
                "external_id": account["external_id"],
                "settings": settings,
                "title": job["title"] or video["title"] or actual_video_path.stem,
                "description": job["description"] or video["description"] or "",
                "tags": tags,
            }
            if thumb_path and thumb_path.is_file():
                publish_kwargs["thumbnail_path"] = thumb_path
            publish_at = job["publish_at"] if "publish_at" in job.keys() else ""
            if publish_at and target["platform"] == "youtube":
                publish_kwargs["publish_at"] = publish_at
            result = connector.publish(**publish_kwargs)
            _save_target(
                target_id,
                result.status,
                external_id=result.external_id,
                result_url=result.url,
                error=result.message,
            )
        except Exception as exc:
            if _is_transient_network_error(exc):
                log.warning("Transient network error for target %s, deferring %d min: %s", target_id, _NETWORK_RETRY_DELAY_MINUTES, exc)
                _defer_job_for_network(job_id, target_id)
            else:
                log.exception("Publish failed for target %s", target_id)
                _save_target(target_id, "failed", error=str(exc)[:1500])
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _finalize_job(conn, job_id)


_TRANSIENT_NETWORK_MARKERS = (
    "nameresolutionerror",
    "failed to resolve",
    "nodename nor servname",
    "temporary failure in name resolution",
    "max retries exceeded",
    "connectionerror",
    "connecttimeout",
    "read timed out",
    "remotedisconnected",
    "connection aborted",
    "lỗi mạng",
    "expecting value: line 1 column 1",
)
_NETWORK_RETRY_DELAY_MINUTES = 10


def _is_transient_network_error(exc: Exception) -> bool:
    text = str(exc).lower()
    if "uploadlimitexceeded" in text or "quotaexceeded" in text:
        return False
    return any(marker in text for marker in _TRANSIENT_NETWORK_MARKERS)


def _defer_job_for_network(job_id: str, target_id: str) -> None:
    now_dt = datetime.now(timezone.utc)
    retry_at = (now_dt + timedelta(minutes=_NETWORK_RETRY_DELAY_MINUTES)).isoformat(timespec="seconds")
    now_str = now_dt.isoformat(timespec="seconds")
    note = f"Mạng gián đoạn / máy sleep — tự động thử lại sau {_NETWORK_RETRY_DELAY_MINUTES} phút."
    with db.connect() as conn:
        conn.execute(
            "UPDATE job_targets SET status='pending', error=?, updated_at=? WHERE id=?",
            (note, now_str, target_id),
        )
        conn.execute(
            "UPDATE jobs SET scheduled_at=?, updated_at=? WHERE id=?",
            (retry_at, now_str, job_id),
        )


def _save_target(
    target_id: str,
    status: str,
    external_id: str = "",
    result_url: str = "",
    error: str = "",
    finalize_job_id: str | None = None,
) -> None:
    with db.connect() as conn:
        conn.execute(
            "UPDATE job_targets SET status=?, external_id=?, result_url=?, error=?, updated_at=? WHERE id=?",
            (status, external_id, result_url, error, db.utc_now(), target_id),
        )
        if finalize_job_id is not None:
            _finalize_job(conn, finalize_job_id)


def _refresh_processing_target() -> bool:
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=15)).isoformat(timespec="seconds")
    with db.connect() as conn:
        target = conn.execute(
            """SELECT t.*, a.secret_enc, j.selected_thumbnail_path, v.thumbnail_path AS video_thumbnail_path
               FROM job_targets t
               JOIN accounts a ON a.id=t.account_id
               LEFT JOIN jobs j ON j.id=t.job_id
               LEFT JOIN videos v ON v.id=j.video_id
               WHERE t.status='processing' AND t.updated_at <= ?
               ORDER BY t.updated_at, t.id LIMIT 1""",
            (cutoff,),
        ).fetchone()
    if not target:
        return False

    external_id = target["external_id"]
    try:
        settings = _account_settings(target["account_id"], target["platform"], target["secret_enc"])
        connector = CONNECTORS[target["platform"]]
        result = connector.check_status(external_id, settings)
        if result.status == "success" and target["platform"] == "facebook":
            thumb_raw = target["selected_thumbnail_path"] or target["video_thumbnail_path"] or ""
            thumb_path = Path(thumb_raw) if thumb_raw else None
            if thumb_path and thumb_path.is_file():
                thumb_note = connector.upload_thumbnail(external_id, settings, thumb_path)
                if thumb_note:
                    result = PublishResult(
                        result.status,
                        external_id=result.external_id,
                        url=result.url,
                        message=(result.message or "") + thumb_note,
                    )
                else:
                    log.info("Uploaded custom thumbnail for Facebook Reel %s", external_id)
    except Exception:
        log.warning("Could not check %s status for target %s", target["platform"], target["id"])
        result = PublishResult(
            "processing", external_id=external_id,
            message="Chưa xác minh được trạng thái. Ứng dụng sẽ kiểm tra lại.",
        )
    _save_target(
        target["id"], result.status, external_id=external_id, result_url=result.url,
        error=result.message, finalize_job_id=target["job_id"],
    )
    return True


_fb_thumb_backoff_until: datetime | None = None


def _retry_pending_facebook_thumbnails() -> bool:
    """Retry setting custom thumbnails on published Facebook Reels that previously hit Meta rate limits."""
    global _fb_thumb_backoff_until
    now_dt = datetime.now(timezone.utc)
    if _fb_thumb_backoff_until and now_dt < _fb_thumb_backoff_until:
        return False

    cutoff = (now_dt - timedelta(minutes=10)).isoformat(timespec="seconds")
    with db.connect() as conn:
        target = conn.execute(
            """SELECT t.id, t.external_id, t.account_id, a.secret_enc,
                      j.selected_thumbnail_path, v.thumbnail_path AS video_thumbnail_path
               FROM job_targets t
               JOIN accounts a ON a.id=t.account_id
               LEFT JOIN jobs j ON j.id=t.job_id
               LEFT JOIN videos v ON v.id=j.video_id
               WHERE t.platform='facebook' AND t.status='success' AND t.external_id != ''
                 AND t.error LIKE '%Không thể đặt thumbnail Facebook%'
                 AND t.updated_at <= ?
               ORDER BY t.updated_at ASC LIMIT 1""",
            (cutoff,),
        ).fetchone()
    if not target:
        return False

    thumb_raw = target["selected_thumbnail_path"] or target["video_thumbnail_path"] or ""
    thumb_path = Path(thumb_raw) if thumb_raw else None
    now_str = now_dt.isoformat(timespec="seconds")
    if not thumb_path or not thumb_path.is_file():
        with db.connect() as conn:
            conn.execute("UPDATE job_targets SET error='', updated_at=? WHERE id=?", (now_str, target["id"]))
        return True

    try:
        settings = _account_settings(target["account_id"], "facebook", target["secret_enc"])
        err = CONNECTORS["facebook"].upload_thumbnail(target["external_id"], settings, thumb_path)
    except Exception as exc:
        err = f" (Không thể đặt thumbnail Facebook: {exc})"

    if not err:
        log.info("Retried & uploaded custom thumbnail for Facebook Reel %s", target["external_id"])
        with db.connect() as conn:
            conn.execute("UPDATE job_targets SET error='', updated_at=? WHERE id=?", (now_str, target["id"]))
    else:
        if "(#4)" in err or "request limit" in err.lower():
            _fb_thumb_backoff_until = now_dt + timedelta(minutes=15)
            log.warning("Meta rate limit (#4) on thumbnail retry; backing off 15 min")
        with db.connect() as conn:
            conn.execute("UPDATE job_targets SET error=?, updated_at=? WHERE id=?", (err, now_str, target["id"]))
    return True


def _run_loop() -> None:
    log.info("Publish worker started")
    while not _stop_event.is_set():
        try:
            with _worker_lock:
                job_id = _claim_due_job()
            if job_id:
                log.info("Processing job %s", job_id)
                process_job(job_id)
            if _stop_event.is_set():
                break
            checked_status = _refresh_processing_target()
            retried_thumb = _retry_pending_facebook_thumbnails() if not _stop_event.is_set() else False
            if _auto_loop_tick is not None and not _stop_event.is_set():
                try:
                    _auto_loop_tick()
                except Exception:
                    log.exception("Auto-loop tick error")
            if not job_id and not checked_status and not retried_thumb:
                _stop_event.wait(2)
        except Exception:
            log.exception("Worker loop error")
            _stop_event.wait(3)
    log.info("Publish worker stopped")


def start_worker() -> None:
    global _worker_thread
    if _worker_thread and _worker_thread.is_alive():
        return
    _stop_event.clear()
    _worker_thread = threading.Thread(target=_run_loop, name="shorts-publish-worker", daemon=True)
    _worker_thread.start()


def stop_worker() -> None:
    _stop_event.set()
    if _worker_thread and _worker_thread.is_alive():
        _worker_thread.join(timeout=5)
