#!/usr/bin/env python3
"""Bảng điều khiển web cho template: xem, sửa nội dung, viết lời đọc, tạo giọng, render video.

Chạy:  python render.py web            (mở http://127.0.0.1:8765)
Chỉ dùng thư viện chuẩn. Máy chủ chỉ nghe ở 127.0.0.1 (không mở ra mạng), mọi việc nặng (kiểm tra, tạo giọng,
render) chạy bằng chính `python render.py ...` trong một hàng đợi, mỗi lần một việc.
"""
import glob, hashlib, json, mimetypes, os, platform, queue, re, shutil, signal, subprocess, sys, threading, time, urllib.parse, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ELEM_DIR, DEFAULT_OUT_DIR, WORK_DIR = (os.path.join(HERE, d) for d in ("elements", "out", "work"))
WEB_DIR, CONFIG = os.path.join(HERE, "web"), os.path.join(HERE, "config.json")
ERR_FILE = os.path.join(WORK_DIR, "elem_errors.json")
LANGS = ("vi", "en")
SCENES = ("intro", "atom", "table", "compound", "reaction", "facts")
ENGINES = ("edge", "espeak", "command", "files", "mock")
mimetypes.add_type("text/plain; charset=utf-8", ".srt")
mimetypes.add_type("text/plain; charset=utf-8", ".md")


def read_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def get_out_dir():
    try:
        raw = str(read_json(CONFIG).get("output_dir") or "").strip()
    except Exception:
        raw = ""
    if not raw:
        return DEFAULT_OUT_DIR
    p = os.path.expanduser(raw)
    return p if os.path.isabs(p) else os.path.abspath(os.path.join(HERE, p))


def file_roots():
    return {"out": get_out_dir(), "work": WORK_DIR}


def write_json_atomic(p, obj):
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1); f.write("\n")
    os.replace(tmp, p)


def slug(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "element"


def elem_files():
    out = {}
    for p in sorted(glob.glob(os.path.join(ELEM_DIR, "*.json"))):
        try:
            out[read_json(p)["z"]] = p
        except Exception:
            pass
    return out


def elem_out_dir(z, name_en):
    return os.path.join(get_out_dir(), f"{z:02d}_{name_en.lower()}")


def out_files(z, name_en, lang):
    base = os.path.join(elem_out_dir(z, name_en), lang, f"{z:02d}_{name_en.lower()}")
    return base + ".mp4", base + ".srt"


def file_info(p):
    if not os.path.exists(p):
        return None
    roots = file_roots()
    ap = os.path.abspath(p)
    root = next(k for k, v in roots.items() if ap.startswith(os.path.abspath(v) + os.sep))
    rel = os.path.relpath(ap, os.path.abspath(roots[root])).replace(os.sep, "/")
    st = os.stat(p)
    return dict(url=f"/files/{root}/{urllib.parse.quote(rel)}", size=st.st_size, mtime=int(st.st_mtime))


def read_errors():
    try:
        return read_json(ERR_FILE) if os.path.exists(ERR_FILE) else {}
    except Exception:
        return {}


def update_errors_from_job(args, lines, rc):
    errs = read_errors()
    changed = False
    target = args[1] if len(args) > 1 else ""
    # Ghi nhận các nguyên tố báo lỗi trong log
    for ln in lines:
        m = re.match(r"LỖI(?:\s+\w+)?\s+(\d+)\b.*?:?\s*(.*)", ln)
        if m:
            errs[str(int(m.group(1)))] = (m.group(2) or ln).strip()[:200]
            changed = True
        m_ok = re.search(r"(?:==> Hoàn tất trọn bộ:|xong\s+.*?[/\\])(\d{2,3})_", ln)
        if m_ok:
            k = str(int(m_ok.group(1)))
            if k in errs:
                errs.pop(k, None)
                changed = True
    if target.isdigit():
        k = str(int(target))
        if rc == 0 and k in errs:
            errs.pop(k, None)
            changed = True
        elif rc != 0 and k not in errs:
            tail = next((ln for ln in reversed(lines) if ln.strip() and not ln.startswith("[kết thúc")), "Lỗi khi chạy job")
            errs[k] = tail[:200]
            changed = True
    if changed:
        os.makedirs(WORK_DIR, exist_ok=True)
        write_json_atomic(ERR_FILE, errs)


class ApiError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg); self.code = code


