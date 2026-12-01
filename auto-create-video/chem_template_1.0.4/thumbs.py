#!/usr/bin/env python3
"""Sinh thumbnail song ngữ (VI/EN) + gói thông tin đăng bài (tiêu đề, A/B test, mô tả, tags, pinned comment, fact-check).

Chạy độc lập:
    python thumbs.py [N|all] [--lang vi|en|all]
Hoặc qua render.py:
    python render.py thumbs [N|all] [--lang vi|en|all]

Kết quả:
    thumbnails/<lang>/NN_ten_doc.png     (1080x1920, ảnh bìa Shorts/Reels/TikTok)
    thumbnails/<lang>/NN_ten_ngang.png   (1280x720, ảnh bìa ngang 16:9)
    dang_video/<lang>/NN_ten.md          (thông tin đăng chi tiết từng video)
    dang_video/<lang>/TONG_HOP.md        (tổng hợp tất cả nguyên tố)
"""
import argparse
import os
import numpy as np
from PIL import Image, ImageDraw

import render as R
from render import (
    CFG, INTER_BLACK, INTER_BOLD, WHITE, PINK, PURPLE, BLUE,
    draw_text, fit_size, spaced, make_tile, accent, glow_sprite,
    load_all, video_meta, ename, watermark, LANGS,
)

HERE = R.HERE
OUT_DIR = R.OUT_DIR

# Dòng chữ lớn mặc định trên thumbnail (2 dòng, mỗi dòng ngắn) cho 10 nguyên tố đầu.
# Có thể ghi đè trực tiếp trong file JSON nguyên tố bằng khoá "thumb_hook": ["DÒNG 1", "DÒNG 2"]
# (và trong "en": {"thumb_hook": ["LINE 1", "LINE 2"]}).
DEFAULT_HOOK = {
    "vi": {
        1: ("NGUYÊN TỐ", "NHẸ NHẤT"),
        2: ("NHẸ HƠN", "KHÔNG KHÍ"),
        3: ("KIM LOẠI", "NHẸ NHẤT"),
        4: ("NHẸ MÀ", "RẤT CỨNG"),
        5: ("HÀN THE", "LÀ GÌ?"),
        6: ("KIM CƯƠNG", "VÀ THAN CHÌ"),
        7: ("CHIẾM 78%", "KHÔNG KHÍ"),
        8: ("CHẤT KHÍ", "ĐỂ THỞ"),
        9: ("ĐỘ ÂM ĐIỆN", "LỚN NHẤT"),
        10: ("ĐÈN NEON", "PHÁT SÁNG"),
    },
    "en": {
        1: ("LIGHTEST", "ELEMENT"),
        2: ("LIGHTER THAN", "AIR"),
        3: ("LIGHTEST", "METAL"),
        4: ("LIGHT YET", "RIGID"),
        5: ("WHAT IS", "BORAX?"),
        6: ("DIAMOND", "& GRAPHITE"),
        7: ("78% OF", "OUR AIR"),
        8: ("THE GAS", "YOU BREATHE"),
        9: ("MOST", "REACTIVE"),
        10: ("GLOWING", "NEON SIGNS"),
    },
}


def hook_for(el, lang):
    """Lấy 2 dòng chữ lớn cho thumbnail: ưu tiên JSON thumb_hook -> DEFAULT_HOOK -> tự sinh an toàn."""
    h = el.get("thumb_hook")
    if isinstance(h, list) and len(h) >= 2 and (str(h[0]).strip() or str(h[1]).strip()):
        return (str(h[0]).strip().upper(), str(h[1]).strip().upper())
    if isinstance(h, str) and h.strip():
        parts = [p.strip().upper() for p in h.splitlines() if p.strip()]
        if len(parts) >= 2:
            return (parts[0], parts[1])
        return (parts[0], "")
    if el["z"] in DEFAULT_HOOK.get(lang, {}):
        return DEFAULT_HOOK[lang][el["z"]]
    nm = ename(el, lang).upper()
    sub = f"ELEMENT {el['z']}" if lang == "en" else f"NGUYÊN TỐ {el['z']}"
    return (nm, sub)


