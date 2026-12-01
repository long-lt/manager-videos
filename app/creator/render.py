#!/usr/bin/env python3
"""TEMPLATE video giải thích 1 nguyên tố hoá học, SONG NGỮ vi/en: 1080x1920, 30fps, ~30-40 giây, có giọng đọc (TTS).

Mỗi nguyên tố = 1 file JSON trong thư mục elements/ (phần tiếng Việt ở gốc, phần tiếng Anh trong khoá "en").
Từ JSON này script vừa render video (2 ngôn ngữ) vừa sinh kịch bản chi tiết (.md) nên video và kịch bản luôn khớp nhau.

Cách dùng (--lang vi|en|all, mặc định all = làm cả hai bản):
    python render.py check [N|all]             # kiểm tra JSON: font, độ dài chữ, còn sót chữ Việt trong bản EN
    python render.py preview N [--lang en]     # ảnh xem trước cho nguyên tố số N          -> work/
    python render.py tts N|all [--lang en]     # chỉ tạo giọng đọc (cache trong work/tts)
    python render.py render N|all [--lang en]  # tạo giọng đọc nếu thiếu rồi render video  -> out/vi, out/en
    python render.py render N --no-voice       # chỉ hiệu ứng âm thanh, không giọng đọc
    python render.py script N|all              # sinh kịch bản chi tiết (kèm lời đọc VI/EN) -> kich_ban/
    thêm --engine mock|edge|espeak|command|files để ghi đè engine TTS trong config.json
"""
import argparse, glob, hashlib, json, math, os, random, re, subprocess, sys, wave
from functools import lru_cache
from multiprocessing import Pool

import numpy as np
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ELEM_DIR, WORK_DIR = os.path.join(HERE, "elements"), os.path.join(HERE, "work")
CFG = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))


def resolve_out_dir(cfg=None):
    raw = str((CFG if cfg is None else cfg).get("output_dir") or "").strip()
    if not raw:
        return os.path.join(HERE, "out")
    p = os.path.expanduser(raw)
    return p if os.path.isabs(p) else os.path.abspath(os.path.join(HERE, p))


OUT_DIR = resolve_out_dir()
for _d in (OUT_DIR, WORK_DIR):
    os.makedirs(_d, exist_ok=True)


def elem_out_dir(el):
    """Thư mục đầu ra riêng cho từng nguyên tố: <OUT_DIR>/NN_tenanh/"""
    return os.path.join(OUT_DIR, f"{el['z']:02d}_{el['name_en'].lower()}")

# ------------------------------------------------------------------ ngôn ngữ (vi / en)
LANGS = ("vi", "en")
LANG = "vi"                  # ngôn ngữ đang dựng, đặt bằng set_lang()
VOICE_ON = False             # có chèn giọng đọc hay không, đặt bằng set_voice()
TTS_ENGINE_OVERRIDE = None   # đặt bằng --engine trên dòng lệnh (mock, edge, espeak, command, files)
SCENE_IDS = ("intro", "atom", "table", "compound", "reaction", "facts")
VOICE_LEAD, VOICE_TAIL, MAX_STRETCH = 0.3, 0.45, 1.6   # giây: lời đọc vào trễ, chừa cuối cảnh, hệ số kéo giãn cảnh tối đa
CPS = {"vi": 17.0, "en": 14.0}                           # ký tự/giây, chỉ là ước lượng cho `check` và engine mock
VI_RE = re.compile("[àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ]", re.I)


def set_lang(lang):
    global LANG
    LANG = lang


def set_voice(on):
    global VOICE_ON
    VOICE_ON = bool(on)


STR = {
    "vi": dict(
        elem_no="NGUYÊN TỐ SỐ {z}", group_lab="NHÓM {g}", period_lab="CHU KỲ {p}", elem_line="nguyên tố số {z}",
        tag_intro="NGUYÊN TỐ", tag_atom="NGUYÊN TỬ", tag_table="BẢNG TUẦN HOÀN", tag_molecule="PHÂN TỬ", tag_compound="HỢP CHẤT",
        tag_reaction="PHẢN ỨNG", tag_facts="SỰ THẬT",
        l_name="TÊN", l_symbol="KÝ HIỆU", l_atomic="SỐ HIỆU", l_proton="PROTON", l_neutron="NƠTRON", l_electron="ELECTRON",
        l_group="NHÓM", l_period="CHU KỲ", l_type="LOẠI",
        v_name="{vi}  ({en})", v_nuc="{n}  ở hạt nhân", v_none="0  (không có)", v_shell="{n}  ở lớp vỏ: {sh}",
        v_col="{g}  (cột thứ {g})", v_row="{p}  (hàng thứ {p})",
        next_cap="Tiếp theo: {n} ({s})", no_next="Hẹn gặp lại ở nguyên tố tiếp theo", no_rx="không phản ứng",
        n_intro="{name}, ký hiệu {sym}, là nguyên tố số {z}. {cap}.",
        n_atom="Cấu tạo nguyên tử {name}. {cap}.",
        n_table="Trong bảng tuần hoàn, {name} ở nhóm {g}, chu kỳ {p}. {cap}.",
        n_compound="Liên kết hoá học. {cap}.",
        n_reaction="Phản ứng. {cap}.",
        n_facts="Ba sự thật thú vị. {facts} {nxt}",
        n_next="Nhớ bấm thích và đăng ký kênh để đón xem nguyên tố tiếp theo: {n}!",
        n_nonext="Nhớ bấm thích và đăng ký kênh để đón xem nguyên tố tiếp theo nhé!",
    ),
    "en": dict(
        elem_no="ELEMENT {z}", group_lab="GROUP {g}", period_lab="PERIOD {p}", elem_line="element {z}",
        tag_intro="ELEMENT", tag_atom="ATOM", tag_table="PERIODIC TABLE", tag_molecule="MOLECULE", tag_compound="COMPOUND",
        tag_reaction="REACTION", tag_facts="FACTS",
        l_name="NAME", l_symbol="SYMBOL", l_atomic="ATOMIC NUMBER", l_proton="PROTON", l_neutron="NEUTRON", l_electron="ELECTRON",
        l_group="GROUP", l_period="PERIOD", l_type="TYPE",
        v_name="{en}", v_nuc="{n}  in the nucleus", v_none="0  (none)", v_shell="{n}  in shells: {sh}",
        v_col="{g}  (column {g})", v_row="{p}  (row {p})",
        next_cap="Next: {n} ({s})", no_next="See you at the next element", no_rx="no reaction",
        n_intro="{name}, symbol {sym}, is element number {z}. {cap}.",
        n_atom="Inside a {name} atom. {cap}.",
        n_table="On the periodic table, {name} sits in group {g}, period {p}. {cap}.",
        n_compound="Chemical bonding. {cap}.",
        n_reaction="The reaction. {cap}.",
        n_facts="Three quick facts. {facts} {nxt}",
        n_next="Like and subscribe for the next element: {n}!",
        n_nonext="Like and subscribe for the next element!",
    ),
}


def T(key, **kw):
    s = STR[LANG][key]
    return s.format(**kw) if kw else s


def cnt(n, vi, en):
    return f"{n} {vi}" if LANG == "vi" else f"{n} {en}{'' if n == 1 else 's'}"


def ename(d, lang=None):
    """Tên nguyên tố (hoặc dict 'next') theo ngôn ngữ."""
    lang = lang or LANG
    return d["name_en"] if lang == "en" and d.get("name_en") else d["name_vi"]


def etype(el):
    return el["type_en"] if LANG == "en" and el.get("type_en") else el["type_vi"]


def watermark():
    wm = CFG["watermark"]
    return wm.get(LANG, wm.get("vi", "")) if isinstance(wm, dict) else wm


def _merge(a, b):
    out = dict(a)
    for k, v in b.items():
        out[k] = _merge(a[k], v) if isinstance(v, dict) and isinstance(a.get(k), dict) else v
    return out


def localize(raw, lang):
    """JSON gốc -> dữ liệu theo ngôn ngữ. Khoá "en" là phần ghi đè cho bản tiếng Anh (danh sách bị thay cả khối)."""
    base = {k: v for k, v in raw.items() if k not in ("en", "narration")}
    el = _merge(base, raw.get("en", {})) if lang == "en" else base
    el["narration"] = (raw.get("narration") or {}).get(lang, {})
    el["_lang"] = lang
    return el

W, H, FPS, S = 1080, 1920, 30, 2          # S = siêu lấy mẫu (khử răng cưa) cho vùng hoạt ảnh
STAGE_Y, STAGE_H = 545, 705
CX, CY = W // 2, STAGE_H // 2
PANEL_X, PANEL_Y, PANEL_W, PANEL_H, PANEL_PAD = 60, 1262, 960, 360, 34
CAP_Y = 1722

# ------------------------------------------------------------------ màu
PINK, PURPLE, BLUE = (255, 92, 138), (179, 107, 255), (63, 200, 255)
GREEN, YELLOW, ORANGE = (95, 240, 160), (255, 210, 74), (255, 159, 67)
WHITE, DIM = (244, 244, 252), (150, 155, 205)
PANEL_FILL, PANEL_LINE, BG_DARK = (17, 19, 56), (72, 78, 150), (20, 17, 52)
COL = dict(pink=PINK, purple=PURPLE, blue=BLUE, green=GREEN, yellow=YELLOW, orange=ORANGE, white=WHITE, dim=DIM)
# (màu, bán kính) của từng nguyên tử khi vẽ phân tử — hỗ trợ đầy đủ chu kỳ 1–4 (Z = 1..36)
ELEM_STYLE = {
    # Chu kỳ 1–2
    "H": (PINK, 30), "He": (YELLOW, 40), "Li": ((226, 120, 255), 40), "Be": ((150, 232, 110), 38),
    "B": ((255, 168, 120), 36), "C": ((176, 184, 214), 36), "N": ((118, 150, 255), 36), "O": (ORANGE, 40),
    "F": (GREEN, 34), "Ne": ((255, 122, 86), 40),
    # Chu kỳ 3 (Na -> Ar)
    "Na": ((196, 130, 255), 44), "Mg": ((110, 226, 206), 42), "Al": ((175, 200, 225), 40),
    "Si": ((235, 195, 135), 38), "P": ((255, 140, 88), 38), "S": ((255, 230, 80), 40),
    "Cl": ((70, 208, 128), 44), "Ar": ((110, 205, 255), 42),
    # Chu kỳ 4 (K -> Kr)
    "K": ((212, 108, 255), 46), "Ca": ((96, 236, 182), 44), "Sc": ((168, 218, 240), 42),
    "Ti": ((166, 192, 224), 42), "V": ((154, 178, 232), 40), "Cr": ((142, 198, 255), 40),
    "Mn": ((214, 150, 226), 40), "Fe": ((242, 128, 86), 42), "Co": ((112, 158, 248), 40),
    "Ni": ((124, 222, 172), 40), "Cu": ((255, 148, 96), 42), "Zn": ((152, 188, 228), 40),
    "Ga": ((188, 168, 232), 40), "Ge": ((178, 204, 182), 38), "As": ((208, 142, 235), 38),
    "Se": ((255, 182, 74), 40), "Br": ((232, 92, 82), 44), "Kr": ((132, 182, 255), 42),
}

# ------------------------------------------------------------------ font (có fallback cho ký tự thiếu)
FONT_DIR = os.path.join(HERE, "fonts")   # font đóng gói kèm template, ưu tiên dùng trước font hệ thống


def _find(*c):
    for p in c:
        local = os.path.join(FONT_DIR, os.path.basename(p))
        if os.path.exists(local):
            return local
    for p in c:
        if os.path.exists(p):
            return p
    raise FileNotFoundError(c)

INTER_BLACK = _find("/usr/share/fonts/opentype/inter/Inter-Black.otf")
INTER_BOLD = _find("/usr/share/fonts/opentype/inter/Inter-Bold.otf")
MONO_B = _find("/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
               "/usr/share/fonts/truetype/freefont/FreeMonoBold.ttf")
MONO_FB = _find("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf")
FALLBACK = {MONO_B: MONO_FB}


@lru_cache(maxsize=None)
def font(path, size):
    return ImageFont.truetype(path, max(1, int(size)))


@lru_cache(maxsize=None)
def cmap(path):
    return set(TTFont(path).getBestCmap())


@lru_cache(maxsize=8192)
def text_mask(s, path, size):
    prim = font(path, size)
    fb = font(FALLBACK[path], size) if path in FALLBACK else None
    cm = cmap(path)
    runs, cur, curf = [], "", prim
    for ch in s:
        f = prim if (ord(ch) in cm or fb is None) else fb
        if f is not curf and cur:
            runs.append((cur, curf)); cur = ""
        curf = f; cur += ch
    if cur:
        runs.append((cur, curf))
    asc, desc = prim.getmetrics()
    w = sum(f.getlength(r) for r, f in runs)
    pad = int(size * 0.15) + 2
    mask = Image.new("L", (int(math.ceil(w)) + 2 * pad, asc + desc + 2 * pad), 0)
    d = ImageDraw.Draw(mask); x = pad
    for r, f in runs:
        d.text((x, pad + asc), r, font=f, fill=255, anchor="ls"); x += f.getlength(r)
    return mask, w, asc, desc, pad


def text_len(s, path, size):
    return text_mask(s, path, int(size))[1]


def draw_text(img, x, y, s, path, size, fill, anchor="lm"):
    if not s:
        return
    mask, w, asc, desc, pad = text_mask(s, path, int(size))
    ax, ay = anchor[0], anchor[1]
    x0 = x - (0 if ax == "l" else w / 2 if ax == "m" else w) - pad
    base = y + (asc - desc) / 2 if ay == "m" else y
    img.paste(tuple(fill), (int(round(x0)), int(round(base - asc - pad))), mask)


def fit_size(path, s, size, maxw, minsize=22):
    while size > minsize and text_len(s, path, size) > maxw:
        size -= 2
    return size


# ------------------------------------------------------------------ toán học / tiện ích
def lerp(a, b, t): return a + (b - a) * t
def clamp(x, a=0.0, b=1.0): return max(a, min(b, x))
def ease_out(x): x = clamp(x); return 1 - (1 - x) ** 3
def ease_in(x): x = clamp(x); return x ** 3
def ease_io(x): x = clamp(x); return 3 * x * x - 2 * x ** 3
def back(x):
    x = clamp(x); c1 = 1.70158; c3 = c1 + 1
    return 1 + c3 * (x - 1) ** 3 + c1 * (x - 1) ** 2
def mix(c1, c2, t):
    t = clamp(t)
    return tuple(int(lerp(a, b, t)) for a, b in zip(c1, c2))


def spaced(img, cx, cy, s, path, size, fill, tracking, anchor="mm"):
    widths = [text_len(c, path, size) for c in s]
    total = sum(widths) + tracking * (len(s) - 1)
    x0 = cx - total / 2 if anchor[0] == "m" else cx
    for c, w in zip(s, widths):
        draw_text(img, x0, cy, c, path, size, fill, "l" + anchor[1]); x0 += w + tracking
    return total