# ------------------------------------------------------------------ hàng đợi công việc
class Jobs:
    def __init__(self):
        self.items, self.order, self.n = {}, [], 0
        self.lock, self.q = threading.Lock(), queue.Queue()
        threading.Thread(target=self._worker, daemon=True).start()

    def add(self, title, args):
        with self.lock:
            self.n += 1; jid = str(self.n)
            self.items[jid] = dict(id=jid, title=title, args=args, status="queued", log=[], t0=None, t1=None, proc=None, cancel=False)
            self.order.append(jid)
        self.q.put(jid)
        return jid

    def summary(self, j):
        return dict(id=j["id"], title=j["title"], status=j["status"], t0=j["t0"], t1=j["t1"], lines=len(j["log"]))

    def list(self):
        with self.lock:
            return [self.summary(self.items[i]) for i in reversed(self.order[-40:])]

    def log(self, jid, start):
        with self.lock:
            j = self.items.get(jid)
            if not j:
                raise ApiError("không có công việc này", 404)
            return dict(status=j["status"], lines=j["log"][start:], next=len(j["log"]))

    def cancel(self, jid):
        with self.lock:
            j = self.items.get(jid)
            if not j:
                raise ApiError("không có công việc này", 404)
            j["cancel"] = True
            proc = j["proc"]
        if proc and proc.poll() is None:
            try:
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGTERM)
                else:
                    proc.terminate()
            except Exception:
                pass

    def stop_all(self):
        for jid in list(self.items):
            self.cancel(jid)

    def _worker(self):
        while True:
            jid = self.q.get(); j = self.items[jid]
            if j["cancel"]:
                j["status"] = "cancelled"; j["t1"] = time.time(); continue
            j["status"] = "running"; j["t0"] = time.time()
            env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
            try:
                kw = dict(start_new_session=True) if os.name == "posix" else {}
                proc = subprocess.Popen([sys.executable, os.path.join(HERE, "render.py")] + j["args"], cwd=HERE, env=env, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1, **kw)
                j["proc"] = proc
                for line in proc.stdout:
                    j["log"].append(line.rstrip("\n"))
                rc = proc.wait()
                j["status"] = "cancelled" if j["cancel"] else ("done" if rc == 0 else "failed")
                j["log"].append(f"[kết thúc, mã thoát {rc}]")
                if not j["cancel"] and j["args"] and j["args"][0] in ("build", "render", "tts", "thumbs", "script"):
                    update_errors_from_job(j["args"], j["log"], rc)
            except Exception as e:
                j["status"] = "failed"; j["log"].append(f"[lỗi khởi chạy: {e}]")
            j["t1"] = time.time()


JOBS = Jobs()