def series_name(lang):
    s = CFG.get("series", "Hoá Học 30 Giây")
    if isinstance(s, dict):
        return s.get(lang, s.get("vi", "Hoá Học 30 Giây")).upper()
    return str(s).upper()


def paste_glow(canvas, cx, cy, color, r, a):
    sp = glow_sprite(tuple(color), r, a)
    canvas.alpha_composite(sp, (int(cx - sp.width / 2), int(cy - sp.height / 2)))


def tile_img(el, size):
    t = make_tile(el, 380)
    return t.resize((size, size), Image.Resampling.LANCZOS)


def landscape_bg(w=1280, h=720):
    yy = np.linspace(0, 1, h)[:, None]
    xx = np.linspace(-1, 1, w)[None, :]
    top, bot = np.array([46, 18, 96], float), np.array([8, 9, 32], float)
    base = np.broadcast_to(top * (1 - yy[..., None]) + bot * yy[..., None], (h, w, 3)).copy()
    d = np.sqrt(((xx + 0.45) * 0.9) ** 2 + ((yy - 0.5) * 1.6) ** 2)
    base += np.exp(-d ** 2 * 2.6)[..., None] * np.array([88, 40, 170], float) * 0.6
    return Image.fromarray(np.clip(base, 0, 255).astype(np.uint8), "RGB").convert("RGBA")


def rings(canvas, cx, cy, rad, acc):
    d = ImageDraw.Draw(canvas)
    for i, r in enumerate((rad, rad * 1.2, rad * 1.4)):
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=tuple(acc) + (70 - i * 18,), width=3)


def bars(canvas, x, y, scale=1.0):
    d = ImageDraw.Draw(canvas)
    for wdt, col in ((120, PINK), (210, PURPLE), (150, BLUE)):
        w = int(wdt * scale)
        d.rounded_rectangle([x, y, x + w, y + int(10 * scale)], radius=5, fill=tuple(col) + (255,))
        x += w + int(18 * scale)