def blit(dst, src, x, y):
    x, y = int(round(x)), int(round(y))
    sw, sh = src.size; dw, dh = dst.size
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + sw, dw), min(y + sh, dh)
    if x1 <= x0 or y1 <= y0:
        return
    dst.alpha_composite(src.crop((x0 - x, y0 - y, x1 - x, y1 - y)), (x0, y0))


# ------------------------------------------------------------------ nền
def make_bg():
    yy = np.linspace(0, 1, H)[:, None]; xx = np.linspace(-1, 1, W)[None, :]
    top, bot = np.array([46, 18, 96], float), np.array([8, 9, 32], float)
    base = np.broadcast_to(top * (1 - yy[..., None]) + bot * yy[..., None], (H, W, 3)).copy()
    d = np.sqrt(xx ** 2 + ((yy - 0.20) * 1.9) ** 2)
    base += np.exp(-d ** 2 * 2.4)[..., None] * np.array([88, 40, 170], float) * 0.55
    d2 = np.sqrt((xx * 0.9) ** 2 + ((yy - 0.62) * 1.6) ** 2)
    base += np.exp(-d2 ** 2 * 3.0)[..., None] * np.array([20, 28, 70], float) * 0.5
    base[::54, :, :] += 5; base[:, ::54, :] += 5
    return Image.fromarray(np.clip(base, 0, 255).astype(np.uint8), "RGB")


_BG = None
def get_bg():
    global _BG
    if _BG is None:
        _BG = make_bg()
    return _BG


def make_title(el):
    im = Image.new("RGBA", (W, 560), (255, 255, 255, 0))
    draw_text(im, 70, 118, watermark(), INTER_BOLD, 40, (255, 255, 255, 80), "lm")
    name = ename(el).upper()
    size = fit_size(INTER_BLACK, name, 200, 900, 60)
    draw_text(im, W // 2, 280, name, INTER_BLACK, size, WHITE + (255,), "mm")
    d = ImageDraw.Draw(im)
    x = W // 2 - (120 + 210 + 150 + 36) // 2
    for wdt, col in ((120, PINK), (210, PURPLE), (150, BLUE)):
        d.rounded_rectangle([x, 398, x + wdt, 408], radius=5, fill=col + (255,)); x += wdt + 18
    spaced(im, W // 2, 456, T("elem_no", z=el["z"]), INTER_BOLD, 44, (214, 210, 244, 255), 11, "mm")
    return im


# ------------------------------------------------------------------ bộ vẽ vùng hoạt ảnh
@lru_cache(maxsize=512)
def glow_sprite(color, r, a):
    r = max(2, int(r))
    yy, xx = np.mgrid[-r:r, -r:r].astype(float)
    d = np.sqrt(xx ** 2 + yy ** 2) / r
    arr = np.zeros((2 * r, 2 * r, 4), np.uint8)
    arr[..., 0], arr[..., 1], arr[..., 2] = color
    arr[..., 3] = ((np.clip(1 - d, 0, 1) ** 2.2) * 255 * a).astype(np.uint8)
    return Image.fromarray(arr, "RGBA")


@lru_cache(maxsize=128)
def glow_ellipse_sprite(color, rx, ry, a):
    rx, ry = max(2, int(rx)), max(2, int(ry))
    yy, xx = np.mgrid[-ry:ry, -rx:rx].astype(float)
    d = np.sqrt((xx / rx) ** 2 + (yy / ry) ** 2)
    arr = np.zeros((2 * ry, 2 * rx, 4), np.uint8)
    arr[..., 0], arr[..., 1], arr[..., 2] = color
    arr[..., 3] = ((np.clip(1 - d, 0, 1) ** 1.6) * 255 * a).astype(np.uint8)
    return Image.fromarray(arr, "RGBA")


class Stage:
    def __init__(self):
        self.im = Image.new("RGBA", (W * S, STAGE_H * S), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.im)
        self.glow = Image.new("RGBA", (W, STAGE_H), (0, 0, 0, 0))

    def circle(self, cx, cy, r, fill=None, outline=None, width=1):
        if r > 0:
            self.d.ellipse([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S],
                           fill=fill, outline=outline, width=int(width * S))

    def ellipse(self, cx, cy, rx, ry, outline, width=3):
        self.d.ellipse([(cx - rx) * S, (cy - ry) * S, (cx + rx) * S, (cy + ry) * S],
                       outline=outline, width=int(width * S))

    def arc(self, cx, cy, r, a0, a1, color, width=3):
        self.d.arc([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S], a0, a1, fill=color, width=int(width * S))

    def dashed(self, cx, cy, r, color, width=3, step=30, dash=18, rot=0):
        for a in range(0, 360, step):
            self.arc(cx, cy, r, a + rot, a + rot + dash, color, width)

    def line(self, x0, y0, x1, y1, color, width=3):
        self.d.line([(x0 * S, y0 * S), (x1 * S, y1 * S)], fill=color, width=max(1, int(width * S)))

    def rrect(self, x0, y0, x1, y1, rad, fill=None, outline=None, width=2):
        self.d.rounded_rectangle([x0 * S, y0 * S, x1 * S, y1 * S], radius=rad * S, fill=fill, outline=outline,
                                 width=int(width * S))

    def text(self, x, y, s, path, size, fill, anchor="mm"):
        if size >= 1:
            draw_text(self.im, x * S, y * S, s, path, int(size * S), tuple(fill) + (255,), anchor)

    def ring_a(self, cx, cy, r, color, width, alpha):
        if alpha <= 0.01 or r <= 1:
            return
        n = int((r + width) * 2 * S) + 8
        tmp = Image.new("RGBA", (n, n), (0, 0, 0, 0)); c = n / 2
        ImageDraw.Draw(tmp).ellipse([c - r * S, c - r * S, c + r * S, c + r * S], outline=tuple(color) + (255,),
                                    width=int(width * S))
        tmp.putalpha(tmp.getchannel("A").point(lambda v: int(v * clamp(alpha))))
        blit(self.im, tmp, cx * S - n / 2, cy * S - n / 2)

    def glow_at(self, cx, cy, r, color, a=1.0):
        if a > 0.02:
            sp = glow_sprite(tuple(color), int(r), round(clamp(a) * 20) / 20)
            blit(self.glow, sp, cx - sp.width / 2, cy - sp.height / 2)

    def glow_ell(self, cx, cy, rx, ry, color, a=1.0):
        if a > 0.02:
            sp = glow_ellipse_sprite(tuple(color), int(rx), int(ry), round(clamp(a) * 20) / 20)
            blit(self.glow, sp, cx - sp.width / 2, cy - sp.height / 2)

    def paste_scaled(self, img, cx, cy, k):
        if k <= 0.01:
            return
        w, h = img.size
        nw, nh = max(1, int(w * k)), max(1, int(h * k))
        im = img if (nw, nh) == (w, h) else img.resize((nw, nh), Image.Resampling.LANCZOS)
        blit(self.im, im, cx * S - nw / 2, cy * S - nh / 2)

    def result(self):
        return Image.alpha_composite(self.glow, self.im.resize((W, STAGE_H), Image.Resampling.BOX))


def sphere(st, x, y, r, color, hl=(255, 255, 255), glow=0.6, shine=True):
    if glow:
        st.glow_at(x, y, r * 3.2, color, glow)
    st.circle(x, y, r, fill=color)
    if shine:
        st.circle(x - r * 0.3, y - r * 0.32, r * 0.36, fill=mix(color, hl, 0.55))


def electron(st, x, y, k=1.0, r=14):
    st.glow_at(x, y, r * 4.6, BLUE, 0.9 * min(1, k))
    st.circle(x, y, r * k, fill=BLUE)
    st.circle(x - r * 0.3 * k, y - r * 0.3 * k, r * 0.38 * k, fill=(200, 240, 255))


_r = random.Random(3)
STARS = [(_r.uniform(20, W - 20), _r.uniform(10, STAGE_H - 10), _r.uniform(0, 6.3), _r.uniform(1.4, 3.2)) for _ in range(46)]


def stars(st, t, alpha=1.0):
    for x, y, ph, sz in STARS:
        b = (0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * 2.2 + ph))) * alpha
        st.circle(x, y, sz, fill=mix(BG_DARK, (255, 255, 255), b))


def accent(el): return ELEM_STYLE.get(el["symbol"], (PINK, 36))[0]


