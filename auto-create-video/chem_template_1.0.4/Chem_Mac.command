#!/bin/bash
# Bấm đúp file này trên macOS.
# Lần đầu: tự kiểm tra/cài Python + FFmpeg + thư viện (.venv).
# Các lần sau: mở thẳng Bảng điều khiển Web tại http://127.0.0.1:8765
cd "$(dirname "$0")" || exit 1
export PYTHONUTF8=1
pause_exit() { echo; read -n 1 -s -r -p "Nhan phim bat ky de dong cua so..."; echo; exit "${1:-0}"; }
fail() { echo; echo "LOI: $*"; pause_exit 1; }
py_ok() { command -v python3 >/dev/null 2>&1 && python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; }
load_brew() { for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [ -x "$b" ] && eval "$("$b" shellenv)"; done; }

if [ ! -f .setup_done ]; then
  echo "== Lan dau chay: kiem tra va cai dat moi truong (Python + FFmpeg) =="
  load_brew
  need=""
  command -v ffmpeg >/dev/null 2>&1 || need="$need ffmpeg"
  py_ok || need="$need python"
  if [ -n "$need" ]; then
    echo "Can cai them:$need"
    if ! command -v brew >/dev/null 2>&1; then
      read -r -p "Chua co Homebrew. Cai Homebrew ngay? (y/n) " a
      [ "$a" = "y" ] || fail "Hay cai Homebrew tu https://brew.sh roi chay lai file nay."
      /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" || fail "Cai Homebrew that bai."
      load_brew
    fi
    brew install $need || fail "brew install that bai."
    load_brew
  fi
  py_ok || fail "Khong tim thay Python 3.9 tro len."
  [ -d .venv ] || python3 -m venv .venv || fail "Khong tao duoc moi truong ao .venv."
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -r requirements.txt || fail "Cai thu vien Python that bai (kiem tra internet)."
  touch .setup_done
  echo "== Cai dat xong =="
fi
load_brew
echo "== Dang khoi dong Bang dieu khien Web (Ctrl+C de dung) =="
.venv/bin/python render.py web
pause_exit 0