# ------------------------------------------------------------------ Tự động quét & lặp lại (AutoRunner)
class AutoRunner:
    """Tự động quét khi khởi động: tạo lần lượt các nguyên tố chưa xong, thử lại đến khi hết lỗi, rồi lặp lại mỗi 2 tiếng."""

    def __init__(self):
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.state = "idle"          # idle | scanning | running | retrying | sleeping | paused
        self.pass_num = 0
        self.pending_count = 0
        self.last_scan_at = None
        self.next_scan_at = None
        self.current_job_id = None
        self.note = "Khởi động..."
        self._started = False
        self._force_once = False

    def _cfg(self):
        try:
            c = read_json(CONFIG).get("auto_loop") or {}
        except Exception:
            c = {}
        return dict(
            enabled=bool(c.get("enabled", True)),
            interval_sec=max(60, int(c.get("interval_sec", 7200))),
            retry_delay_sec=max(10, int(c.get("retry_delay_sec", 30))),
            lang=c.get("lang", "all") if c.get("lang") in ("vi", "en", "all") else "all",
        )

    def start(self):
        with self.lock:
            if self._started:
                return
            self._started = True
        threading.Thread(target=self._loop, daemon=True).start()

    def trigger(self):
        prev_scan = self.last_scan_at
        self._force_once = True
        self.wake.set()
        # Chờ luồng nền thức dậy và thực hiện lượt quét (tối đa 1.2s)
        deadline = time.time() + 1.2
        while time.time() < deadline:
            if self.last_scan_at != prev_scan or self.state in ("scanning", "running"):
                break
            time.sleep(0.05)
        st = self.status()
        st["elements"] = api_elements()["elements"]
        return st

    def set_enabled(self, enabled: bool):
        cfg = read_json(CONFIG)
        al = dict(cfg.get("auto_loop") or {})
        al["enabled"] = bool(enabled)
        al.setdefault("interval_sec", 7200)
        al.setdefault("retry_delay_sec", 30)
        al.setdefault("lang", "all")
        cfg["auto_loop"] = al
        write_json_atomic(CONFIG, cfg)
        self.wake.set()
        return self.status()

    def status(self):
        cfg = self._cfg()
        now = time.time()
        with self.lock:
            nxt = self.next_scan_at
            return dict(
                enabled=cfg["enabled"],
                interval_sec=cfg["interval_sec"],
                state=self.state,
                pass_num=self.pass_num,
                pending_count=self.pending_count,
                last_scan_at=self.last_scan_at,
                next_scan_at=nxt,
                next_scan_in=max(0, int(nxt - now)) if nxt else None,
                current_job_id=self.current_job_id,
                note=self.note,
            )

    def _sleep(self, seconds):
        end = time.time() + seconds
        with self.lock:
            self.next_scan_at = end
        self.wake.clear()
        while time.time() < end:
            if self.wake.wait(timeout=min(1.0, max(0.1, end - time.time()))):
                self.wake.clear()
                return True
        return False

    def _wait_jobs_idle(self):
        while True:
            busy = any(j["status"] in ("queued", "running") for j in JOBS.list())
            if not busy:
                return
            time.sleep(1.0)

    def _loop(self):
        time.sleep(2.0)  # chờ HTTP server sẵn sàng
        while True:
            cfg = self._cfg()
            forced = self._force_once
            self._force_once = False
            if not cfg["enabled"] and not forced:
                with self.lock:
                    self.state = "paused"
                    self.next_scan_at = None
                    self.note = "Đã tạm dừng"
                self.wake.wait(timeout=2.0)
                self.wake.clear()
                continue

            with self.lock:
                self.state = "scanning"
                self.next_scan_at = None
                self.note = "Đang quét nguyên tố chưa xong..."
            try:
                els = api_elements()["elements"]
                pending = [e for e in els if e["status"] != "done"]
            except Exception as exc:
                with self.lock:
                    self.state = "retrying"
                    self.note = f"Lỗi khi quét: {exc}"
                self._sleep(cfg["retry_delay_sec"])
                continue

            with self.lock:
                self.last_scan_at = time.time()
                self.pending_count = len(pending)

            if not pending:
                with self.lock:
                    self.pass_num = 0
                    self.state = "sleeping"
                    self.note = f"Đã xong tất cả ({len(els)}/{len(els)})"
                self._sleep(cfg["interval_sec"])
                continue

            # Có nguyên tố chưa xong hoặc bị lỗi -> đợi hàng đợi rảnh rồi chạy 1 lượt build pending
            self._wait_jobs_idle()
            if not self._cfg()["enabled"]:
                continue

            with self.lock:
                self.pass_num += 1
                pnum = self.pass_num
                self.state = "running"
                self.note = f"Đang chạy tự động lượt #{pnum} ({len(pending)} nguyên tố)"
            zlist = ",".join(str(e["z"]) for e in pending)
            args = ["build", zlist, "--lang", cfg["lang"], "--skip-done"]
            jid = JOBS.add(f"auto #{pnum}: build {len(pending)} chưa xong [{cfg['lang']}]", args)
            with self.lock:
                self.current_job_id = jid

            # Chờ job hoàn thành
            while True:
                jlist = {j["id"]: j["status"] for j in JOBS.list()}
                st = jlist.get(jid)
                if st in ("done", "failed", "cancelled", None):
                    break
                time.sleep(1.0)
            with self.lock:
                self.current_job_id = None

            # Quét lại ngay sau lượt chạy
            els_after = api_elements()["elements"]
            rem = [e for e in els_after if e["status"] != "done"]
            with self.lock:
                self.last_scan_at = time.time()
                self.pending_count = len(rem)

            if not rem:
                with self.lock:
                    self.pass_num = 0
                    self.state = "sleeping"
                    self.note = f"Hoàn tất tất cả ({len(els_after)}/{len(els_after)})"
                self._sleep(cfg["interval_sec"])
            else:
                # Vẫn còn nguyên tố chưa xong hoặc lỗi -> chờ ngắn rồi chạy lại (backoff nhẹ tối đa 5 phút nếu lặp nhiều lần)
                delay = min(300, cfg["retry_delay_sec"] * min(pnum, 10))
                with self.lock:
                    self.state = "retrying"
                    self.note = f"Còn {len(rem)} nguyên tố chưa xong/lỗi — thử lại lượt #{pnum + 1}"
                self._sleep(delay)