def portrait(el, lang):
    R.set_lang(lang)
    W, H = 1080, 1920
    c = R.make_bg().convert("RGBA")
    acc = accent(el)
    cx, cy = W // 2, 700
    paste_glow(c, cx, cy, acc, 600, 0.55)
    rings(c, cx, cy, 300, acc)
    c.alpha_composite(tile_img(el, 560), (cx - 280, cy - 280))
    draw_text(c, 70, 120, watermark(), INTER_BOLD, 40, (255, 255, 255, 110), "lm")
    header = f"ELEMENT {el['z']}" if lang == "en" else f"NGUYÊN TỐ SỐ {el['z']}"
    spaced(c, W // 2, 230, header, INTER_BOLD, 52, (214, 210, 244, 255), 12, "mm")
    bars(c, W // 2 - 258, 290)
    for i, line in enumerate(hook_for(el, lang)):
        if not line:
            continue
        sz = fit_size(INTER_BLACK, line, 150, 940, 60)
        draw_text(c, W // 2, 1290 + i * 170, line, INTER_BLACK, sz, (WHITE if i == 0 else tuple(acc)) + (255,), "mm")
    spaced(c, W // 2, 1620, series_name(lang), INTER_BOLD, 46, (214, 210, 244, 255), 10, "mm")
    return c.convert("RGB")


def landscape(el, lang):
    R.set_lang(lang)
    c = landscape_bg()
    acc = accent(el)
    cx, cy = 340, 360
    paste_glow(c, cx, cy, acc, 380, 0.55)
    rings(c, cx, cy, 190, acc)
    c.alpha_composite(tile_img(el, 380), (cx - 190, cy - 190))
    x0 = 640
    header = f"ELEMENT {el['z']}" if lang == "en" else f"NGUYÊN TỐ SỐ {el['z']}"
    spaced(c, x0 + 270, 120, header, INTER_BOLD, 38, (214, 210, 244, 255), 8, "mm")
    bars(c, x0, 170, 0.9)
    for i, line in enumerate(hook_for(el, lang)):
        if not line:
            continue
        sz = fit_size(INTER_BLACK, line, 112, 590, 48)
        draw_text(c, x0, 300 + i * 130, line, INTER_BLACK, sz, (WHITE if i == 0 else tuple(acc)) + (255,), "lm")
    draw_text(c, x0, 620, series_name(lang), INTER_BOLD, 38, (214, 210, 244, 255), "lm")
    return c.convert("RGB")


def post_md(el, lang):
    R.set_lang(lang)
    title, desc = video_meta(el, lang)
    hook = " ".join(p for p in hook_for(el, lang) if p)
    base = f"{el['z']:02d}_{el['name_en'].lower()}"
    pub = el.get("publish") or {}
    nm = ename(el, lang)
    nxt = el.get("next")
    wm = watermark()

    if lang == "en":
        alt_titles = pub.get("alt_titles") or [
            f"{hook.title()} | {nm} ({el['symbol']}) Explained",
            f"Element {el['z']}: {nm} in 30 Seconds #science",
        ]
        tags = [
            "chemistry", f"element {el['z']}", nm.lower(), f"{nm.lower()} explained",
            "periodic table", "science shorts", "chemistry in 30 seconds", "shorts",
        ] + list(pub.get("tags") or [])
        pinned = pub.get("pinned") or (
            f"{el['reaction']['seo']} "
            + (f"Next up: {nxt['name_en']} (Element {el['z'] + 1}) — which element do you want next?" if nxt else "Which element should we cover next?")
        )
        fc = list(pub.get("factcheck") or [
            f"Atomic number Z = {el['z']}, mass {el['mass']} u, shells {' + '.join(map(str, el['shells']))}",
            f"Group {el['group']}, period {el['period']}, type: {el.get('type_en', el['type_vi'])}",
            f"Reaction / chemical note: {el['reaction']['seo']}",
            f"Watermark in video/thumbnail: {wm}",
        ])
        lines = [
            f"# Publishing Pack: {nm} ({el['symbol']}), Element {el['z']}", "",
            "## 1. Title (≤ 100 chars)", "", "```text", title, "```", f"({len(title)} chars)", "",
            "**Alternatives (A/B test):**", "",
        ]
        for a in alt_titles:
            lines += ["```text", a, "```", ""]
        lines += [
            "## 2. Description", "", "```text", desc, "```", "",
            "## 3. Tags", "", "```text", ", ".join(dict.fromkeys(tags)), "```", "",
            "## 4. Pinned Comment", "", "```text", pinned, "```", "",
            "## 5. Thumbnails & Files", "",
            f"- Vertical 9:16: `out/{base}/en/thumb_doc.png` (Shorts/Reels/TikTok)",
            f"- Landscape 16:9: `out/{base}/en/thumb_ngang.png` (Regular video / compilation)",
            f"- Thumbnail hook: {hook}",
            f"- Video: `out/{base}/en/{base}.mp4` · Subtitles: `out/{base}/en/{base}.srt`", "",
            "## 6. Fact-check before publishing", "",
        ] + [f"- [ ] {x}" for x in fc] + [""]
        return "\n".join(lines)

    # Tiếng Việt
    alt_titles = pub.get("alt_titles") or [
        f"{hook.capitalize()} | {nm} ({el['symbol']}) trong 30 giây",
        f"Nguyên tố số {el['z']}: {nm} là gì? #hoahoc",
    ]
    tags = [
        "hoá học", f"nguyên tố {nm.lower()}", el["name_en"].lower(),
        f"{nm.lower()} là gì", "bảng tuần hoàn", "học hoá", "hoá học 30 giây", "shorts",
    ] + list(pub.get("tags") or [])
    pinned = pub.get("pinned") or (
        f"{el['reaction']['seo']} "
        + (f"Tập tiếp theo: {nxt['name_vi']} (số {el['z'] + 1}) — bạn muốn xem thêm nguyên tố nào?" if nxt else "Bạn muốn mình làm nguyên tố nào tiếp theo?")
    )
    fc = list(pub.get("factcheck") or [
        f"Số hiệu Z = {el['z']}, khối lượng {el['mass']} u, lớp vỏ {' + '.join(map(str, el['shells']))}",
        f"Nhóm {el['group']}, chu kỳ {el['period']}, loại: {el['type_vi']}",
        f"Phản ứng / ghi chú: {el['reaction']['seo']}",
        f"Watermark trên video/thumbnail: {wm}",
    ])
    lines = [
        f"# Thông tin đăng: {nm} ({el['symbol']}), nguyên tố số {el['z']}", "",
        "## 1. Tiêu đề (≤ 100 ký tự)", "", "```text", title, "```", f"({len(title)} ký tự)", "",
        "**Tiêu đề thay thế (A/B test):**", "",
    ]
    for a in alt_titles:
        lines += ["```text", a, "```", ""]
    lines += [
        "## 2. Mô tả", "", "```text", desc, "```", "",
        "## 3. Thẻ (tags) gợi ý", "", "```text", ", ".join(dict.fromkeys(tags)), "```", "",
        "## 4. Bình luận ghim (Pinned comment)", "", "```text", pinned, "```", "",
        "## 5. Thumbnail & File đầu ra", "",
        f"- File dọc 9:16: `out/{base}/vi/thumb_doc.png` (ảnh bìa Shorts/Reels/TikTok)",
        f"- File ngang 16:9: `out/{base}/vi/thumb_ngang.png` (video thường / video gộp)",
        f"- Chữ trên thumbnail: {hook}",
        f"- Video: `out/{base}/vi/{base}.mp4` · Phụ đề: `out/{base}/vi/{base}.srt`", "",
        "## 6. Kiểm tra nhanh trước khi đăng", "",
    ] + [f"- [ ] {x}" for x in fc] + [""]
    return "\n".join(lines)


def generate(target="all", langs=None):
    langs = list(LANGS) if not langs or langs == "all" else ([langs] if isinstance(langs, str) else list(langs))
    os.makedirs(OUT_DIR, exist_ok=True)
    for lang in langs:
        els = load_all(lang)
        zs = sorted(els) if target == "all" else [int(target)]
        for z in zs:
            el = els[z]
            base = f"{el['z']:02d}_{el['name_en'].lower()}"
            ldir = os.path.join(R.elem_out_dir(el), lang)
            os.makedirs(ldir, exist_ok=True)
            portrait(el, lang).save(os.path.join(ldir, "thumb_doc.png"))
            landscape(el, lang).save(os.path.join(ldir, "thumb_ngang.png"))
            md = post_md(el, lang)
            with open(os.path.join(ldir, "dang_video.md"), "w", encoding="utf-8") as f:
                f.write(md)
            print(f"ok [{lang}] {base} -> out/{base}/{lang}/", flush=True)
        # Cập nhật file tổng hợp ở out/TONG_HOP_<lang>.md
        header = f"# Publishing Pack Summary ({len(els)} elements)" if lang == "en" else f"# Tổng hợp thông tin đăng {len(els)} video"
        summary = [header, ""]
        for z in sorted(els):
            el = els[z]
            p = os.path.join(R.elem_out_dir(el), lang, "dang_video.md")
            md = open(p, encoding="utf-8").read() if os.path.exists(p) else post_md(el, lang)
            summary.append(md.replace("# ", "## ", 1).replace("\n## ", "\n### "))
        with open(os.path.join(OUT_DIR, f"TONG_HOP_{lang}.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(summary))


def main():
    ap = argparse.ArgumentParser(description="Sinh thumbnail song ngữ VI/EN và gói thông tin đăng bài")
    ap.add_argument("target", nargs="?", default="all", help="số nguyên tố (vd 3) hoặc all")
    ap.add_argument("--lang", default="all", choices=["vi", "en", "all"], help="ngôn ngữ (mặc định: cả hai)")
    a = ap.parse_args()
    generate(a.target, a.lang)


if __name__ == "__main__":
    main()