def make_tile(el, size=380):
    acc = accent(el)
    im = Image.new("RGBA", (size * S, size * S), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle([6 * S, 6 * S, (size - 6) * S, (size - 6) * S], radius=34 * S,
                                         fill=(24, 26, 80, 255), outline=acc + (255,), width=7 * S)
    draw_text(im, 40 * S, 56 * S, str(el["z"]), MONO_B, 54 * S, WHITE + (255,), "lm")
    draw_text(im, (size - 38) * S, 58 * S, str(el["mass"]), MONO_B, 30 * S, DIM + (255,), "rm")
    ssz = fit_size(INTER_BLACK, el["symbol"], 240 * S, 300 * S, 80 * S)
    draw_text(im, size * S // 2, (size // 2 - 4) * S, el["symbol"], INTER_BLACK, ssz, WHITE + (255,), "mm")
    nsz = fit_size(MONO_B, ename(el), 36 * S, 300 * S, 20 * S)
    draw_text(im, size * S // 2, (size - 50) * S, ename(el), MONO_B, nsz, acc + (255,), "mm")
    return im


# ------------------------------------------------------------------ thư viện phân tử
# atoms: (ký hiệu, x, y, điện tích hiển thị) ; bonds: (i, j, bậc liên kết)
MOL = {
    "H2": dict(label="H₂", atoms=[("H", -36, 0, ""), ("H", 36, 0, "")], bonds=[(0, 1, 1)]),
    "O2": dict(label="O₂", atoms=[("O", -50, 0, ""), ("O", 50, 0, "")], bonds=[(0, 1, 2)]),
    "N2": dict(label="N₂", atoms=[("N", -48, 0, ""), ("N", 48, 0, "")], bonds=[(0, 1, 3)]),
    "F2": dict(label="F₂", atoms=[("F", -44, 0, ""), ("F", 44, 0, "")], bonds=[(0, 1, 1)]),
    "H2O": dict(label="H₂O", atoms=[("O", 0, -22, ""), ("H", -64, 26, ""), ("H", 64, 26, "")], bonds=[(0, 1, 1), (0, 2, 1)]),
    "CO2": dict(label="CO₂", atoms=[("O", -104, 0, ""), ("C", 0, 0, ""), ("O", 104, 0, "")], bonds=[(0, 1, 2), (1, 2, 2)]),
    "NH3": dict(label="NH₃", atoms=[("N", 0, -26, ""), ("H", -78, 30, ""), ("H", 0, 64, ""), ("H", 78, 30, "")],
                bonds=[(0, 1, 1), (0, 2, 1), (0, 3, 1)]),
    "HF": dict(label="HF", atoms=[("H", -46, 0, ""), ("F", 42, 0, "")], bonds=[(0, 1, 1)]),
    "BF3": dict(label="BF₃", atoms=[("B", 0, 0, ""), ("F", 0, -92, ""), ("F", -80, 46, ""), ("F", 80, 46, "")],
                bonds=[(0, 1, 1), (0, 2, 1), (0, 3, 1)]),
    "LiCl": dict(label="LiCl", atoms=[("Li", -52, 0, "⁺"), ("Cl", 56, 0, "⁻")], bonds=[]),
    "BeO": dict(label="BeO", atoms=[("Be", -50, 0, "²⁺"), ("O", 50, 0, "²⁻")], bonds=[]),
    "MgO": dict(label="MgO", atoms=[("Mg", -52, 0, "²⁺"), ("O", 52, 0, "²⁻")], bonds=[]),
    "LiOH": dict(label="LiOH", atoms=[("Li", -104, 0, "⁺"), ("O", 0, 0, "⁻"), ("H", 88, 0, "")], bonds=[(1, 2, 1)]),
    # Phân tử / hợp chất phổ biến chu kỳ 3–4
    "Cl2": dict(label="Cl₂", atoms=[("Cl", -52, 0, ""), ("Cl", 52, 0, "")], bonds=[(0, 1, 1)]),
    "Br2": dict(label="Br₂", atoms=[("Br", -52, 0, ""), ("Br", 52, 0, "")], bonds=[(0, 1, 1)]),
    "HCl": dict(label="HCl", atoms=[("H", -50, 0, ""), ("Cl", 46, 0, "")], bonds=[(0, 1, 1)]),
    "HBr": dict(label="HBr", atoms=[("H", -50, 0, ""), ("Br", 46, 0, "")], bonds=[(0, 1, 1)]),
    "NaCl": dict(label="NaCl", atoms=[("Na", -56, 0, "⁺"), ("Cl", 56, 0, "⁻")], bonds=[]),
    "NaOH": dict(label="NaOH", atoms=[("Na", -106, 0, "⁺"), ("O", 0, 0, "⁻"), ("H", 88, 0, "")], bonds=[(1, 2, 1)]),
    "Na2O": dict(label="Na₂O", atoms=[("Na", -106, 0, "⁺"), ("O", 0, 0, "²⁻"), ("Na", 106, 0, "⁺")], bonds=[]),
    "MgCl2": dict(label="MgCl₂", atoms=[("Cl", -108, 0, "⁻"), ("Mg", 0, 0, "²⁺"), ("Cl", 108, 0, "⁻")], bonds=[]),
    "SiO2": dict(label="SiO₂", atoms=[("O", -106, 0, ""), ("Si", 0, 0, ""), ("O", 106, 0, "")], bonds=[(0, 1, 2), (1, 2, 2)]),
    "SO2": dict(label="SO₂", atoms=[("S", 0, -24, ""), ("O", -86, 30, ""), ("O", 86, 30, "")], bonds=[(0, 1, 2), (0, 2, 2)]),
    "H2S": dict(label="H₂S", atoms=[("S", 0, -22, ""), ("H", -68, 28, ""), ("H", 68, 28, "")], bonds=[(0, 1, 1), (0, 2, 1)]),
    "P4": dict(label="P₄", atoms=[("P", 0, -78, ""), ("P", -74, 44, ""), ("P", 74, 44, ""), ("P", 0, 8, "")],
               bonds=[(0, 1, 1), (0, 2, 1), (1, 2, 1), (0, 3, 1), (1, 3, 1), (2, 3, 1)]),
    "KCl": dict(label="KCl", atoms=[("K", -58, 0, "⁺"), ("Cl", 58, 0, "⁻")], bonds=[]),
    "KOH": dict(label="KOH", atoms=[("K", -108, 0, "⁺"), ("O", 0, 0, "⁻"), ("H", 88, 0, "")], bonds=[(1, 2, 1)]),
    "CaO": dict(label="CaO", atoms=[("Ca", -56, 0, "²⁺"), ("O", 56, 0, "²⁻")], bonds=[]),
    "CaCl2": dict(label="CaCl₂", atoms=[("Cl", -110, 0, "⁻"), ("Ca", 0, 0, "²⁺"), ("Cl", 110, 0, "⁻")], bonds=[]),
    "TiO2": dict(label="TiO₂", atoms=[("O", -108, 0, ""), ("Ti", 0, 0, ""), ("O", 108, 0, "")], bonds=[(0, 1, 2), (1, 2, 2)]),
    "CuO": dict(label="CuO", atoms=[("Cu", -54, 0, "²⁺"), ("O", 54, 0, "²⁻")], bonds=[]),
    "ZnO": dict(label="ZnO", atoms=[("Zn", -54, 0, "²⁺"), ("O", 54, 0, "²⁻")], bonds=[]),
    "Fe2O3": dict(label="Fe₂O₃", atoms=[("O", -124, 0, ""), ("Fe", -62, -26, ""), ("O", 0, 26, ""), ("Fe", 62, -26, ""), ("O", 124, 0, "")],
                  bonds=[(0, 1, 2), (1, 2, 1), (2, 3, 1), (3, 4, 2)]),
    "Al2O3": dict(label="Al₂O₃", atoms=[("O", -124, 0, ""), ("Al", -62, -26, ""), ("O", 0, 26, ""), ("Al", 62, -26, ""), ("O", 124, 0, "")],
                  bonds=[(0, 1, 2), (1, 2, 1), (2, 3, 1), (3, 4, 2)]),
    "Sc2O3": dict(label="Sc₂O₃", atoms=[("O", -124, 0, ""), ("Sc", -62, -26, ""), ("O", 0, 26, ""), ("Sc", 62, -26, ""), ("O", 124, 0, "")],
                  bonds=[(0, 1, 2), (1, 2, 1), (2, 3, 1), (3, 4, 2)]),
    "Cr2O3": dict(label="Cr₂O₃", atoms=[("O", -124, 0, ""), ("Cr", -62, -26, ""), ("O", 0, 26, ""), ("Cr", 62, -26, ""), ("O", 124, 0, "")],
                  bonds=[(0, 1, 2), (1, 2, 1), (2, 3, 1), (3, 4, 2)]),
    "V2O5": dict(label="V₂O₅", atoms=[("O", -124, -22, ""), ("V", -62, 0, ""), ("O", -62, 74, ""), ("O", 0, -28, ""), ("V", 62, 0, ""), ("O", 62, 74, ""), ("O", 124, -22, "")],
                 bonds=[(0, 1, 2), (1, 2, 2), (1, 3, 1), (3, 4, 1), (4, 5, 2), (4, 6, 2)]),
    "MnO2": dict(label="MnO₂", atoms=[("O", -108, 0, ""), ("Mn", 0, 0, ""), ("O", 108, 0, "")], bonds=[(0, 1, 2), (1, 2, 2)]),
    "MnCl2": dict(label="MnCl₂", atoms=[("Cl", -110, 0, "⁻"), ("Mn", 0, 0, "²⁺"), ("Cl", 110, 0, "⁻")], bonds=[]),
    "CoCl2": dict(label="CoCl₂", atoms=[("Cl", -110, 0, "⁻"), ("Co", 0, 0, "²⁺"), ("Cl", 110, 0, "⁻")], bonds=[]),
    "ZnCl2": dict(label="ZnCl₂", atoms=[("Cl", -110, 0, "⁻"), ("Zn", 0, 0, "²⁺"), ("Cl", 110, 0, "⁻")], bonds=[]),
    "NiO": dict(label="NiO", atoms=[("Ni", -54, 0, "²⁺"), ("O", 54, 0, "²⁻")], bonds=[]),
    "S8": dict(label="S₈", atoms=[("S", int(96 * math.cos(2 * math.pi * i / 8)), int(96 * math.sin(2 * math.pi * i / 8)), "") for i in range(8)],
               bonds=[(i, (i + 1) % 8, 1) for i in range(8)]),
    "P4O10": dict(label="P₄O₁₀", atoms=[("P", 0, -74, ""), ("P", -74, 42, ""), ("P", 74, 42, ""), ("O", -44, -18, ""), ("O", 44, -18, ""), ("O", 0, 48, ""), ("O", 0, -138, ""), ("O", -132, 76, ""), ("O", 132, 76, "")],
                  bonds=[(0, 3, 1), (3, 1, 1), (0, 4, 1), (4, 2, 1), (1, 5, 1), (5, 2, 1), (0, 6, 2), (1, 7, 2), (2, 8, 2)]),
    "Ar": dict(label="Ar", atoms=[("Ar", 0, 0, "")], bonds=[]),
    "Kr": dict(label="Kr", atoms=[("Kr", 0, 0, "")], bonds=[]),
}

_TO_SUB = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")


def _auto_label(key):
    return key.translate(_TO_SUB)


def mol_spec(key):
    if key.startswith("atom:"):
        s = key[5:]
        return dict(label=s, atoms=[(s, 0, 0, "")], bonds=[])
    if key in MOL:
        return MOL[key]
    if key in ELEM_STYLE:
        return dict(label=key, atoms=[(key, 0, 0, "")], bonds=[])
    return None


def species_label(key):
    if key.startswith(("atom:", "tile:")):
        return key[5:]
    return MOL[key]["label"] if key in MOL else _auto_label(key)


def species_color(key):
    if key.startswith("tile:") or mol_spec(key) is None:
        return BLUE
    return ELEM_STYLE.get(mol_spec(key)["atoms"][0][0], (WHITE, 30))[0]


def draw_mol(st, key, cx, cy, k=1.0, jit=(0, 0), glow=0.35, charges=True):
    cx, cy = cx + jit[0], cy + jit[1]
    sp = None if key.startswith("tile:") else mol_spec(key)
    if key.startswith("tile:") or sp is None:
        txt = key[5:] if key.startswith("tile:") else _auto_label(key)
        w, h = 250 * k, 130 * k
        st.glow_ell(cx, cy, w * 0.9, h * 1.0, BLUE, 0.35)
        st.rrect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, 26 * k, fill=(24, 26, 80), outline=BLUE, width=5)
        st.text(cx, cy, txt, INTER_BLACK, fit_size(INTER_BLACK, txt, int(58 * k), int(w - 30 * k), int(24 * k)), BLUE)
        return
    at = sp["atoms"]
    for i, j, o in sp["bonds"]:
        x0, y0, x1, y1 = cx + at[i][1] * k, cy + at[i][2] * k, cx + at[j][1] * k, cy + at[j][2] * k
        L = math.hypot(x1 - x0, y1 - y0) or 1
        nx, ny = -(y1 - y0) / L, (x1 - x0) / L
        for off in {1: [0], 2: [-8, 8], 3: [-14, 0, 14]}[o]:
            st.line(x0 + nx * off * k, y0 + ny * off * k, x1 + nx * off * k, y1 + ny * off * k, (235, 235, 250), 8 * k)
    for sym, x, y, ch in at:
        col, r = ELEM_STYLE.get(sym, ((200, 200, 220), 36))
        sphere(st, cx + x * k, cy + y * k, r * k, col, glow=glow)
        if ch and charges:
            st.text(cx + x * k + r * k * 0.9, cy + y * k - r * k * 0.9, ch, INTER_BLACK, 48 * k, WHITE)


def mol_extent(key):
    sp = None if key.startswith("tile:") else mol_spec(key)
    if key.startswith("tile:") or sp is None:
        return 125, 65
    ex = ey = 0
    for sym, x, y, _ in sp["atoms"]:
        r = ELEM_STYLE.get(sym, ((0, 0, 0), 36))[1]
        ex, ey = max(ex, abs(x) + r), max(ey, abs(y) + r)
    return ex, ey


# ================================================================== CÁC CẢNH
def stage_intro(t, st, el, sc):
    tile = sc["tile"]
    stars(st, t, ease_out(t / 0.8) * 0.8)
    k = back((t - 0.3) / 0.7)
    acc = accent(el)
    if k > 0.02:
        st.glow_at(CX, CY, 330, acc, 0.5 * clamp(k) * (0.85 + 0.15 * math.sin(t * 3)))
        st.paste_scaled(tile, CX, CY, k)
    if t > 1.0:
        a = ease_out((t - 1.0) / 0.6); R = 285
        st.ring_a(CX, CY, R, (70, 120, 200), 3, 0.8 * a)
        th = 2 * math.pi * 0.35 * (t - 1.0) - math.pi / 2
        for j in range(12, 0, -1):
            tj = th - j * 0.05
            st.circle(CX + R * math.cos(tj), CY + R * math.sin(tj), 11 * (1 - j / 14), fill=mix(BG_DARK, BLUE, 1 - j / 13))
        electron(st, CX + R * math.cos(th), CY + R * math.sin(th), a, 13)


def nucleus_particles(Z, N, max_rad=82):
    A = Z + N
    if A == 1:
        return [(0, 0, "p", 54)]
    rp = max(6.5, 66 / math.sqrt(A))
    kinds = ["p"] * Z + ["n"] * N
    random.Random(Z * 100 + N).shuffle(kinds)
    ga, c = math.pi * (3 - math.sqrt(5)), rp * 1.12
    pts = [(c * math.sqrt(i + 0.5) * math.cos(i * ga), c * math.sqrt(i + 0.5) * math.sin(i * ga), k, rp)
           for i, k in enumerate(kinds)]
    ext = max(math.hypot(x, y) + r for x, y, _, r in pts)
    if ext > max_rad:
        sc = max_rad / ext
        pts = [(x * sc, y * sc, k, max(5.5, r * sc)) for x, y, k, r in pts]
    return pts


def shell_radii(n):
    if n == 1:
        return [210]
    if n == 2:
        return [150, 245]
    if n == 3:
        return [112, 188, 264]
    if n == 4:
        return [94, 152, 210, 268]
    # Dự phòng nếu có hơn 4 lớp vỏ
    return [int(lerp(86, 272, i / max(1, n - 1))) for i in range(n)]


def stage_atom(t, st, el, sc):
    Z, N, shells = el["z"], el["neutrons"], el["shells"]
    ns = len(shells)
    radii = shell_radii(ns)
    max_nuc = max(48, radii[0] - 26)
    parts = nucleus_particles(Z, N, max_rad=max_nuc)
    kn = back((t - 0.3) / 0.6)
    if kn > 0.02:
        ext = max(math.hypot(x, y) + r for x, y, _, r in parts)
        st.glow_at(CX, CY, ext * 2.5 * min(1, kn), PINK if N == 0 else (220, 120, 230), 0.7 * min(1, kn))
        for x, y, kind, r in sorted(parts, key=lambda p: p[1]):
            col = PINK if kind == "p" else PURPLE
            if len(parts) == 1:
                st.circle(CX, CY, r * kn, fill=col)
                if kn > 0.85:
                    st.text(CX, CY + 2, "p⁺", MONO_B, 42, WHITE)
            else:
                sphere(st, CX + x * kn, CY + y * kn, r * kn, col, glow=0)
    for k, R in enumerate(radii):
        p = ease_io((t - 0.9 - 0.2 * k) / 0.95)
        if p > 0:
            st.arc(CX, CY, R, -90, -90 + 360 * p, (70, 120, 200), 3 if ns <= 3 else 2.5)
    e_step = min(0.07, 1.35 / max(Z, 1))
    e_rad = {1: 15, 2: 13, 3: 11, 4: 9.5}.get(ns, 8.5)
    idx = 0
    for k, (R, n) in enumerate(zip(radii, shells)):
        freq = max(0.15, 0.42 - 0.085 * k)
        w = 2 * math.pi * freq
        trail_n = 5 if n > 8 else 8
        for i in range(n):
            ke = back((t - 1.4 - e_step * idx) / 0.42); idx += 1
            if ke <= 0.02:
                continue
            th = w * (t - 1.4) + 2 * math.pi * i / n + (0.6 * k) - math.pi / 2
            for j in range(trail_n, 0, -1):
                tj = th - j * (0.032 if n > 8 else 0.048)
                st.circle(CX + R * math.cos(tj), CY + R * math.sin(tj), (e_rad * 0.82) * (1 - j / (trail_n + 2)) * min(1, ke),
                          fill=mix(BG_DARK, BLUE, 1 - j / (trail_n + 1)))
            ex, ey = CX + R * math.cos(th), CY + R * math.sin(th)
            electron(st, ex, ey, ke, e_rad)
            if k == 0 and i == 0:
                st.text(ex + 30, ey - 28, "e⁻", INTER_BLACK, 32 if ns <= 3 else 28, mix(BG_DARK, BLUE, ke))
    items = [(cnt(Z, "proton", "proton"), PINK), (cnt(N, "nơtron", "neutron"), PURPLE), (cnt(Z, "electron", "electron"), BLUE)]
    for i, (txt, col) in enumerate(items):
        a = ease_out((t - 2.6 - 0.15 * i) / 0.4)
        if a <= 0:
            continue
        x = [190, 540, 890][i]; wdt = text_len(txt, MONO_B, 30)
        c = mix(BG_DARK, col, a)
        st.circle(x - wdt / 2 - 26, STAGE_H - 40, 12, fill=c)
        st.text(x, STAGE_H - 40, txt, MONO_B, 30, mix(BG_DARK, WHITE, a))


# ---- bảng tuần hoàn
ROWS = [
    ["H"] + [None] * 16 + ["He"],
    ["Li", "Be"] + [None] * 10 + ["B", "C", "N", "O", "F", "Ne"],
    ["Na", "Mg"] + [None] * 10 + ["Al", "Si", "P", "S", "Cl", "Ar"],
    ["K", "Ca", "Sc", "Ti", "V", "Cr", "Mn", "Fe", "Co", "Ni", "Cu", "Zn", "Ga", "Ge", "As", "Se", "Br", "Kr"],
    ["Rb", "Sr", "Y", "Zr", "Nb", "Mo", "Tc", "Ru", "Rh", "Pd", "Ag", "Cd", "In", "Sn", "Sb", "Te", "I", "Xe"],
    ["Cs", "Ba", "La", "Hf", "Ta", "W", "Re", "Os", "Ir", "Pt", "Au", "Hg", "Tl", "Pb", "Bi", "Po", "At", "Rn"],
    ["Fr", "Ra", "Ac", "Rf", "Db", "Sg", "Bh", "Hs", "Mt", "Ds", "Rg", "Cn", "Nh", "Fl", "Mc", "Lv", "Ts", "Og"],
]
PITCH, CELL, TX0, TY0 = 56, 52, 38, 168
CELL_FILL, CELL_LINE, CELL_TXT = (28, 30, 80), (64, 70, 140), (128, 134, 200)


def stage_table(t, st, el, sc):
    hr, hc = el["period"] - 1, el["group"] - 1
    acc = accent(el)
    hx, hy = TX0 + hc * PITCH + CELL / 2, TY0 + hr * PITCH + CELL / 2
    hl = ease_out((t - 1.9) / 0.4); tint = ease_out((t - 2.5) / 0.5); pa = ease_out((t - 2.8) / 0.4)
    for r, row in enumerate(ROWS):
        for c, sym in enumerate(row):
            if sym is None:
                continue
            k = back((t - (0.25 + c * 0.035 + r * 0.07)) / 0.3)
            if k <= 0.02:
                continue
            cx, cy = TX0 + c * PITCH + CELL / 2, TY0 + r * PITCH + CELL / 2
            fill, line, txt, w = CELL_FILL, CELL_LINE, CELL_TXT, 2
            if (r, c) == (hr, hc):
                fill = mix(CELL_FILL, tuple(int(v * 0.42) for v in acc), hl); line = mix(CELL_LINE, acc, hl)
                txt = mix(CELL_TXT, WHITE, hl); w = 2 + 2 * hl
                st.glow_at(cx, cy, 90, acc, hl * (0.55 + 0.2 * math.sin(t * 5)))
            elif c == hc:
                fill = mix(CELL_FILL, (62, 30, 92), tint); line = mix(CELL_LINE, (150, 70, 170), tint)
            elif hr >= 3 and r == hr and pa > 0:
                fill = mix(CELL_FILL, (22, 52, 108), pa); line = mix(CELL_LINE, BLUE, pa * 0.75)
            h = CELL / 2 * k
            st.rrect(cx - h, cy - h, cx + h, cy + h, 8, fill=fill, outline=line, width=w)
            if k > 0.9:
                st.text(cx, cy + 1, sym, MONO_B, 24 if (r, c) == (hr, hc) else 20, txt)
    for tp in (1.9, 2.5, 3.1):
        q = (t - tp) / 0.8
        if 0 < q < 1:
            st.ring_a(hx, hy, lerp(28, 72, ease_out(q)), acc, 4, 1 - q)
    ga = ease_out((t - 2.5) / 0.4)
    if ga > 0:
        c = mix(BG_DARK, acc, ga)
        right = hc >= 9
        st.text(hx + (28 if right else -28), TY0 - 40, T("group_lab", g=el["group"]), MONO_B, 28, c, "rm" if right else "lm")
        st.line(hx, TY0 - 26, hx, TY0 - 6, c, 3)
    if pa > 0:
        c = mix(BG_DARK, BLUE, pa); y = TY0 + hr * PITCH + CELL / 2
        if hr < 3:
            # Chu kỳ 1–3: đặt nhãn CHU KỲ ở khoảng trống giữa nhóm 2 và nhóm 13
            gx = 430
            st.text(gx, y, T("period_lab", p=el["period"]), MONO_B, 28, c)
            st.line(TX0 + 2 * PITCH + 8, y, gx - 100, y, c, 3)
            st.line(gx + 100, y, TX0 + 12 * PITCH - 8, y, c, 3)
        else:
            # Chu kỳ 4+: hàng đã kín 18 ô -> đặt nhãn ở khoảng trống phía trên nhóm chuyển tiếp + mũi tên chỉ xuống hàng
            gx, gy = 430, TY0 + 2 * PITCH - 18
            st.text(gx, gy, T("period_lab", p=el["period"]), MONO_B, 28, c)
            st.line(TX0 + 2 * PITCH + 20, gy + 26, TX0 + 12 * PITCH - 20, gy + 26, c, 2.5)
            st.circle(TX0 - 16, y, 7, fill=c)
            st.line(TX0 - 10, y, TX0 - 2, y, c, 3)
    ba = ease_out((t - 3.3) / 0.4)
    if ba > 0:
        st.text(CX, TY0 + 7 * PITCH + 50, T("elem_line", z=el["z"]), MONO_B, 40, mix(BG_DARK, WHITE, ba))


# ---- liên kết (hình thành phân tử / hợp chất)
T_BOND = 2.3


def stage_compound(t, st, el, sc):
    cp = el["compound"]; kind = cp["kind"]
    if kind == "none":
        return stage_noble_pair(t, st, el, sc)
    sp = mol_spec(cp["mol"])
    if sp is None:
        kh = back((t - 0.8) / 0.6)
        if kh > 0.02:
            draw_mol(st, cp["mol"], CX, CY, 1.3 * kh)
        sa = ease_out((t - 2.0) / 0.4)
        if sa > 0:
            st.text(CX, 52, cp["top"], MONO_B, 32, mix(BG_DARK, YELLOW, sa))
        return
    at = sp["atoms"]
    ex0, ey0 = mol_extent(cp["mol"])
    ks = min(1.6, 150 / max(ey0, 1), 230 / max(ex0, 1))
    ex, ey = ex0 * ks, ey0 * ks
    ap = ease_io((t - 0.9) / 1.4); bp = ease_out((t - T_BOND) / 0.5)
    starts = []
    for sym, x, y, ch in at:
        d = math.hypot(x, y)
        starts.append((0, 230) if d < 1 else (x / d * 320, y / d * 320))
    pos = [(CX + lerp(s[0], a[1] * ks, ap), CY + lerp(s[1], a[2] * ks, ap)) for s, a in zip(starts, at)]
    covalent = kind == "covalent"
    if bp > 0.02:
        st.glow_ell(CX, CY, ex * 1.5 + 60, ey * 1.5 + 60, BLUE if covalent else YELLOW, 0.3 * bp)
    # liên kết
    for i, j, o in sp["bonds"]:
        (x0, y0), (x1, y1) = pos[i], pos[j]
        L = math.hypot(x1 - x0, y1 - y0) or 1
        nx, ny = -(y1 - y0) / L, (x1 - x0) / L
        for off in {1: [0], 2: [-8, 8], 3: [-14, 0, 14]}[o]:
            if bp > 0:
                st.line(x0 + nx * off * ks, y0 + ny * off * ks, x1 + nx * off * ks, y1 + ny * off * ks, mix(BG_DARK, (140, 225, 255), bp), 8 * ks * bp)
    for (sym, x, y, ch), (px, py) in zip(at, pos):
        col, r = ELEM_STYLE.get(sym, ((200, 200, 220), 36)); r *= ks
        sphere(st, px, py, r, col, glow=0.5)
        la = ease_out((t - 0.3) / 0.4) * (1 - clamp(ap * 1.7)) * (1 - bp)
        if la > 0.02:
            st.text(px, py + r + 38, sym, INTER_BLACK, 56, mix(BG_DARK, WHITE, la))
        if ch and bp > 0.3:
            st.text(px + r * 0.9, py - r * 0.9, ch, INTER_BLACK, 50 * ks, mix(BG_DARK, WHITE, bp))
    # electron dùng chung (cộng hoá trị) hoặc chuyển electron (ion)
    if covalent and bp > 0.02:
        for bi, (i, j, o) in enumerate(sp["bonds"]):
            (x0, y0), (x1, y1) = pos[i], pos[j]
            mx, my = (x0 + x1) / 2, (y0 + y1) / 2
            L = math.hypot(x1 - x0, y1 - y0) or 1
            ux, uy, vx, vy = (x1 - x0) / L, (y1 - y0) / L, -(y1 - y0) / L, (x1 - x0) / L
            for e in range(2 * o):
                ph = t * 5 + e * math.pi / o + bi
                a_, b_ = L * 0.3, (20 + 6 * e) * ks
                electron(st, mx + ux * a_ * math.cos(ph) + vx * b_ * math.sin(ph) * 0.4,
                         my + uy * a_ * math.cos(ph) + vy * b_ * math.sin(ph) * 0.4, bp, 9 * ks)
    if kind == "ionic" and len(pos) >= 2:
        a, b = cp.get("transfer") or (0, 1)
        if 0 <= a < len(pos) and 0 <= b < len(pos):
            q = (t - 1.5) / 0.7
            if 0 < q < 1:
                ex_, ey_ = lerp(pos[a][0], pos[b][0], ease_io(q)), lerp(pos[a][1], pos[b][1], ease_io(q)) - 40 * math.sin(q * math.pi)
                electron(st, ex_, ey_, 1.0, 14)
    q = (t - T_BOND - 0.05) / 0.7
    if 0 < q < 1:
        st.glow_at(CX, CY, 230, (255, 255, 255), (1 - q) * 0.7)
        st.ring_a(CX, CY, lerp(30, 300, ease_out(q)), (170, 235, 255), 5, 1 - q)
    kh = back((t - 2.8) / 0.6)
    if kh > 0.02:
        big = cp["big"]; sz = fit_size(INTER_BLACK, big, 150, 900, 60) * max(kh, 0.01)
        st.glow_at(CX, CY + 245, 190, BLUE, 0.35 * min(1, kh))
        st.text(CX, CY + 245, big, INTER_BLACK, sz, BLUE)
    sa = ease_out((t - 3.2) / 0.4)
    if sa > 0:
        c = mix(BG_DARK, YELLOW, sa)
        st.text(CX, 52, cp["top"], MONO_B, 32, c)
        st.line(CX, 82, CX, CY - ey - 8, c, 3)


def stage_noble_pair(t, st, el, sc):
    cp = el["compound"]; sym = el["symbol"]
    col, r = ELEM_STYLE.get(sym, ((200, 200, 220), 40))
    ap = ease_io((t - 0.9) / 1.0); rec = ease_out((t - 2.1) / 0.6)
    gap = lerp(lerp(320, r + 6, ap), 260, rec)
    for sgn in (-1, 1):
        x = CX + sgn * gap
        st.ring_a(x, CY, r + 34, mix((70, 120, 200), col, 0.3), 4, 0.9 * ease_out((t - 0.4) / 0.5))
        sphere(st, x, CY, r, col, glow=0.55)
        la = ease_out((t - 0.3) / 0.4) * (1 - rec)
        if la > 0.02:
            st.text(x, CY + r + 56, sym, INTER_BLACK, 56, mix(BG_DARK, WHITE, la))
    q = (t - 2.0) / 0.6
    if 0 < q < 1:
        st.glow_at(CX, CY, 160, (255, 255, 255), (1 - q) * 0.6)
        st.ring_a(CX, CY, lerp(20, 140, ease_out(q)), (255, 255, 255), 4, 1 - q)
    xa = ease_out((t - 2.4) / 0.3)
    if xa > 0:
        c = mix(BG_DARK, (255, 95, 110), xa); L = 62 * xa
        st.line(CX - L, CY - 130 - L, CX + L, CY - 130 + L, c, 14); st.line(CX - L, CY - 130 + L, CX + L, CY - 130 - L, c, 14)
    kh = back((t - 2.8) / 0.6)
    if kh > 0.02:
        st.glow_at(CX, CY + 245, 190, YELLOW, 0.3 * min(1, kh))
        st.text(CX, CY + 245, cp["big"], INTER_BLACK, fit_size(INTER_BLACK, cp["big"], 150, 900, 60) * max(kh, 0.01), YELLOW)
    sa = ease_out((t - 3.2) / 0.4)
    if sa > 0:
        st.text(CX, 52, cp["top"], MONO_B, 32, mix(BG_DARK, YELLOW, sa))


# ---- phản ứng
T_HIT = 2.3
_pr = random.Random(11)
PARTS = [(_pr.uniform(0, 6.283), _pr.uniform(180, 520), _pr.uniform(3, 8), _pr.choice([YELLOW, WHITE, ORANGE, PINK])) for _ in range(42)]


def reaction_text(sp):
    return " + ".join((str(c) if c > 1 else "") + species_label(k) for c, k in sp)


def stage_reaction(t, st, el, sc):
    rx = el["reaction"]; R = rx["reactants"]; P = rx["products"]; none = rx["kind"] == "none"
    n = len(R)
    homes = [(170 if i == 0 else 910, CY - 30) for i in range(n)]
    metas = [(CX - 120 if i == 0 else CX + 120, CY - 30) for i in range(n)]
    if t < T_HIT:
        ap = ease_in((t - 0.6) / 1.7); amp = 7 * ap
        j = lambda s: (amp * math.sin(t * 55 + s), amp * math.cos(t * 47 + s * 1.7))
        st.glow_at(CX, CY, 260 * ap + 40, (255, 190, 120) if not none else (150, 160, 220), 0.35 * ap)
        la = ease_out((t - 0.3) / 0.4) * (1 - ease_out((t - (T_HIT - 0.3)) / 0.25))
        for i, (coef, key) in enumerate(R):
            x, y = lerp(homes[i][0], metas[i][0], ap), lerp(homes[i][1], metas[i][1], ap)
            draw_mol(st, key, x, y, 1.0, j(2 * i))
            ex_, ey_ = mol_extent(key)
            if la > 0.02:
                lab = (str(coef) if coef > 1 else "") + species_label(key)
                st.text(x, y + ey_ + 62, lab, INTER_BLACK, 70, mix(BG_DARK, species_color(key), la))
        return
    q = t - T_HIT
    if none:
        rec = ease_out((q - 0.1) / 0.7)
        for i, (coef, key) in enumerate(R):
            x = lerp(metas[i][0], homes[i][0], rec); draw_mol(st, key, x, CY - 30)
            ex_, ey_ = mol_extent(key)
            lab = (str(coef) if coef > 1 else "") + species_label(key)
            st.text(x, CY - 30 + ey_ + 62, lab, INTER_BLACK, 70, species_color(key))
        if q < 0.7:
            st.glow_at(CX, CY - 30, 160, (255, 255, 255), (1 - q / 0.7) * 0.55)
            st.ring_a(CX, CY - 30, lerp(20, 150, ease_out(q / 0.7)), (255, 255, 255), 4, 1 - q / 0.7)
        xa = ease_out((q - 0.3) / 0.3)
        if xa > 0:
            c = mix(BG_DARK, (255, 95, 110), xa); L = 62 * xa
            st.line(CX - L, CY - 30 - L, CX + L, CY - 30 + L, c, 14); st.line(CX - L, CY - 30 + L, CX + L, CY - 30 - L, c, 14)
        wa = back((q - 1.0) / 0.5)
        if wa > 0.02:
            txt = rx.get("result") or T("no_rx").upper(); sz = fit_size(INTER_BLACK, txt, 100, 940, 50) * max(wa, 0.01)
            st.text(CX, CY + 250, txt, INTER_BLACK, sz, WHITE)
        return
    st.glow_at(CX, CY, 300, ORANGE, 0.5 * max(0, 1 - q / 2.6))
    if q < 0.9:
        st.glow_at(CX, CY, 420, (255, 245, 200), (1 - q / 0.9) * 0.9)
    for k in range(3):
        qq = (q - k * 0.18) / 0.9
        if 0 < qq < 1:
            st.ring_a(CX, CY, lerp(30, 300, ease_out(qq)), (255, 225, 160), 6, 1 - qq)
    for ang, spd, sz, col in PARTS:
        if q < 1.2:
            dist = spd * (1 - math.exp(-q * 2.6)) / 2.6
            st.circle(CX + math.cos(ang) * dist, CY + math.sin(ang) * dist, sz * (1 - q / 1.2), fill=col)
    e = ease_out((q - 0.1) / 0.9)
    if q > 0.1:
        np_ = len(P)
        if np_ == 1:
            tg, sc_p = [(CX, CY - 40)], 1.1
        elif np_ == 2:
            tg, sc_p = [(CX - 200, CY - 100), (CX + 200, CY + 105)], 1.0
        elif np_ == 3:
            tg, sc_p = [(CX - 250, CY - 105), (CX + 250, CY - 105), (CX, CY + 95)], 0.85
        else:
            tg = [(CX + ((i % 2) * 2 - 1) * 240, CY - 110 + (i // 2) * 185) for i in range(np_)]
            sc_p = 0.75
        for i, (coef, key) in enumerate(P):
            x = lerp(CX, tg[i][0], e); y = lerp(CY, tg[i][1], e) + 6 * math.sin(t * 2.2 + 2 * i)
            draw_mol(st, key, x, y, sc_p)
    ea = ease_out((q - 0.5) / 0.4)
    if ea > 0:
        st.text(CX, 70 - 14 * (1 - ea), rx["note"], INTER_BLACK, fit_size(INTER_BLACK, rx["note"], 62, 960, 36), mix(BG_DARK, YELLOW, ea))
    wa = back((q - 1.2) / 0.5)
    if wa > 0.02:
        txt = reaction_text(P); sz = fit_size(INTER_BLACK, txt, 110, 940, 50) * max(wa, 0.01)
        st.glow_at(CX, CY + 250, 200, BLUE, 0.3 * min(1, wa))
        st.text(CX, CY + 250, txt, INTER_BLACK, sz, BLUE)


def stage_outro(t, st, el, sc):
    stars(st, t, 0.95)
    k = back((t - 0.2) / 0.7) * 0.82
    st.glow_at(CX, CY, 360, YELLOW, 0.22 * clamp(k) * (0.8 + 0.2 * math.sin(t * 2.5)))
    st.glow_at(CX, CY, 300, accent(el), 0.4 * clamp(k) * (0.8 + 0.2 * math.sin(t * 3)))
    if k > 0.02:
        st.paste_scaled(sc["tile"], CX, CY, k)
    a = ease_out((t - 0.8) / 0.6)
    if a > 0:
        for i in range(8):
            ang = 2 * math.pi * (i / 8) + t * 0.5
            sphere(st, CX + 330 * math.cos(ang), CY + (120 + 40 * math.sin(i)) * math.sin(ang) * 1.6, 9 * a, accent(el), glow=0.3)


# ================================================================== XÂY DỰNG KỊCH BẢN TỪ JSON
def cf(lst): return [(s, COL[c]) for s, c in lst]


def build_scenes(el):
    Z, N, sym = el["z"], el["neutrons"], el["symbol"]
    cap = el["captions"]; cp = el["compound"]; rx = el["reaction"]
    nxt = el.get("next")
    sh = ",".join(map(str, el["shells"]))
    tile = make_tile(el)
    sc = []

    sc.append(dict(
        id="intro", name="Giới thiệu nguyên tố", dur=4.0, stage=stage_intro, tag=T("tag_intro"), tile=tile,
        formula=cf(el["intro"]["formula"]), t_formula=1.1,
        rows=[(T("l_name"), PINK, T("v_name", vi=el["name_vi"], en=el["name_en"]), 1.4), (T("l_symbol"), PURPLE, sym, 1.7), (T("l_atomic"), BLUE, str(Z), 2.0)],
        caption=el["intro"]["caption"], t_caption=2.4,
        visual=f"Ô nguyên tố {sym} (số {Z}, khối lượng {el['mass']}) bật ra giữa màn hình, một electron chạy quanh viền.",
        sfx=[(0.0, "whoosh", dict(dur=0.9, f0=150, f1=3200, gain=0.35)), (0.35, "pop", dict(f=480, dur=0.2, gain=0.55)),
             (0.5, "chime", dict(f=880, dur=1.6, gain=0.35)), (1.0, "whoosh", dict(dur=0.7, f0=300, f1=2000, gain=0.18, pan=0.3))],
        tl=[(0.3, "Ô nguyên tố bật ra"), (1.0, "Electron bắt đầu chạy quanh ô"), (1.1, "Hiện nguồn gốc tên gọi"),
            (1.4, "Hiện 3 dòng: tên, ký hiệu, số hiệu"), (2.4, "Hiện chú thích dưới màn hình")]))

    atom_form = [(f"{Z}p⁺", PINK), (" + ", DIM), (f"{N}n⁰", PURPLE), (" + ", DIM), (f"{Z}e⁻", BLUE)]
    sc.append(dict(
        id="atom", name="Cấu tạo nguyên tử", dur=4.8, stage=stage_atom, tag=T("tag_atom"),
        formula=atom_form, t_formula=0.5,
        rows=[(T("l_proton"), PINK, T("v_nuc", n=Z), 0.9),
              (T("l_neutron"), PURPLE, T("v_nuc", n=N) if N else T("v_none"), 1.6),
              (T("l_electron"), BLUE, T("v_shell", n=Z, sh=sh), 2.3)],
        caption=cap["atom"], t_caption=3.4,
        visual=f"Hạt nhân gồm {Z} proton (hồng) và {N} nơtron (tím); {Z} electron (xanh) chạy trên {len(el['shells'])} lớp vỏ ({sh}).",
        sfx=[(0.05, "whoosh", dict(dur=0.5, f0=200, f1=2500, gain=0.25)), (0.35, "pop", dict(f=420, dur=0.2, gain=0.6)),
             (0.9, "whoosh", dict(dur=0.9, f0=300, f1=1800, gain=0.2)), (1.5, "chime", dict(f=1175, dur=1.2, gain=0.3, pan=0.3))] +
            [(1.4 + min(0.07, 1.35 / max(min(Z, 18), 1)) * i, "tick",
              dict(f=1300 + int(900 * i / max(min(Z, 18) - 1, 1)), dur=0.035, gain=0.15,
                   pan=-0.4 + 0.8 * i / max(min(Z, 18) - 1, 1))) for i in range(min(Z, 18))],
        tl=[(0.3, "Hạt nhân xuất hiện"), (0.9, "Các lớp vỏ electron vẽ ra"), (1.4, f"{Z} electron lần lượt hiện và quay"),
            (2.6, "Chú giải số hạt ở đáy màn hình")]))

    sc.append(dict(
        id="table", name="Vị trí trong bảng tuần hoàn", dur=4.8, stage=stage_table, tag=T("tag_table"),
        formula=[("Z = ", DIM), (str(Z), PINK)], t_formula=0.4,
        rows=[(T("l_group"), PINK, T("v_col", g=el["group"]), 2.5), (T("l_period"), PURPLE, T("v_row", p=el["period"]), 2.8),
              (T("l_type"), BLUE, etype(el), 3.1)],
        caption=cap["table"], t_caption=1.9,
        visual=f"Bảng tuần hoàn hiện dần từng ô; ô {sym} sáng lên, cả cột nhóm {el['group']} được tô tím, nhãn chu kỳ {el['period']} chạy ngang.",
        sfx=[(0.05, "whoosh", dict(dur=0.5, f0=200, f1=2500, gain=0.25))] +
            [(0.28 + i * 0.045, "tick", dict(f=600 + i * 35, dur=0.035, gain=0.16, pan=-0.5 + i / 27)) for i in range(27)] +
            [(1.9, "chime", dict(f=1319, dur=1.6, gain=0.4)), (1.9, "pop", dict(f=900, dur=0.2, gain=0.5)),
             (2.5, "tick", dict(f=1800, dur=0.05, gain=0.25)), (3.1, "tick", dict(f=1800, dur=0.05, gain=0.25))],
        tl=[(0.25, "Các ô nguyên tố hiện theo làn sóng"), (1.9, f"Ô {sym} sáng và phát xung"),
            (2.5, f"Nhãn NHÓM {el['group']}, tô màu cả cột"), (2.8, f"Nhãn CHU KỲ {el['period']}"), (3.3, f"Dòng 'nguyên tố số {Z}'")]))

    kind = cp["kind"]
    if kind == "none":
        c_sfx = [(0.9, "whoosh", dict(dur=0.8, f0=200, f1=1800, gain=0.3)), (2.0, "bonk", dict()), (2.0, "tick", dict(f=900, dur=0.06, gain=0.4)),
                 (2.6, "pop", dict(f=330, dur=0.2, gain=0.5))]
        c_vis = f"Hai nguyên tử {sym} lao lại gần, chạm nhau rồi bật ra; hiện dấu X đỏ và chữ '{cp['big']}'."
        c_tl = [(0.9, f"Hai nguyên tử {sym} tiến lại gần"), (2.0, "Chạm nhau, bật ra"), (2.4, "Dấu X đỏ"), (2.8, f"Chữ lớn '{cp['big']}'")]
        c_tag = "LIÊN KẾT"
    else:
        c_sfx = [(0.9, "whoosh", dict(dur=1.4, f0=200, f1=2600, gain=0.38))]
        if kind == "ionic":
            c_sfx += [(1.9, "zap", dict(gain=0.45)), (2.35, "boom", dict(gain=0.25)), (2.4, "chime", dict(f=988, dur=1.6, gain=0.4)), (2.85, "pop", dict(f=560, dur=0.2, gain=0.55))]
            c_vis = "Nguyên tử tiến lại gần; một electron nhảy từ nguyên tử này sang nguyên tử kia, hai ion mang điện trái dấu hút nhau."
            c_tl = [(0.9, "Các nguyên tử tiến lại gần"), (1.5, "Electron chuyển từ nguyên tử cho sang nguyên tử nhận"), (2.35, "Chớp sáng, hiện điện tích ion"),
                    (2.8, f"Chữ lớn '{cp['big']}'"), (3.2, "Nhãn trên đầu màn hình")]
        else:
            c_sfx += [(2.35, "tick", dict(f=1800, dur=0.05, gain=0.5)), (2.35, "boom", dict(gain=0.35)), (2.4, "chime", dict(f=988, dur=1.6, gain=0.4)),
                      (2.45, "sparkles", dict(dur=0.9, count=14, gain=0.18, seed=2)), (2.85, "pop", dict(f=560, dur=0.2, gain=0.55))]
            c_vis = "Các nguyên tử tiến lại gần, liên kết hiện ra, các electron dùng chung quay quanh liên kết."
            c_tl = [(0.9, "Các nguyên tử tiến lại gần"), (2.35, "Chớp sáng, liên kết hiện ra"), (2.8, f"Chữ lớn '{cp['big']}'"), (3.2, "Nhãn trên đầu màn hình")]
        c_tag = T("tag_molecule") if cp["mol"] in ("H2", "O2", "N2", "F2", "Cl2", "Br2", "P4") else T("tag_compound")
    sc.append(dict(
        id="compound", name="Liên kết hoá học", dur=5.2, stage=stage_compound, tag=c_tag,
        formula=cf(cp["formula"]), t_formula=0.4, rows=[(a, COL[b], c, tt) for (a, b, c), tt in zip(cp["rows"], (2.5, 2.8, 3.1))],
        caption=cap["compound"], t_caption=3.0, visual=c_vis, sfx=c_sfx, tl=c_tl))

    if rx["kind"] == "none":
        res_txt = rx.get("result") or T("no_rx").upper()
        r_sfx = [(0.6, "whoosh", dict(dur=1.2, f0=100, f1=1500, gain=0.3)), (T_HIT, "bonk", dict()), (T_HIT, "tick", dict(f=900, dur=0.06, gain=0.4)),
                 (T_HIT + 1.0, "pop", dict(f=300, dur=0.2, gain=0.5))]
        r_vis = f"{sym} và O₂ lao vào nhau rồi bật ra, không có phản ứng; dấu X đỏ và dòng chữ '{res_txt}'."
        r_tl = [(0.6, "Hai chất tiến lại gần, rung nhẹ"), (T_HIT, "Va chạm, bật ra"), (T_HIT + 0.3, "Dấu X đỏ"), (T_HIT + 1.0, f"Chữ lớn '{res_txt}'")]
    else:
        r_sfx = [(0.6, "whoosh", dict(dur=1.7, f0=100, f1=1800, gain=0.42)), (T_HIT, "boom", dict(gain=0.95)),
                 (T_HIT + 0.05, "sparkles", dict(dur=1.1, count=26, gain=0.25, seed=9)), (T_HIT + 0.55, "chime", dict(f=523, dur=1.8, gain=0.3)),
                 (T_HIT + 0.62, "chime", dict(f=784, dur=1.8, gain=0.25)), (T_HIT + 1.2, "pop", dict(f=500, dur=0.2, gain=0.5))]
        r_vis = f"Các chất tham gia rung mạnh và lao vào nhau, chớp nổ cùng tia sáng, sản phẩm bay ra; dòng '{rx['note']}' ở trên, phương trình ở dưới."
        r_tl = [(0.6, "Chất tham gia tiến lại gần, rung mạnh dần"), (T_HIT, "Chớp nổ, hạt sáng toả ra"), (T_HIT + 0.1, "Sản phẩm bay ra hai bên"),
                (T_HIT + 0.5, f"Dòng '{rx['note']}'"), (T_HIT + 1.2, "Vế phải của phương trình")]
    r_formula = [(reaction_text(rx["reactants"]), PINK), (" → ", DIM), (reaction_text(rx["products"]) if rx["kind"] != "none" else T("no_rx"), BLUE)]
    sc.append(dict(
        id="reaction", name="Phản ứng", dur=5.6, stage=stage_reaction, tag=T("tag_reaction"),
        formula=r_formula, t_formula=0.4, rows=[(a, COL[b], c, tt) for (a, b, c), tt in zip(rx["rows"], (0.9, 1.2, 3.2))],
        caption=cap["reaction"], t_caption=3.4, visual=r_vis, sfx=r_sfx, tl=r_tl))

    nxt_cap = T("next_cap", n=ename(nxt), s=nxt["symbol"]) if nxt else T("no_next")
    sc.append(dict(
        id="facts", name="Sự thật thú vị", dur=4.6, stage=stage_outro, tag=T("tag_facts"), tile=tile,
        formula=[(f"{el['mass']} u", YELLOW)], t_formula=0.5,
        rows=[(a, c, b, tt) for (a, b), c, tt in zip(el["facts"], (PINK, PURPLE, BLUE), (0.9, 1.4, 1.9))],
        caption=cap.get("facts", nxt_cap), t_caption=2.6,
        visual="Ô nguyên tố quay lại, các chấm sáng bay quanh; 3 sự thật hiện lần lượt; câu cuối hẹn tập tiếp theo.",
        sfx=[(0.0, "whoosh", dict(dur=0.8, f0=150, f1=3000, gain=0.3))] +
            [(0.35 + k * 0.08, "chime", dict(f=f, dur=2.2, gain=0.28, pan=-0.3 + 0.3 * k)) for k, f in enumerate((523.3, 659.3, 784.0))] +
            [(0.5, "sparkles", dict(dur=1.2, count=20, gain=0.2, seed=4)), (2.0, "sparkles", dict(dur=1.2, count=16, gain=0.18, seed=6)),
             (2.9, "chime", dict(f=1046.5, dur=2.0, gain=0.3))],
        tl=[(0.2, "Ô nguyên tố quay lại"), (0.9, "Hiện 3 sự thật lần lượt"), (2.6, "Câu hẹn tập tiếp theo")]))
    for s_ in sc:
        s_["sfx"] = s_["sfx"] + [(s_["t_formula"], "pop", dict(f=520, dur=0.12, gain=0.35))] + \
            [(r[3], "pop", dict(f=640 + 80 * i, dur=0.12, gain=0.4, pan=-0.3 + 0.3 * i)) for i, r in enumerate(s_["rows"])] + \
            [(s_["t_caption"], "whoosh", dict(dur=0.3, f0=600, f1=5000, gain=0.18))]
    if VOICE_ON:   # cảnh dài ra cho vừa lời đọc: hệ số k kéo giãn hoạt ảnh, phần còn lại giữ hình cuối
        for s_ in sc:
            vp = voice_path(el["_lang"], Z, s_["id"])
            s_["voice"] = vp
            s_["k"], s_["dur"] = fit_dur(s_["dur"], voice_len(vp))
    return sc


# ================================================================== PANEL + CHÚ THÍCH
def draw_panel(img, sc, t):
    d = ImageDraw.Draw(img); oy = PANEL_PAD
    d.rounded_rectangle([0, oy, PANEL_W, oy + PANEL_H], radius=30, fill=PANEL_FILL, outline=PANEL_LINE, width=2)
    tw = sum(text_len(c, MONO_B, 26) + 5 for c in sc["tag"]) + 56
    d.rounded_rectangle([PANEL_W / 2 - tw / 2, oy - 24, PANEL_W / 2 + tw / 2, oy + 24], radius=24, fill=(14, 13, 42), outline=PANEL_LINE, width=2)
    spaced(img, PANEL_W / 2, oy, sc["tag"], MONO_B, 26, (205, 205, 235), 5, "mm")
    fp = ease_out((t - sc["t_formula"]) / 0.4)
    full = "".join(s for s, _ in sc["formula"]); fs = fit_size(MONO_B, full, 54, 880, 30)
    x = PANEL_W / 2 - text_len(full, MONO_B, fs) / 2
    for s, col in sc["formula"]:
        draw_text(img, x, oy + 82 + (1 - fp) * 12, s, MONO_B, fs, mix(PANEL_FILL, col, fp), "lm"); x += text_len(s, MONO_B, fs)
    dp = ease_out((t - sc["t_formula"]) / 0.6)
    d.line([(PANEL_W / 2 - 440 * dp, oy + 134), (PANEL_W / 2 + 440 * dp, oy + 134)], fill=(52, 58, 116), width=2)
    for i, (lab, col, val, tr) in enumerate(sc["rows"]):
        p = ease_out((t - tr) / 0.35); y = oy + 186 + i * 68; xo = (1 - p) * 26
        spaced(img, 44 + xo, y, lab, MONO_B, 28, mix(PANEL_FILL, col, p), 4, "lm")
        vs = fit_size(MONO_B, val, 34, PANEL_W - 400 - 34, 24)
        draw_text(img, 400 + xo, y, val, MONO_B, vs, mix(PANEL_FILL, WHITE, p), "lm")


def draw_caption(img, sc, t):
    p = ease_out((t - sc["t_caption"]) / 0.45)
    if p <= 0:
        return
    size = fit_size(INTER_BOLD, sc["caption"], 62, 980, 40)
    draw_text(img, W / 2, 60 + (1 - p) * 22, sc["caption"], INTER_BOLD, size, mix(BG_DARK, WHITE, p), "mm")


# ================================================================== DỰNG KHUNG HÌNH
class Ctx:
    def __init__(self, el):
        self.el = el; self.scenes = build_scenes(el)
        self.starts = [sum(s["dur"] for s in self.scenes[:i]) for i in range(len(self.scenes))]
        self.total = sum(s["dur"] for s in self.scenes); self.title = make_title(el)


def render_frame(cx, si, t):
    sc, el = cx.scenes[si], cx.el
    dur = sc["dur"]
    g = min(1.0 if si == 0 else ease_out(t / 0.3), 1.0 if si == len(cx.scenes) - 1 else ease_out((dur - t) / 0.3))
    f = get_bg().copy()
    tp = ease_out(t / 0.9) if si == 0 else 1.0
    tl = cx.title
    if tp < 1:
        tl = cx.title.copy(); tl.putalpha(cx.title.getchannel("A").point(lambda v: int(v * tp)))
    f.paste(tl, (0, int((1 - tp) * -36)), tl)
    te = t / sc.get("k", 1.0)   # thời gian hoạt ảnh (cảnh bị kéo giãn thì chạy chậm lại)
    st = Stage(); sc["stage"](te, st, el, sc); layer = st.result()
    box = (0, STAGE_Y, W, STAGE_Y + STAGE_H); base = f.crop(box)
    comp = base.convert("RGBA"); comp.alpha_composite(layer); comp = comp.convert("RGB")
    f.paste(Image.blend(base, comp, g) if g < 1 else comp, box[:2])
    pbox = (PANEL_X, PANEL_Y - PANEL_PAD, PANEL_X + PANEL_W, PANEL_Y + PANEL_H); pb = f.crop(pbox); pc = pb.copy()
    draw_panel(pc, sc, te); f.paste(Image.blend(pb, pc, g) if g < 1 else pc, pbox[:2])
    cbox = (0, CAP_Y - 60, W, CAP_Y + 60); cb = f.crop(cbox); cc = cb.copy()
    draw_caption(cc, sc, te); f.paste(Image.blend(cb, cc, g) if g < 1 else cc, cbox[:2])
    gt = cx.starts[si] + t
    fade = min(1.0, gt / 0.35, (cx.total - gt) / 0.7)
    if fade < 1:
        f = Image.blend(Image.new("RGB", f.size, (0, 0, 0)), f, clamp(fade))
    return f


# ================================================================== ÂM THANH
SR = 44100
_rng = np.random.default_rng(7)


def _tvlp(x, fc):
    a = 1 - np.exp(-2 * np.pi * fc / SR); y = np.empty_like(x); s = 0.0
    for i in range(len(x)):
        s += a[i] * (x[i] - s); y[i] = s
    return y


def whoosh(dur=0.6, f0=200, f1=5000, gain=0.5):
    n = int(dur * SR); x = _rng.standard_normal(n); fc = np.geomspace(f0, f1, n)
    y = _tvlp(_tvlp(x, fc), fc) * np.sin(np.linspace(0, np.pi, n)) ** 2
    return y / (np.max(np.abs(y)) + 1e-9) * gain


def pop(f=700, dur=0.14, gain=0.5):
    n = int(dur * SR); t = np.arange(n) / SR
    ph = 2 * np.pi * np.cumsum(260 + (f - 260) * np.exp(-t * 35)) / SR
    return np.sin(ph) * np.exp(-t * 26) * (1 - np.exp(-t * 700)) * gain


def tick(f=1400, dur=0.035, gain=0.3):
    n = int(dur * SR); t = np.arange(n) / SR
    return np.sin(2 * np.pi * f * t) * np.exp(-t * 170) * gain


def chime(f=880, dur=1.5, gain=0.35):
    n = int(dur * SR); t = np.arange(n) / SR; y = np.zeros(n)
    for k, (m, a) in enumerate(((1, 1.0), (2.01, 0.5), (2.76, 0.3), (5.4, 0.12))):
        y += a * np.sin(2 * np.pi * f * m * t) * np.exp(-t * (2.6 + 2.2 * k))
    y *= (1 - np.exp(-t * 900))
    return y / (np.max(np.abs(y)) + 1e-9) * gain


def zap(gain=0.4):
    n = int(0.3 * SR); t = np.arange(n) / SR
    ph = 2 * np.pi * np.cumsum(1100 * np.exp(-t * 9) + 140) / SR
    return (np.sin(ph) + 0.35 * np.sin(3 * ph)) * np.exp(-t * 9) * gain


def boom(gain=0.9):
    n = int(1.3 * SR); t = np.arange(n) / SR
    low = np.sin(2 * np.pi * np.cumsum(150 * np.exp(-t * 5) + 34) / SR) * np.exp(-t * 3.6)
    nz = _tvlp(_rng.standard_normal(n), np.geomspace(1800, 120, n)) * np.exp(-t * 5)
    y = low + 0.8 * nz / (np.max(np.abs(nz)) + 1e-9)
    return y / (np.max(np.abs(y)) + 1e-9) * gain


def bonk(gain=0.55):
    n = int(0.35 * SR); t = np.arange(n) / SR
    ph = 2 * np.pi * np.cumsum(190 * np.exp(-t * 14) + 90) / SR
    return np.sin(ph) * np.exp(-t * 12) * gain


def sparkles(dur=1.0, count=16, gain=0.2, seed=5):
    r = np.random.default_rng(seed); n = int(dur * SR); y = np.zeros(n)
    for _ in range(count):
        s = int(r.uniform(0, 0.8) * SR); tk = tick(r.uniform(2600, 6800), 0.05, r.uniform(0.4, 1.0)); e = min(n, s + len(tk))
        y[s:e] += tk[: e - s]
    return y * gain


def pad(dur, gain=0.05):
    n = int(dur * SR); t = np.arange(n) / SR
    y = (0.5 * np.sin(2 * np.pi * 55 * t) + 0.35 * np.sin(2 * np.pi * 82.4 * t) + 0.25 * np.sin(2 * np.pi * 110.3 * t)) * (0.75 + 0.25 * np.sin(2 * np.pi * 0.11 * t))
    return y * np.clip(t / 1.5, 0, 1) * np.clip((dur - t) / 2.0, 0, 1) * gain


SFX_FN = dict(pop=pop, whoosh=whoosh, chime=chime, tick=tick, zap=zap, boom=boom, sparkles=sparkles, bonk=bonk)
SFX_VI = dict(pop="tiếng pop", whoosh="tiếng whoosh", chime="tiếng chuông", tick="tiếng tích", zap="tiếng điện (zap)",
              boom="tiếng nổ trầm", sparkles="tiếng lấp lánh", bonk="tiếng 'bộp' trầm")


def write_wav(path, x):
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm.tobytes())


def load_wav(path):
    with wave.open(path, "rb") as w:
        ch, sr, n = w.getnchannels(), w.getframerate(), w.getnframes()
        x = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float64) / 32768
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if sr != SR:
        raise RuntimeError(f"{path}: tần số lấy mẫu {sr} (cần {SR}); xoá file trong work/tts rồi chạy lại lệnh tts")
    return x


def build_audio(cx, path):
    n = int((cx.total + 0.5) * SR); L = np.zeros(n); R = np.zeros(n)
    p = pad(cx.total + 0.4); L[: len(p)] += p; R[: len(p)] += p
    for sc, T0 in zip(cx.scenes, cx.starts):
        k = sc.get("k", 1.0)                      # cảnh bị kéo giãn thì hiệu ứng âm thanh giãn theo
        for t, kind, kw in sc["sfx"]:
            kw = dict(kw); pan = kw.pop("pan", 0.0)
            snd = SFX_FN[kind](**kw); s = int((T0 + t * k) * SR)
            if 0 <= s < n:
                e = min(n, s + len(snd)); ang = (pan + 1) * math.pi / 4
                L[s:e] += snd[: e - s] * math.cos(ang); R[s:e] += snd[: e - s] * math.sin(ang)
    if VOICE_ON:
        V = np.zeros(n)
        for sc, T0 in zip(cx.scenes, cx.starts):
            if "voice" in sc:
                v = load_wav(sc["voice"]); s = int((T0 + VOICE_LEAD) * SR); e = min(n, s + len(v))
                if s < n:
                    V[s:e] += v[: e - s]
        # hiệu ứng âm thanh nhỏ lại và còn ~35% khi có người nói, để giọng đọc nghe rõ
        w = int(0.25 * SR); env = np.convolve((np.abs(V) > 0.02).astype(float), np.ones(w) / w, mode="same")
        duck = 1 - 0.65 * np.minimum(1.0, env * 2)
        base = 0.5 / max(np.max(np.abs(L)), np.max(np.abs(R)), 1e-9)
        L = L * base * duck + V; R = R * base * duck + V
    k = 0.89 / max(np.max(np.abs(L)), np.max(np.abs(R)), 1e-9)
    pcm = (np.clip(np.stack([L * k, R * k], axis=1), -1, 1) * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm.tobytes())


# ================================================================== LỜI ĐỌC + GIỌNG ĐỌC (TTS)
VOICE_DIR = os.path.join(HERE, "voice")      # nơi đặt file ghi âm riêng khi dùng engine "files"
DEFAULT_VOICE = {"vi": "vi-VN-HoaiMyNeural", "en": "en-US-AndrewNeural"}
_SUB = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
_SPEAK = {
    "vi": [(" °C", " độ C"), ("°C", " độ C"), ("≈", "khoảng "), ("−", "âm "), ("%", " phần trăm"), ("→", " tạo ra "), (" + ", " cộng ")],
    "en": [(" °C", " degrees Celsius"), ("°C", " degrees Celsius"), ("≈", "about "), ("−", "minus "), ("%", " percent"), ("→", " makes "), (" + ", " plus ")],
}


def speakable(s, lang):
    """Đổi ký hiệu khó đọc (H₂, ≈, %, ...) thành chữ mà TTS đọc đúng."""
    s = re.sub("[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]", "", s.translate(_SUB))
    for a, b in _SPEAK[lang]:
        s = s.replace(a, b)
    for ch in "“”()\"":
        s = s.replace(ch, "")
    return re.sub(r"\s+", " ", s).strip()


def _nice(label):
    s = " ".join(w if any(c in "₀₁₂₃₄₅₆₇₈₉" for c in w) else w.lower() for w in label.split())
    return s[:1].upper() + s[1:]


def auto_narration(el, sid):
    """Lời đọc tự sinh từ dữ liệu JSON (đọc lại các chú thích trên màn hình)."""
    lang = el["_lang"]; S = STR[lang]; nm = ename(el, lang)
    c = lambda s: s.strip().rstrip(".")
    if sid == "intro":
        return S["n_intro"].format(name=nm, sym=el["symbol"], z=el["z"], cap=c(el["intro"]["caption"]))
    if sid == "atom":
        return S["n_atom"].format(name=nm.lower() if lang == "en" else nm, cap=c(el["captions"]["atom"]))
    if sid == "table":
        return S["n_table"].format(name=nm, g=el["group"], p=el["period"], cap=c(el["captions"]["table"]))
    if sid == "compound":
        return S["n_compound"].format(cap=c(el["captions"]["compound"]))
    if sid == "reaction":
        return S["n_reaction"].format(cap=c(el["captions"]["reaction"]))
    nxt = el.get("next")
    facts = " ".join(f"{_nice(l)}: {c(v)}." for l, v in el["facts"])
    return S["n_facts"].format(facts=facts, nxt=S["n_next"].format(n=ename(nxt, lang)) if nxt else S["n_nonext"])


def narration_text(el, sid):
    """Lời đọc của một cảnh: ưu tiên khoá "narration" trong JSON, không có thì tự sinh."""
    return el.get("narration", {}).get(sid) or auto_narration(el, sid)


def fit_dur(dur0, voice_d):
    """Cảnh dài dur0 giây, lời đọc dài voice_d giây -> (hệ số kéo giãn, thời lượng cảnh mới)."""
    need = VOICE_LEAD + voice_d + VOICE_TAIL
    k = max(1.0, min(MAX_STRETCH, need / dur0))
    return k, math.ceil(max(dur0 * k, need) * FPS - 1e-6) / FPS


def estimate_total(el):
    lang = el["_lang"]; set_lang(lang)
    return sum(fit_dur(sc["dur"], len(speakable(narration_text(el, sc["id"]), lang)) / CPS[lang])[1] for sc in build_scenes(el))


def tts_cfg(lang):
    cfg = dict(CFG.get("tts", {}).get(lang, {}))
    cfg.setdefault("engine", "edge"); cfg.setdefault("voice", DEFAULT_VOICE[lang])
    if TTS_ENGINE_OVERRIDE:
        cfg["engine"] = TTS_ENGINE_OVERRIDE
    return cfg


def voice_path(lang, z, sid):
    return os.path.join(WORK_DIR, "tts", lang, f"{z:02d}_{sid}.wav")


def voice_len(path):
    if not os.path.exists(path):
        raise RuntimeError(f"chưa có giọng đọc: {path}\nChạy `python render.py tts N --lang vi|en` trước (lệnh render tự chạy bước này).")
    with wave.open(path, "rb") as w:
        return w.getnframes() / w.getframerate()


def _mock_speech(text, lang, path):
    """Giọng giả (tiếng ù theo từng từ) có độ dài gần bằng giọng thật; chỉ để thử luồng dựng, KHÔNG dùng để đăng."""
    rng = np.random.default_rng(3); out = []
    for wd in text.split():
        d = max(0.12, (len(wd) + 1) / CPS[lang]); m = int(d * SR); t = np.arange(m) / SR
        f = 120 + 70 * rng.random(); env = np.sin(np.pi * np.arange(m) / m) ** 0.7
        out.append(0.4 * env * (np.sin(2 * np.pi * f * t) + 0.5 * np.sin(4 * np.pi * f * t)))
        out.append(np.zeros(int((0.22 if wd.endswith((".", "!", "?")) else 0.05) * SR)))
    write_wav(path, np.concatenate(out))


def _finish_wav(src, dst):
    """Đổi về wav mono 44.1 kHz, cắt khoảng lặng hai đầu, chuẩn hoá âm lượng."""
    tmp = dst + ".raw.wav"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-ar", str(SR), "-ac", "1", "-sample_fmt", "s16", tmp], check=True)
    v = load_wav(tmp); os.remove(tmp)
    idx = np.where(np.abs(v) > 0.004)[0]
    if len(idx):
        v = v[max(0, idx[0] - int(0.03 * SR)): idx[-1] + int(0.08 * SR)]
    write_wav(dst, v * (0.8 / max(np.max(np.abs(v)), 1e-9)))


def synth(text, lang, cfg, z, sid, out_wav):
    eng = cfg["engine"]; os.makedirs(os.path.dirname(out_wav), exist_ok=True); raw = out_wav[:-4] + ".src"
    if eng == "edge":
        try:
            import asyncio, edge_tts
        except ImportError:
            raise RuntimeError("Thiếu thư viện edge-tts: chạy `pip install edge-tts` (cần Internet khi tạo giọng).")
        raw += ".mp3"

        async def go():
            await asyncio.wait_for(
                edge_tts.Communicate(text, cfg["voice"], rate=cfg.get("rate", "+0%")).save(raw),
                timeout=30,
            )
        import time as _time
        last_err = None
        for _attempt in range(5):
            try:
                asyncio.run(go())
                last_err = None
                _time.sleep(0.4)
                break
            except Exception as exc:
                last_err = exc
                if _attempt < 4:
                    _time.sleep(1.5 * (_attempt + 1))
        if last_err is not None:
            raise RuntimeError(f"edge-tts thất bại sau 5 lần thử: {last_err}")
    elif eng == "espeak":
        raw += ".wav"
        subprocess.run(["espeak-ng", "-v", cfg.get("voice", lang), "-s", str(cfg.get("speed", 150)), "-w", raw, text], check=True)
    elif eng == "command":
        raw += ".wav"; tf = out_wav[:-4] + ".txt"; open(tf, "w", encoding="utf-8").write(text)
        subprocess.run(cfg["cmd"].format(text_file=tf, out=raw, lang=lang, voice=cfg.get("voice", "")), shell=True, check=True)
    elif eng == "files":
        found = _voice_files(lang, z, sid)
        if not found:
            raise RuntimeError(f"engine 'files': không thấy {os.path.join(VOICE_DIR, lang, f'{z:02d}_{sid}.wav')} (hoặc .mp3/.m4a/.ogg/.flac)")
        raw = found[0]
    elif eng == "mock":
        raw += ".wav"; _mock_speech(text, lang, raw)
    else:
        raise RuntimeError(f"engine TTS không hợp lệ: {eng!r} (dùng edge, espeak, command, files hoặc mock)")
    _finish_wav(raw, out_wav)
    if eng != "files":
        os.remove(raw)


def _voice_files(lang, z, sid):
    return [p for ext in ("wav", "mp3", "m4a", "ogg", "flac") for p in glob.glob(os.path.join(VOICE_DIR, lang, f"{z:02d}_{sid}.{ext}"))]


def _tts_sig(el, sid):
    """Chữ ký của (lời đọc + cấu hình giọng): đổi lời hoặc đổi giọng thì chữ ký đổi và giọng cũ bị coi là lỗi thời."""
    lang, z = el["_lang"], el["z"]; cfg = tts_cfg(lang)
    extra = [(os.path.getmtime(p), os.path.getsize(p)) for p in _voice_files(lang, z, sid)] if cfg["engine"] == "files" else []
    spoken = speakable(narration_text(el, sid), lang)
    return hashlib.sha1(json.dumps([spoken, cfg, extra], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16], spoken


def voice_state(el, sid):
    """'missing' (chưa có), 'stale' (lời hoặc giọng đã đổi), 'ok'."""
    wav = voice_path(el["_lang"], el["z"], sid); meta = wav[:-4] + ".json"
    if not (os.path.exists(wav) and os.path.exists(meta)):
        return "missing"
    return "ok" if json.load(open(meta, encoding="utf-8")).get("sig") == _tts_sig(el, sid)[0] else "stale"


def ensure_tts(el, force=False):
    """Tạo (hoặc dùng lại) file giọng đọc cho 6 cảnh của một nguyên tố; trả về {cảnh: số giây}."""
    lang, z = el["_lang"], el["z"]; cfg = tts_cfg(lang); res = {}
    for sid in SCENE_IDS:
        sig, spoken = _tts_sig(el, sid); wav = voice_path(lang, z, sid); meta = wav[:-4] + ".json"
        if force or voice_state(el, sid) != "ok":
            synth(spoken, lang, cfg, z, sid, wav)
            json.dump({"sig": sig, "text": narration_text(el, sid), "engine": cfg["engine"]}, open(meta, "w", encoding="utf-8"), ensure_ascii=False)
            print(f"  giọng đọc {z:02d} {sid} [{lang}/{cfg['engine']}]: {voice_len(wav):.1f}s", flush=True)
        res[sid] = voice_len(wav)
    return res


def _srt_t(x):
    ms = int(round(x * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_srt(cx, path):
    """Phụ đề .srt (tải kèm lên YouTube), chia theo câu của lời đọc."""
    cues = []
    for sc, T0 in zip(cx.scenes, cx.starts):
        if "voice" not in sc:
            continue
        d = voice_len(sc["voice"]); parts = [p for p in re.split(r"(?<=[.!?])\s+", narration_text(cx.el, sc["id"]).strip()) if p]
        tot = sum(len(p) for p in parts) or 1; t = T0 + VOICE_LEAD
        for p in parts:
            cues.append((t, t + d * len(p) / tot, p)); t += d * len(p) / tot
    with open(path, "w", encoding="utf-8") as f:
        for i, (a, b, p) in enumerate(cues, 1):
            f.write(f"{i}\n{_srt_t(a)} --> {_srt_t(b)}\n{p}\n\n")


# ================================================================== KỊCH BẢN CHI TIẾT (.md)
def fmt_t(a, b): return f"{int(a // 60)}:{int(a % 60):02d}–{int(b // 60)}:{int(b % 60):02d}"


def video_meta(el, lang="vi"):
    z, s_, nxt = el["z"], el["symbol"], el.get("next")
    if lang == "en":
        n, pl = el["name_en"], lambda k, w: f"{k} {w}{'' if k == 1 else 's'}"
        title = f"{n} ({s_}) in 30 Seconds | Element {z} #chemistry"
        desc = (f"#chemistry #{n.lower()} #shorts\n\n{n} ({s_}) is element number {z} in the periodic table: "
                f"{pl(z, 'proton')}, {pl(el['neutrons'], 'neutron')}, {pl(z, 'electron')}. {el['reaction']['seo']}\n\n"
                + (f"Subscribe for the next element: {nxt['name_en']} (number {z + 1})." if nxt else "Subscribe for the next element."))
        return title, desc
    n = el["name_vi"]
    title = f"{n} ({s_}) trong 30 giây | Nguyên tố số {z} #hoahoc"
    desc = (f"#hoahoc #{el['name_en'].lower()} #shorts\n\n{n} ({el['name_en']}, {s_}) là nguyên tố số {z} trong bảng tuần hoàn: "
            f"{z} proton, {el['neutrons']} nơtron, {z} electron. {el['reaction']['seo']}\n\n"
            + (f"Bấm Đăng ký để xem nguyên tố tiếp theo: {nxt['name_vi']} (số {z + 1})." if nxt else "Bấm Đăng ký để xem nguyên tố tiếp theo."))
    return title, desc


def script_md(raw):
    el = localize(raw, "vi"); en = localize(raw, "en"); set_lang("vi"); set_voice(False)
    cx = Ctx(el); title, desc = video_meta(el, "vi"); etitle, edesc = video_meta(en, "en")
    o = [f"# Kịch bản chi tiết: {el['name_vi']} ({el['symbol']}), nguyên tố số {el['z']}", "",
         f"- **Thời lượng:** {cx.total:.0f} giây khi chưa có giọng đọc (có giọng đọc thì cảnh dài ra cho vừa lời, xem mục Lời đọc) · 1080×1920 (9:16) · 30 fps · hiệu ứng âm thanh + giọng đọc song ngữ VI/EN",
         f"- **Tiêu đề đăng (bản tiếng Việt):** {title}", "- **Mô tả đăng (bản tiếng Việt):**", "", "```text", desc, "```", "",
         f"- **Tiêu đề đăng (bản tiếng Anh):** {etitle}", "- **Mô tả đăng (bản tiếng Anh):**", "", "```text", edesc, "```", "",
         "## Tổng quan 6 cảnh", "", "| # | Thời gian | Cảnh | Chữ chính trên màn hình |", "| --- | --- | --- | --- |"]
    for i, (sc, T0) in enumerate(zip(cx.scenes, cx.starts)):
        o.append(f"| {i + 1} | {fmt_t(T0, T0 + sc['dur'])} | {sc['name']} | {''.join(s for s, _ in sc['formula'])} |")
    o += ["", "Khung cố định ở mọi cảnh: tên nguyên tố cỡ lớn và dòng 'NGUYÊN TỐ SỐ n' ở trên, vùng hoạt ảnh ở giữa, bảng thông tin ở dưới, một dòng chú thích dưới cùng.", ""]
    for i, (sc, T0) in enumerate(zip(cx.scenes, cx.starts)):
        o += [f"## Cảnh {i + 1}: {sc['name']} ({fmt_t(T0, T0 + sc['dur'])})", "", f"**Hình ảnh:** {sc['visual']}", "",
              f"**Nhãn bảng:** {sc['tag']}  ·  **Dòng công thức:** `{''.join(s for s, _ in sc['formula'])}` (hiện lúc {sc['t_formula']:.1f}s)", "",
              "| Giây | Dòng trong bảng | Nội dung |", "| --- | --- | --- |"]
        for lab, _, val, tt in sc["rows"]:
            o.append(f"| {tt:.1f}s | {lab} | {val} |")
        o += ["", f"**Chú thích dưới cùng** (hiện lúc {sc['t_caption']:.1f}s): {sc['caption']}", "", "**Diễn biến theo giây:**", ""]
        for tt, txt in sorted(sc["tl"]):
            o.append(f"- {tt:.1f}s: {txt}")
        o += ["", "**Âm thanh:**", ""]
        seen = []
        for tt, kind, kw in sorted(sc["sfx"], key=lambda e: e[0]):
            if kind == "tick" and len([s for s in seen if s[1] == "tick"]) >= 1 and tt > 0.3 and tt < 1.9 and sc["id"] in ("table", "atom"):
                continue
            seen.append((tt, kind))
            o.append(f"- {tt:.2f}s: {SFX_VI[kind]}")
        if sc["id"] in ("table", "atom"):
            o.append("- (kèm chuỗi tiếng tích nhỏ, mỗi ô hoặc mỗi electron hiện ra một tiếng)")
        o.append("")
    o += ["## Lời đọc (giọng đọc)", "",
          f"Giọng đọc vào sau khi cảnh mở {VOICE_LEAD:g} giây. Lời dài hơn cảnh thì cảnh được kéo giãn (tối đa {MAX_STRETCH:g} lần, quá nữa thì giữ hình cuối). "
          "Muốn tự viết lời: thêm khoá `narration` vào file JSON (xem README).", "", "| Cảnh | Tiếng Việt | English |", "| --- | --- | --- |"]
    for sc in cx.scenes:
        o.append(f"| {sc['name']} | {narration_text(el, sc['id']).replace('|', '/')} | {narration_text(en, sc['id']).replace('|', '/')} |")
    o += ["", f"Độ dài ước tính khi có giọng đọc: tiếng Việt ≈{estimate_total(el):.0f}s, tiếng Anh ≈{estimate_total(en):.0f}s (con số thật có sau khi chạy `python render.py tts {el['z']}`).", ""]
    set_lang("vi")
    o += ["## Ghi chú sản xuất", "", f"- Dữ liệu gốc: `elements/{el['z']:02d}_{el['name_en'].lower()}.json`. Sửa chữ trong file này rồi chạy lại `python render.py render {el['z']}` là video và kịch bản cùng cập nhật.",
          "- Nhạc nền: một lớp âm trầm rất nhẹ chạy suốt video, tắt dần ở cuối; khi có giọng đọc, hiệu ứng và nhạc nền tự nhỏ lại lúc có người nói.",
          "- Bản tiếng Anh dùng phần `en` và `type_en`, `next.name_en` trong cùng file JSON; video ra ở out/vi và out/en.", "- Mọi số liệu cần đối chiếu lại với sách giáo khoa trước khi đăng.", ""]
    return "\n".join(o)


# ================================================================== KIỂM TRA / RENDER / CLI
def load_raw():
    els = {}
    for p in sorted(glob.glob(os.path.join(ELEM_DIR, "*.json"))):
        el = json.load(open(p, encoding="utf-8")); el["_path"] = p; els[el["z"]] = el
    return els


def load_all(lang="vi"):
    return {z: localize(el, lang) for z, el in load_raw().items()}


def strings_of(o, skip_vi=False):
    skip = {"_path", "_lang", "en", "narration"}
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for k, v in o.items():
            if k not in skip and not (skip_vi and k.endswith("_vi")):
                yield from strings_of(v, skip_vi)
    elif isinstance(o, list):
        for v in o:
            yield from strings_of(v, skip_vi)


def check(el):
    errs = []; lang = el["_lang"]
    chars = set("".join(strings_of(el))) - set(" \n")
    for ch in chars:
        for p in (INTER_BLACK, INTER_BOLD):
            if ord(ch) not in cmap(p):
                errs.append(f"font Inter thiếu ký tự {ch!r}")
        if ord(ch) not in cmap(MONO_B) and ord(ch) not in cmap(MONO_FB):
            errs.append(f"font mono thiếu ký tự {ch!r}")
    if lang == "en":
        if not el.get("type_en"):
            errs.append("thiếu khoá type_en")
        if el.get("next") and not el["next"].get("name_en"):
            errs.append("thiếu next.name_en")
        for s in strings_of(el, skip_vi=True):
            if VI_RE.search(s):
                errs.append(f"bản EN còn chữ tiếng Việt: {s!r}")
    cx = Ctx(el)
    for sc in cx.scenes:
        if fit_size(INTER_BOLD, sc["caption"], 62, 980, 10) < 46:
            errs.append(f"[{sc['id']}] chú thích quá dài: {sc['caption']!r}")
        for lab, _, val, _ in sc["rows"]:
            if fit_size(MONO_B, val, 34, PANEL_W - 434, 10) < 28:
                errs.append(f"[{sc['id']}] giá trị quá dài: {val!r}")
            if text_len(lab, MONO_B, 28) + 4 * len(lab) > 340:
                errs.append(f"[{sc['id']}] nhãn quá dài: {lab!r}")
        full = "".join(s for s, _ in sc["formula"])
        if fit_size(MONO_B, full, 54, 880, 10) < 40:
            errs.append(f"[{sc['id']}] công thức quá dài: {full!r}")
    return errs


def render_scene(args):
    z, si, lang, voice = args
    set_lang(lang); set_voice(voice)
    el = load_all(lang)[z]; cx = Ctx(el); sc = cx.scenes[si]
    n = int(round(sc["dur"] * FPS))
    part, final = os.path.join(WORK_DIR, f"{z:02d}_{lang}_s{si}.part.mp4"), os.path.join(WORK_DIR, f"{z:02d}_{lang}_s{si}.mp4")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(FPS), part]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for i in range(n):
        p.stdin.write(render_frame(cx, si, i / FPS).tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError(f"ffmpeg lỗi ở cảnh {si}")
    os.replace(part, final)
    return final


def render_video(z, pool, lang, voice, force=False):
    set_lang(lang); set_voice(voice)
    el = load_all(lang)[z]
    if voice:
        ensure_tts(el, force)
    cx = Ctx(el)
    files = pool.map(render_scene, [(z, i, lang, voice) for i in range(len(cx.scenes))], chunksize=1)
    tag = f"{z:02d}_{lang}"
    lst = os.path.join(WORK_DIR, f"{tag}_list.txt")
    open(lst, "w").write("".join(f"file '{f}'\n" for f in files))
    silent, wav = os.path.join(WORK_DIR, f"{tag}_silent.mp4"), os.path.join(WORK_DIR, f"{tag}_sfx.wav")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", silent], check=True)
    build_audio(cx, wav)
    out_lang_dir = os.path.join(elem_out_dir(el), lang)
    os.makedirs(out_lang_dir, exist_ok=True)
    out = os.path.join(out_lang_dir, f"{z:02d}_{el['name_en'].lower()}.mp4"); part = out + ".part.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", silent, "-i", wav, "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", part], check=True)
    os.replace(part, out)
    if voice:
        write_srt(cx, out[:-4] + ".srt")
    return out, cx.total


def preview(z, lang="vi"):
    set_lang(lang); set_voice(False)
    el = load_all(lang)[z]; cx = Ctx(el)
    shots = [(0, 2.8), (1, 4.0), (2, 3.6), (3, 3.8), (4, 1.9), (4, 3.6), (5, 3.0), (3, 2.2)]
    ims = []
    for si, t in shots:
        im = render_frame(cx, si, t); ims.append(im.resize((W // 2, H // 2), Image.Resampling.LANCZOS))
    for k in range(2):
        sh = Image.new("RGB", (W // 2 * 4, H // 2))
        for i, im in enumerate(ims[k * 4:(k + 1) * 4]):
            sh.paste(im, (i * W // 2, 0))
        sh.save(os.path.join(WORK_DIR, f"preview_{z:02d}_{lang}_{k}.png"))


def pick(arg, els):
    if arg in ("all", "pending"):
        return sorted(els)
    return [int(x) for x in str(arg).split(",") if x.strip()]


def _nonempty(p, min_bytes=1):
    return os.path.isfile(p) and os.path.getsize(p) >= min_bytes


def is_lang_done(raw_el, lang, cmd, voice=True):
    """Kiểm tra nhanh một (nguyên tố, ngôn ngữ) đã Done chưa (chỉ kiểm file đầu ra, không đọc lại cache TTS)."""
    odir = elem_out_dir(raw_el)
    ldir = os.path.join(odir, lang)
    base = f"{raw_el['z']:02d}_{raw_el['name_en'].lower()}"
    mp4 = os.path.join(ldir, base + ".mp4")
    thumbs_ok = all(_nonempty(os.path.join(ldir, f)) for f in ("thumb_doc.png", "thumb_ngang.png", "dang_video.md"))
    script_ok = _nonempty(os.path.join(odir, "kich_ban.md"))
    if cmd == "script":
        return script_ok
    if cmd == "thumbs":
        return thumbs_ok
    if cmd == "tts":
        set_lang(lang)
        el = localize(raw_el, lang)
        return all(voice_state(el, sid) == "ok" for sid in SCENE_IDS)
    render_ok = _nonempty(mp4, 10_000)
    if cmd == "render":
        return render_ok
    if cmd == "build":
        return render_ok and thumbs_ok and script_ok
    return False


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Template video Hoá Học 30 Giây (song ngữ vi/en, có giọng đọc)")
    ap.add_argument("cmd", choices=["check", "preview", "tts", "render", "script", "thumbs", "build", "narration", "web"])
    ap.add_argument("target", nargs="?", default="all", help="số nguyên tố (vd 3), all hoặc pending")
    ap.add_argument("--lang", default="all", choices=["vi", "en", "all"], help="ngôn ngữ video (mặc định: cả hai)")
    ap.add_argument("--no-voice", action="store_true", help="render không có giọng đọc, chỉ hiệu ứng âm thanh")
    ap.add_argument("--engine", default=None, help="ghi đè engine TTS trong config.json: edge, espeak, command, files, mock")
    ap.add_argument("--force", action="store_true", help="tạo lại giọng đọc dù đã có trong work/tts")
    ap.add_argument("--skip-done", action="store_true", help="bỏ qua nguyên tố/ngôn ngữ đã hoàn thành, chỉ chạy phần chưa tạo hoặc tạo dở/lỗi")
    ap.add_argument("--port", type=int, default=8788, help="cổng của bảng điều khiển web (lệnh web)")
    ap.add_argument("--no-browser", action="store_true", help="lệnh web: không tự mở trình duyệt")
    a = ap.parse_args()
    TTS_ENGINE_OVERRIDE = a.engine
    skip_done = (a.skip_done or a.target == "pending") and not a.force
    langs = list(LANGS) if a.lang == "all" else [a.lang]
    raw = load_raw()
    if a.cmd == "check":
        bad = 0
        for lang in langs:
            els = load_all(lang)
            for z in pick(a.target, els):
                e = check(els[z]); est = estimate_total(els[z])
                print(f"{z:02d} {ename(els[z], lang)} [{lang}]: " + ("OK" if not e else "; ".join(e)) + f"   (≈{est:.0f}s nếu có giọng đọc)"); bad += bool(e)
        sys.exit(1 if bad else 0)
    elif a.cmd == "preview":
        for z in pick(a.target, raw):
            for lang in langs:
                preview(z, lang)
    elif a.cmd == "script":
        for z in pick(a.target, raw):
            if skip_done and is_lang_done(raw[z], langs[0], "script"):
                print(f"bỏ qua {z:02d} {raw[z]['name_vi']} (đã có kich_ban.md)", flush=True)
                continue
            odir = elem_out_dir(raw[z]); os.makedirs(odir, exist_ok=True)
            p = os.path.join(odir, "kich_ban.md")
            open(p, "w", encoding="utf-8").write(script_md(raw[z])); print("ghi", p, flush=True)
    elif a.cmd == "thumbs":
        import thumbs
        zs = pick(a.target, raw)
        for z in zs:
            todo = [lg for lg in langs if not (skip_done and is_lang_done(raw[z], lg, "thumbs"))]
            for lg in langs:
                if lg not in todo:
                    print(f"bỏ qua {z:02d} {raw[z]['name_vi']} [{lg}] (đã đủ thumbnail & đăng bài)", flush=True)
            if todo:
                thumbs.generate(str(z), todo)
    elif a.cmd == "build":
        import thumbs
        workers = max(1, int(os.environ.get("CHEM_WORKERS", min(4, os.cpu_count() or 2))))
        zs = pick(a.target, raw)
        voice_on = not a.no_voice
        errs = []
        with Pool(workers) as pool:
            for z in zs:
                todo_langs = [lg for lg in langs if not (skip_done and is_lang_done(raw[z], lg, "build", voice_on))]
                for lg in langs:
                    if lg not in todo_langs:
                        print(f"bỏ qua {z:02d} {raw[z]['name_vi']} [{lg}] (đã hoàn thành trọn bộ)", flush=True)
                if not todo_langs:
                    continue
                try:
                    odir = elem_out_dir(raw[z]); os.makedirs(odir, exist_ok=True)
                    if not (skip_done and is_lang_done(raw[z], todo_langs[0], "script")):
                        p = os.path.join(odir, "kich_ban.md")
                        open(p, "w", encoding="utf-8").write(script_md(raw[z])); print("ghi", p, flush=True)
                    t_langs = [lg for lg in todo_langs if not (skip_done and is_lang_done(raw[z], lg, "thumbs"))]
                    if t_langs:
                        thumbs.generate(str(z), t_langs)
                    for lang in todo_langs:
                        if skip_done and is_lang_done(raw[z], lang, "render", voice_on):
                            print(f"bỏ qua render {z:02d} [{lang}] (đã có video)", flush=True)
                            continue
                        out, total = render_video(z, pool, lang, voice_on, a.force)
                        print(f"xong {out}  ({total:.1f}s)", flush=True)
                    print(f"==> Hoàn tất trọn bộ: {odir}", flush=True)
                except Exception as exc:
                    print(f"LỖI {z:02d} {raw[z]['name_vi']}: {exc}", flush=True)
                    errs.append((z, str(exc)))
        if errs:
            print(f"Có {len(errs)} nguyên tố bị lỗi: " + ", ".join(f"{z:02d}" for z, _ in errs), flush=True)
            sys.exit(1)
    elif a.cmd == "narration":     # dữ liệu lời đọc dạng JSON cho bảng điều khiển web
        z = int(a.target); out = {}
        for lang in LANGS:
            set_lang(lang); el = localize(raw[z], lang); out[lang] = {}
            for sid in SCENE_IDS:
                wav = voice_path(lang, z, sid); txt = narration_text(el, sid)
                out[lang][sid] = dict(text=txt, auto=auto_narration(el, sid), override=bool(el["narration"].get(sid)), state=voice_state(el, sid),
                                      voice_sec=round(voice_len(wav), 2) if os.path.exists(wav) else None,
                                      est_sec=round(len(speakable(txt, lang)) / CPS[lang], 1))
        print(json.dumps(out, ensure_ascii=False))
    elif a.cmd == "web":
        from webui import serve
        serve(a.port, not a.no_browser)
    elif a.cmd == "tts":
        errs = []
        for z in pick(a.target, raw):
            for lang in langs:
                if skip_done and is_lang_done(raw[z], lang, "tts"):
                    print(f"bỏ qua {z:02d} {raw[z]['name_vi']} [{lang}] (đã đủ giọng đọc)", flush=True)
                    continue
                try:
                    set_lang(lang); el = localize(raw[z], lang)
                    d = ensure_tts(el, a.force)
                    print(f"{z:02d} {ename(el, lang)} [{lang}]: " + ", ".join(f"{k} {v:.1f}s" for k, v in d.items()), flush=True)
                except Exception as exc:
                    print(f"LỖI TTS {z:02d} [{lang}]: {exc}", flush=True)
                    errs.append((z, lang))
        if errs:
            sys.exit(1)
    elif a.cmd == "render":
        workers = max(1, int(os.environ.get("CHEM_WORKERS", min(4, os.cpu_count() or 2))))
        voice_on = not a.no_voice
        errs = []
        with Pool(workers) as pool:
            for z in pick(a.target, raw):
                for lang in langs:
                    if skip_done and is_lang_done(raw[z], lang, "render", voice_on):
                        print(f"bỏ qua {z:02d} {raw[z]['name_vi']} [{lang}] (đã có video)", flush=True)
                        continue
                    try:
                        out, total = render_video(z, pool, lang, voice_on, a.force)
                        print(f"xong {out}  ({total:.1f}s)", flush=True)
                    except Exception as exc:
                        print(f"LỖI render {z:02d} [{lang}]: {exc}", flush=True)
                        errs.append((z, lang))
        if errs:
            sys.exit(1)