AUTO = AutoRunner()


def build_args(body):
    cmd = body.get("cmd")
    if cmd not in ("check", "preview", "tts", "render", "script", "thumbs", "build"):
        raise ApiError("lệnh không hợp lệ")
    target = str(body.get("target", "all"))
    if target not in ("all", "pending") and not re.match(r"^\d+(,\d+)*$", target):
        raise ApiError("nguyên tố không hợp lệ")
    lang = body.get("lang", "all")
    if lang not in ("vi", "en", "all"):
        raise ApiError("ngôn ngữ không hợp lệ")
    args = [cmd, target, "--lang", lang]
    if target == "pending" or body.get("skip_done"):
        args.append("--skip-done")
    if cmd in ("render", "build") and body.get("no_voice"):
        args.append("--no-voice")
    if body.get("engine"):
        if body["engine"] not in ENGINES:
            raise ApiError("engine không hợp lệ")
        args += ["--engine", body["engine"]]
    if body.get("force") and cmd in ("tts", "render", "build"):
        args.append("--force")
    return args


def run_sync(args, timeout=120):
    r = subprocess.run([sys.executable, os.path.join(HERE, "render.py")] + args, cwd=HERE, capture_output=True, timeout=timeout,
                       env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


# ------------------------------------------------------------------ API
def api_elements():
    out = []
    errs = read_errors()
    for z, p in elem_files().items():
        e = read_json(p)
        item = dict(z=z, symbol=e.get("symbol", ""), name_vi=e.get("name_vi", ""), name_en=e.get("name_en", ""), file=os.path.basename(p))
        for lang in LANGS:
            v, s = out_files(z, e.get("name_en", ""), lang)
            tts = glob.glob(os.path.join(WORK_DIR, "tts", lang, f"{z:02d}_*.wav"))
            item[lang] = dict(video=os.path.exists(v), srt=os.path.exists(s), voice=len(tts))
        err_msg = errs.get(str(z))
        if item["vi"]["video"] and item["en"]["video"]:
            item["status"] = "done"
            item["error"] = None
        elif err_msg:
            item["status"] = "error"
            item["error"] = err_msg
        else:
            item["status"] = "todo"
            item["error"] = None
        out.append(item)
    return dict(elements=out)


def get_path(z):
    p = elem_files().get(z)
    if not p:
        raise ApiError("không có nguyên tố này", 404)
    return p


def validate_element(e, z=None):
    if not isinstance(e, dict):
        raise ApiError("JSON phải là một đối tượng")
    for k in ("z", "symbol", "name_vi", "name_en", "shells", "group", "period", "compound", "reaction", "facts", "captions", "intro"):
        if k not in e:
            raise ApiError(f"thiếu khoá {k!r}")
    if not isinstance(e["z"], int) or (z is not None and e["z"] != z):
        raise ApiError("số hiệu z không được đổi")
    if not isinstance(e["name_en"], str) or not e["name_en"].strip():
        raise ApiError("name_en không được để trống")


def save_element(z, body):
    p = get_path(z); body.pop("_path", None); validate_element(body, z)
    os.makedirs(os.path.join(WORK_DIR, "backup"), exist_ok=True)
    shutil.copy2(p, os.path.join(WORK_DIR, "backup", f"{z:02d}_{int(time.time() * 1000)}.json"))
    new_p = os.path.join(ELEM_DIR, f"{z:02d}_{slug(body['name_en'])}.json")
    write_json_atomic(new_p, body)
    if os.path.abspath(new_p) != os.path.abspath(p):
        os.remove(p)
    return dict(ok=True, file=os.path.basename(new_p))


def new_element(body):
    z, src = int(body.get("z", 0)), int(body.get("source", 0))
    if z <= 0 or z in elem_files():
        raise ApiError("số hiệu z không hợp lệ hoặc đã tồn tại")
    e = read_json(get_path(src))
    for k in ("symbol", "name_vi", "name_en"):
        if not str(body.get(k, "")).strip():
            raise ApiError(f"thiếu {k}")
        e[k] = str(body[k]).strip()
    e["z"] = z; e.pop("next", None); e.pop("narration", None)
    path = os.path.join(ELEM_DIR, f"{z:02d}_{slug(e['name_en'])}.json")
    write_json_atomic(path, e)
    return dict(ok=True, z=z)


def api_outputs(z):
    e = read_json(get_path(z))
    odir = elem_out_dir(z, e["name_en"])
    out = dict(out_dir=odir, out_dir_exists=os.path.isdir(odir))
    for lang in LANGS:
        v, s = out_files(z, e["name_en"], lang)
        ldir = os.path.join(odir, lang)
        p_md = os.path.join(ldir, "dang_video.md")
        out[lang] = dict(
            video=file_info(v),
            srt=file_info(s),
            thumb_doc=file_info(os.path.join(ldir, "thumb_doc.png")),
            thumb_ngang=file_info(os.path.join(ldir, "thumb_ngang.png")),
            post=open(p_md, encoding="utf-8").read() if os.path.exists(p_md) else None,
            post_file=file_info(p_md),
        )
    out["previews"] = {lang: [file_info(os.path.join(WORK_DIR, f"preview_{z:02d}_{lang}_{k}.png")) for k in range(2)] for lang in LANGS}
    out["voice"] = {lang: {sid: file_info(os.path.join(WORK_DIR, "tts", lang, f"{z:02d}_{sid}.wav")) for sid in SCENES} for lang in LANGS}
    return out


def api_open_folder(z):
    e = read_json(get_path(z))
    odir = elem_out_dir(z, e["name_en"])
    if not os.path.isdir(odir):
        os.makedirs(odir, exist_ok=True)
    if platform.system() == "Darwin":
        subprocess.Popen(["open", odir])
    elif platform.system() == "Windows":
        os.startfile(odir)
    else:
        subprocess.Popen(["xdg-open", odir])
    return dict(ok=True, path=odir)


def api_narration(z):
    get_path(z)
    rc, out, err = run_sync(["narration", str(z)])
    if rc != 0:
        raise ApiError((err or out).strip()[-600:] or "lỗi khi đọc lời đọc", 500)
    return json.loads(out)


def api_script(z):
    e = read_json(get_path(z)); p = os.path.join(elem_out_dir(z, e["name_en"]), "kich_ban.md")
    return dict(text=open(p, encoding="utf-8").read() if os.path.exists(p) else None)


def api_config_put(body):
    if not isinstance(body, dict):
        raise ApiError("config phải là đối tượng")
    for lang, c in (body.get("tts") or {}).items():
        if lang not in LANGS or c.get("engine") not in ENGINES:
            raise ApiError("cấu hình tts không hợp lệ")
    od = str(body.get("output_dir") or "").strip()
    if od:
        p = os.path.expanduser(od)
        p = p if os.path.isabs(p) else os.path.abspath(os.path.join(HERE, p))
        try:
            os.makedirs(p, exist_ok=True)
        except Exception as e:
            raise ApiError(f"Không tạo/truy cập được thư mục đầu ra: {e}")
        body["output_dir"] = p
    else:
        body.pop("output_dir", None)
    write_json_atomic(CONFIG, body)
    return dict(ok=True, output_dir=get_out_dir())


def api_pick_folder():
    """Mở hộp thoại chọn thư mục gốc của hệ điều hành (macOS Finder)."""
    if platform.system() == "Darwin":
        r = subprocess.run(
            ["osascript", "-e", 'POSIX path of (choose folder with prompt "Chọn thư mục lưu đầu ra (Output)")'],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            return dict(cancelled=True)
        return dict(cancelled=False, path=r.stdout.strip().rstrip("/"))
    raise ApiError("Chức năng mở hộp thoại chọn thư mục hiện hỗ trợ macOS; trên HĐH khác hãy dán trực tiếp đường dẫn.", 400)


_VOICES_CACHE = None


def api_voices(refresh=False):
    global _VOICES_CACHE
    if _VOICES_CACHE is not None and not refresh:
        return _VOICES_CACHE
    try:
        import asyncio, edge_tts
    except ImportError:
        raise ApiError("Chưa cài thư viện edge-tts", 503)
    try:
        async def fetch():
            return await asyncio.wait_for(edge_tts.list_voices(), timeout=15)
        raw = asyncio.run(fetch())
    except Exception as e:
        raise ApiError(f"Không tải được danh sách giọng từ edge-tts: {e}", 502)

    def fmt(v):
        g = "Nữ" if v.get("Gender") == "Female" else ("Nam" if v.get("Gender") == "Male" else v.get("Gender", ""))
        pers = ", ".join((v.get("VoiceTag") or {}).get("VoicePersonalities") or [])
        return dict(id=v["ShortName"], gender=g, locale=v.get("Locale", ""), style=pers)

    vi = sorted((fmt(v) for v in raw if v.get("Locale", "").startswith("vi-")), key=lambda x: x["id"])
    en_prio = {"en-US": 0, "en-GB": 1, "en-AU": 2, "en-CA": 3}
    en = sorted(
        (fmt(v) for v in raw if v.get("Locale", "").startswith("en-")),
        key=lambda x: (en_prio.get(x["locale"], 9), x["locale"], x["id"]),
    )
    _VOICES_CACHE = dict(vi=vi, en=en)
    return _VOICES_CACHE


PREVIEW_SAMPLE = {
    "vi": "Hiđro, ký hiệu H, là nguyên tố số một và là nguyên tố nhẹ nhất vũ trụ.",
    "en": "Hydrogen, symbol H, is element number one and the lightest element in the universe.",
}


def api_voice_preview(body):
    lang = body.get("lang", "vi")
    if lang not in LANGS:
        raise ApiError("ngôn ngữ không hợp lệ")
    voice = str(body.get("voice") or "").strip()
    if not voice:
        raise ApiError("chưa chọn mã giọng")
    rate = str(body.get("rate") or "+0%").strip() or "+0%"
    text = str(body.get("text") or PREVIEW_SAMPLE[lang]).strip()[:300]
    try:
        import asyncio, edge_tts
    except ImportError:
        raise ApiError("Chưa cài thư viện edge-tts", 503)
    pdir = os.path.join(WORK_DIR, "voice_preview")
    os.makedirs(pdir, exist_ok=True)
    key = hashlib.sha1(f"{voice}|{rate}|{text}".encode("utf-8")).hexdigest()[:16]
    out = os.path.join(pdir, f"{key}.mp3")
    if not os.path.exists(out) or os.path.getsize(out) < 512:
        tmp = out + ".tmp.mp3"
        try:
            async def go():
                await asyncio.wait_for(edge_tts.Communicate(text, voice, rate=rate).save(tmp), timeout=20)
            asyncio.run(go())
            os.replace(tmp, out)
        except Exception as e:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise ApiError(f"Không tạo được mẫu nghe thử: {e}", 502)
    return dict(url=f"/files/work/voice_preview/{key}.mp3", voice=voice, rate=rate)


# ------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "ChemWeb/1.0"

    def log_message(self, *a):
        pass

    def guard(self):
        """Chỉ nhận yêu cầu từ chính máy này: chặn DNS rebinding (Host) và trang web lạ gọi sang (Origin)."""
        if self.headers.get("Host", "").split(":")[0] not in ("localhost", "127.0.0.1"):
            raise ApiError("Host không hợp lệ", 403)
        o = self.headers.get("Origin")
        if o and urllib.parse.urlparse(o).hostname not in ("localhost", "127.0.0.1"):
            raise ApiError("Origin không hợp lệ", 403)

    def send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(data)

    def body(self):
        if "application/json" not in self.headers.get("Content-Type", ""):
            raise ApiError("cần Content-Type: application/json", 415)
        n = int(self.headers.get("Content-Length", 0))
        if n > 5_000_000:
            raise ApiError("dữ liệu quá lớn", 413)
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise ApiError("JSON không hợp lệ")

    def serve_file(self, path):
        size = os.path.getsize(path); ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        start, end, code = 0, size - 1, 200
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):
            a, b = m.groups()
            if a == "":
                start = max(0, size - int(b))
            else:
                start = int(a); end = min(end, int(b)) if b else end
            code = 206
        if start > end or start >= size:
            self.send_response(416); self.send_header("Content-Range", f"bytes */{size}"); self.end_headers(); return
        self.send_response(code)
        self.send_header("Content-Type", ctype); self.send_header("Accept-Ranges", "bytes"); self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-cache")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start); left = end - start + 1
                while left > 0:
                    chunk = f.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk); left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def route(self, method):
        self.guard()
        u = urllib.parse.urlparse(self.path); path = urllib.parse.unquote(u.path); qs = urllib.parse.parse_qs(u.query)
        if method == "GET" and path in ("/", "/index.html"):
            return self.serve_file(os.path.join(WEB_DIR, "index.html"))
        m = re.match(r"/files/(out|work)/(.+)$", path)
        if method == "GET" and m:
            root = os.path.realpath(file_roots()[m.group(1)]); p = os.path.realpath(os.path.join(root, m.group(2)))
            if not p.startswith(root + os.sep) or not os.path.isfile(p):
                raise ApiError("không có file", 404)
            return self.serve_file(p)
        if not path.startswith("/api/"):
            raise ApiError("không tìm thấy", 404)
        if method == "GET":
            if path == "/api/elements": return self.send_json(api_elements())
            if path == "/api/config": return self.send_json(read_json(CONFIG))
            if path == "/api/voices": return self.send_json(api_voices(qs.get("refresh", ["0"])[0] == "1"))
            if path == "/api/auto": return self.send_json(AUTO.status())
            if path == "/api/jobs": return self.send_json(dict(jobs=JOBS.list()))
            if (m := re.match(r"/api/jobs/(\d+)$", path)): return self.send_json(JOBS.log(m.group(1), int(qs.get("from", ["0"])[0])))
            if (m := re.match(r"/api/element/(\d+)$", path)): return self.send_json(read_json(get_path(int(m.group(1)))))
            if (m := re.match(r"/api/outputs/(\d+)$", path)): return self.send_json(api_outputs(int(m.group(1))))
            if (m := re.match(r"/api/narration/(\d+)$", path)): return self.send_json(api_narration(int(m.group(1))))
            if (m := re.match(r"/api/script/(\d+)$", path)): return self.send_json(api_script(int(m.group(1))))
        else:
            b = self.body()
            if method == "PUT" and (m := re.match(r"/api/element/(\d+)$", path)): return self.send_json(save_element(int(m.group(1)), b))
            if method == "PUT" and path == "/api/config": return self.send_json(api_config_put(b))
            if method == "POST":
                if path == "/api/element/new": return self.send_json(new_element(b))
                if path == "/api/jobs":
                    args = build_args(b)
                    title = f"{b['cmd']} {b.get('target', 'all')} [{b.get('lang', 'all')}]" + (" · không giọng" if b.get("no_voice") else "")
                    return self.send_json(dict(id=JOBS.add(title, args)))
                if path == "/api/check":
                    rc, out, err = run_sync(["check", str(b.get("target", "all")), "--lang", "all"])
                    return self.send_json(dict(ok=rc == 0, lines=(out + err).strip().split("\n")))
                if (m := re.match(r"/api/jobs/(\d+)/cancel$", path)):
                    JOBS.cancel(m.group(1)); return self.send_json(dict(ok=True))
                if (m := re.match(r"/api/open_folder/(\d+)$", path)):
                    return self.send_json(api_open_folder(int(m.group(1))))
                if path == "/api/voice_preview":
                    return self.send_json(api_voice_preview(b))
                if path == "/api/pick_folder":
                    return self.send_json(api_pick_folder())
                if path == "/api/auto/trigger":
                    return self.send_json(AUTO.trigger())
                if path == "/api/auto/toggle":
                    return self.send_json(AUTO.set_enabled(bool(b.get("enabled", True))))
        raise ApiError("không tìm thấy", 404)

    def handle_any(self, method):
        try:
            self.route(method)
        except ApiError as e:
            self.send_json(dict(error=str(e)), e.code)
        except Exception as e:
            self.send_json(dict(error=f"lỗi máy chủ: {e}"), 500)

    def do_GET(self): self.handle_any("GET")
    def do_POST(self): self.handle_any("POST")
    def do_PUT(self): self.handle_any("PUT")


def serve(port=8787, open_browser=True):
    for d in (get_out_dir(), WORK_DIR):
        os.makedirs(d, exist_ok=True)
    AUTO.start()
    srv = None
    for p in range(port, port + 20):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            port = p
            break
        except OSError:
            continue
    if srv is None:
        raise RuntimeError(f"Không tìm được cổng trống từ {port} đến {port + 19}")
    url = f"http://127.0.0.1:{port}/"
    print(f"Bảng điều khiển: {url}   (Ctrl+C để dừng)", flush=True)
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        JOBS.stop_all(); srv.server_close()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Hoá Học 30 Giây — Web Server")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    serve(a.port, not a.no_browser)
