#!/bin/bash
# Quản lý Web Server cho Hoá Học 30 Giây (v1.0.4)
# Dùng:
#   ./run.sh          (hoặc ./run.sh start)  -> bật server chạy nền & mở web
#   ./run.sh stop                            -> tắt server
#   ./run.sh restart                         -> khởi động lại
#   ./run.sh status                          -> xem trạng thái
#   ./run.sh logs                            -> xem log
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
PORT="${PORT:-8788}"
PID_FILE="$DIR/.server.pid"
URL_FILE="$DIR/.server.url"
LOG_FILE="$DIR/work/server.log"

mkdir -p "$DIR/work"

is_running() {
  [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null
}

current_url() {
  [ -f "$URL_FILE" ] && cat "$URL_FILE" || echo "http://127.0.0.1:$PORT"
}

start_srv() {
  if is_running; then
    echo "Server đang chạy tại: $(current_url) (PID $(cat "$PID_FILE"))"
    return 0
  fi
  if [ ! -x "$DIR/.venv/bin/python" ]; then
    echo "Chưa có .venv, đang cài đặt lần đầu..."
    python3 -m venv "$DIR/.venv"
    "$DIR/.venv/bin/python" -m pip install -q --upgrade pip
    "$DIR/.venv/bin/python" -m pip install -q -r "$DIR/requirements.txt"
  fi
  : >"$LOG_FILE"
  nohup "$DIR/.venv/bin/python" "$DIR/webui.py" --port "$PORT" --no-browser >"$LOG_FILE" 2>&1 </dev/null &
  echo $! >"$PID_FILE"
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
    URL="$(grep -Eo 'http://127\.0\.0\.1:[0-9]+' "$LOG_FILE" 2>/dev/null | head -n 1 || true)"
    if [ -n "$URL" ] && curl -fsS "$URL/api/elements" >/dev/null 2>&1; then
      echo "$URL" >"$URL_FILE"
      echo "Web Server đã sẵn sàng tại: $URL (PID $(cat "$PID_FILE"))"
      return 0
    fi
    sleep 0.25
  done
  echo "Lỗi: server không phản hồi. Xem log tại $LOG_FILE"
  exit 1
}

stop_srv() {
  if is_running; then
    PID="$(cat "$PID_FILE")"
    kill "$PID" 2>/dev/null || true
    rm -f "$PID_FILE" "$URL_FILE"
    echo "Đã tắt server (PID $PID)."
  else
    rm -f "$PID_FILE" "$URL_FILE"
    echo "Server hiện không chạy."
  fi
}

case "${1:-start}" in
  start)
    start_srv
    if [ "${NO_OPEN:-0}" != "1" ] && command -v open >/dev/null 2>&1; then
      open "$(current_url)" >/dev/null 2>&1 || true
    fi
    ;;
  stop)
    stop_srv
    ;;
  restart)
    stop_srv
    start_srv
    ;;
  status)
    if is_running; then
      echo "Đang chạy tại: $(current_url) (PID $(cat "$PID_FILE"))"
    else
      echo "Đã dừng."
    fi
    ;;
  logs)
    tail -n 50 "$LOG_FILE" 2>/dev/null || echo "Chưa có log."
    ;;
  *)
    echo "Dùng: $0 {start|stop|restart|status|logs}"
    exit 1
    ;;
esac
