from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "Shorts Manager"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = Path(os.environ.get(
    "SHORTS_MANAGER_HOME",
    Path.home() / "Library" / "Application Support" / "ShortsManager"
)).expanduser()
VIDEO_DIR = APP_DIR / "videos"
CHANNELS_VIDEO_ROOT = Path(os.environ.get(
    "SHORTS_MANAGER_VIDEOS_ROOT",
    PROJECT_ROOT / "videos",
)).expanduser()
DB_PATH = APP_DIR / "shorts_manager.sqlite3"
HOST = "127.0.0.1"
PORT = int(os.environ.get("SHORTS_MANAGER_PORT", "8765"))
MAX_UPLOAD_BYTES = int(os.environ.get("SHORTS_MANAGER_MAX_UPLOAD", str(4 * 1024**3)))
DEFAULT_META_VERSION = "v27.0"

APP_DIR.mkdir(parents=True, exist_ok=True)
VIDEO_DIR.mkdir(parents=True, exist_ok=True)
CHANNELS_VIDEO_ROOT.mkdir(parents=True, exist_ok=True)
