from __future__ import annotations

import json
import subprocess
from pathlib import Path


def probe_video(path: Path) -> dict:
    """Read duration and dimensions through ffprobe; gracefully fall back if missing."""
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height:format=duration",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, timeout=20, check=True,
        )
        data = json.loads(result.stdout or "{}")
        stream = (data.get("streams") or [{}])[0]
        duration = (data.get("format") or {}).get("duration")
        return {
            "duration": float(duration) if duration else None,
            "width": int(stream["width"]) if stream.get("width") else None,
            "height": int(stream["height"]) if stream.get("height") else None,
        }
    except (FileNotFoundError, subprocess.SubprocessError, ValueError, KeyError, json.JSONDecodeError):
        return {"duration": None, "width": None, "height": None}
