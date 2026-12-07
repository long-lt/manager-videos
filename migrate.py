#!/usr/bin/env python3
"""Sao lưu (backup) và khôi phục (restore) 100% dữ liệu Shorts Manager khi chuyển máy.

Bao gồm:
- Cơ sở dữ liệu SQLite (shorts_manager.sqlite3) — toàn bộ video, lịch sử đăng, lịch chờ, Auto-Loop.
- Khóa mã hóa tài khoản (.local-encryption-key) — giúp giải mã ngay token YouTube/Facebook không cần đăng nhập lại.
- Tệp cấu hình OAuth (.env) nếu có.
- Tự động cập nhật lại tiền tố đường dẫn thư mục dự án khi đường dẫn trên máy mới khác máy cũ.

Cách dùng:
  # Trên máy cũ (xuất gói backup):
  .venv/bin/python migrate.py backup
  .venv/bin/python migrate.py backup ~/Desktop/my-backup.zip

  # Trên máy mới (sau khi git clone & cài .venv):
  .venv/bin/python migrate.py restore ~/Desktop/my-backup.zip
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet

from app.config import APP_DIR, DB_PATH, PROJECT_ROOT
from app.security import _get_or_create_key

PATH_COLUMNS: list[tuple[str, list[str]]] = [
    ("video_folders", ["path"]),
    ("accounts", ["folder_path"]),
    ("videos", ["path", "folder_path", "thumbnail_path", "publish_md_path"]),
    ("jobs", ["selected_video_path", "selected_thumbnail_path"]),
]
JSON_PATH_COLUMNS: list[tuple[str, list[str]]] = [
    ("videos", ["video_files_json", "thumbnail_files_json"]),
]


def _chmod_600(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _replace_prefix(value: str, old_root: str, new_root: str) -> str:
    if not value or not old_root or old_root == new_root:
        return value
    old_clean = old_root.rstrip("/\\")
    new_clean = new_root.rstrip("/\\")
    if value == old_clean:
        return new_clean
    if value.startswith(old_clean + "/") or value.startswith(old_clean + "\\"):
        rest = value[len(old_clean) + 1 :]
        return str(Path(new_clean) / Path(rest.replace("\\", "/")))
    return value


def _remap_db_paths(db_path: Path, old_root: str, new_root: str) -> int:
    if not old_root or old_root.rstrip("/\\") == new_root.rstrip("/\\"):
        return 0
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    changed = 0
    try:
        for table, cols in PATH_COLUMNS:
            existing_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            active_cols = [c for c in cols if c in existing_cols]
            if not active_cols:
                continue
            rows = conn.execute(f"SELECT id, {', '.join(active_cols)} FROM {table}").fetchall()
            for r in rows:
                updates = {}
                for c in active_cols:
                    old_val = r[c] or ""
                    new_val = _replace_prefix(old_val, old_root, new_root)
                    if new_val != old_val:
                        updates[c] = new_val
                if updates:
                    set_sql = ", ".join(f"{c}=?" for c in updates)
                    conn.execute(
                        f"UPDATE {table} SET {set_sql} WHERE id=?",
                        (*updates.values(), r["id"]),
                    )
                    changed += len(updates)

        for table, cols in JSON_PATH_COLUMNS:
            existing_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            active_cols = [c for c in cols if c in existing_cols]
            if not active_cols:
                continue
            rows = conn.execute(f"SELECT id, {', '.join(active_cols)} FROM {table}").fetchall()
            for r in rows:
                updates = {}
                for c in active_cols:
                    raw = r[c] or ""
                    if not raw:
                        continue
                    try:
                        items = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(items, list):
                        continue
                    mod = False
                    for item in items:
                        if isinstance(item, dict) and isinstance(item.get("path"), str):
                            np = _replace_prefix(item["path"], old_root, new_root)
                            if np != item["path"]:
                                item["path"] = np
                                mod = True
                    if mod:
                        updates[c] = json.dumps(items, ensure_ascii=False)
                if updates:
                    set_sql = ", ".join(f"{c}=?" for c in updates)
                    conn.execute(
                        f"UPDATE {table} SET {set_sql} WHERE id=?",
                        (*updates.values(), r["id"]),
                    )
                    changed += len(updates)

        conn.commit()
    finally:
        conn.close()
    return changed


def _verify_accounts_decrypt(db_path: Path, key_bytes: bytes) -> tuple[int, int]:
    fernet = Fernet(key_bytes)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    total = 0
    ok = 0
    try:
        for r in conn.execute("SELECT id, name, secret_enc FROM accounts"):
            total += 1
            try:
                raw = fernet.decrypt(r["secret_enc"].encode("ascii"))
                json.loads(raw.decode("utf-8"))
                ok += 1
            except Exception as exc:
                print(f"  [CẢNH BÁO] Không giải mã được kênh '{r['name']}': {exc}", file=sys.stderr)
    finally:
        conn.close()
    return ok, total


def cmd_backup(output_arg: str | None) -> int:
    if not DB_PATH.is_file():
        print(f"Lỗi: Không tìm thấy database tại {DB_PATH}", file=sys.stderr)
        return 1

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = Path(output_arg).expanduser().resolve() if output_arg else (PROJECT_ROOT / f"shorts-manager-backup-{stamp}.zip")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    key_bytes = _get_or_create_key()
    env_file = PROJECT_ROOT / ".env"

    with tempfile.TemporaryDirectory() as td:
        snap_db = Path(td) / "shorts_manager.sqlite3"
        src = sqlite3.connect(DB_PATH)
        dst = sqlite3.connect(snap_db)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

        ok_acc, total_acc = _verify_accounts_decrypt(snap_db, key_bytes)

        manifest = {
            "format_version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "project_root": str(PROJECT_ROOT.resolve()),
            "has_env": env_file.is_file(),
            "accounts_verified": ok_acc,
            "accounts_total": total_acc,
        }

        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(snap_db, "shorts_manager.sqlite3")
            zf.writestr(".local-encryption-key", key_bytes.decode("ascii") + "\n")
            if env_file.is_file():
                zf.write(env_file, ".env")
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")

    _chmod_600(out_path)
    size_kb = out_path.stat().st_size / 1024
    print(f"✅ Đã tạo gói backup thành công: {out_path} ({size_kb:.1f} KB)")
    print(f"   - Database: shorts_manager.sqlite3 (đã xác minh giải mã {ok_acc}/{total_acc} kênh)")
    print(f"   - Khóa mã hóa: .local-encryption-key")
    print(f"   - Cấu hình OAuth (.env): {'có' if env_file.is_file() else 'không có'}")
    print("⚠️  LƯU Ý BẢO MẬT: File zip này chứa khóa giải mã & token kênh — chỉ copy trực tiếp sang máy mới (AirDrop/USB), KHÔNG đẩy lên Git!")
    return 0


def cmd_restore(zip_arg: str, *, target_app_dir: Path | None = None, target_project_root: Path | None = None) -> int:
    zip_path = Path(zip_arg).expanduser().resolve()
    if not zip_path.is_file():
        print(f"Lỗi: Không tìm thấy file backup tại {zip_path}", file=sys.stderr)
        return 1

    app_dir = (target_app_dir or APP_DIR).expanduser().resolve()
    proj_root = (target_project_root or PROJECT_ROOT).expanduser().resolve()
    app_dir.mkdir(parents=True, exist_ok=True)

    db_dest = app_dir / "shorts_manager.sqlite3"
    key_dest = app_dir / ".local-encryption-key"
    env_dest = proj_root / ".env"

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        if "shorts_manager.sqlite3" not in names or ".local-encryption-key" not in names:
            print("Lỗi: File backup không hợp lệ (thiếu shorts_manager.sqlite3 hoặc .local-encryption-key).", file=sys.stderr)
            return 1

        manifest = {}
        if "manifest.json" in names:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        if db_dest.exists():
            bak = app_dir / f"shorts_manager.sqlite3.bak-{stamp}"
            shutil.copy2(db_dest, bak)
            print(f"ℹ️  Đã sao lưu database hiện có sang: {bak}")

        with zf.open("shorts_manager.sqlite3") as src, db_dest.open("wb") as dst:
            shutil.copyfileobj(src, dst)

        key_bytes = zf.read(".local-encryption-key").strip()
        key_dest.write_bytes(key_bytes + b"\n")
        _chmod_600(key_dest)

        restored_env = False
        if ".env" in names:
            if env_dest.exists():
                shutil.copy2(env_dest, proj_root / f".env.bak-{stamp}")
            with zf.open(".env") as src, env_dest.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            _chmod_600(env_dest)
            restored_env = True

    old_root = str(manifest.get("project_root") or "")
    remapped = _remap_db_paths(db_dest, old_root, str(proj_root))
    ok_acc, total_acc = _verify_accounts_decrypt(db_dest, key_bytes)

    print(f"✅ Đã restore hoàn tất vào: {app_dir}")
    print(f"   - Database: {db_dest}")
    print(f"   - Khóa mã hóa: {key_dest} (đã xác minh giải mã {ok_acc}/{total_acc} tài khoản)")
    if restored_env:
        print(f"   - Cấu hình OAuth: {env_dest}")
    if remapped:
        print(f"   - Đã tự động chuyển {remapped} đường dẫn từ '{old_root}' → '{proj_root}'")
    else:
        print(f"   - Đường dẫn thư mục khớp với máy cũ ({proj_root})")
    print("👉 Bây giờ bạn chỉ cần chạy ./run.sh (hoặc bấm đúp 'Start Shorts Manager.command') là dùng ngay không cần đăng nhập lại!")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Backup & Restore 100% dữ liệu Shorts Manager khi chuyển máy.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bak = sub.add_parser("backup", help="Xuất file .zip gồm DB + khóa mã hóa + .env")
    p_bak.add_argument("output", nargs="?", default=None, help="Đường dẫn file .zip đầu ra (mặc định tạo ở thư mục gốc)")

    p_res = sub.add_parser("restore", help="Khôi phục từ file .zip sang máy mới (tự đổi đường dẫn)")
    p_res.add_argument("backup_zip", help="Đường dẫn tới file backup .zip")

    args = parser.parse_args()
    if args.cmd == "backup":
        return cmd_backup(args.output)
    return cmd_restore(args.backup_zip)


if __name__ == "__main__":
    raise SystemExit(main())
