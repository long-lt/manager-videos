from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm"}
VIDEO_EXT_PRIORITY = {".mp4": 0, ".m4v": 1, ".webm": 2, ".mov": 3}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
THUMBNAIL_PRIORITY_WORDS = ("thumbnail", "thumb", "cover", "poster")

_FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|\Z)", re.DOTALL)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_KEY_VALUE_RE = re.compile(
    r"^(?:\*\*|__)?\s*([A-Za-zÀ-ỹ\s_-]+?)\s*(?::\s*(?:\*\*|__)|(?:\*\*|__)?\s*:)\s*(.*)$"
)
_HASHTAG_RE = re.compile(r"(?<!\w)#([0-9A-Za-zÀ-ỹ_]+)")
_VIDEO_REF_RE = re.compile(r"`([^`\n]+\.(?:mp4|mov|m4v|webm))`", re.IGNORECASE)
_NATURAL_SPLIT_RE = re.compile(r"(\d+)")


def natural_sort_key(text: str) -> tuple[tuple[int, int | str], ...]:
    """Sort strings naturally so '2.Helium' comes before '10.Neon'."""
    parts = _NATURAL_SPLIT_RE.split(text or "")
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in parts
        if part
    )

_TITLE_KEYS = {"title", "tiêu đề", "tieu de", "name", "tên", "ten"}
_DESC_KEYS = {"description", "desc", "mô tả", "mo ta", "caption", "nội dung", "noi dung", "content"}
_TAG_KEYS = {"tags", "tag", "hashtags", "hashtag", "keywords", "từ khóa", "tu khoa", "thẻ", "the", "thẻ gợi ý", "the goi y", "thẻ tags"}
METADATA_FILENAMES = ("dang_video.md", "publish.md")
LANG_FOLDER_NAMES = {"en": "en", "vi": "vi", "vn": "vi"}


@dataclass(frozen=True)
class ScannedVideo:
    video_path: Path
    folder_path: Path
    thumbnail_path: Path | None
    publish_md_path: Path | None
    title: str
    description: str
    tags: str
    video_files: tuple[Path, ...] = ()
    title_options: tuple[str, ...] = ()
    thumbnail_files: tuple[Path, ...] = ()
    language: str = ""


def _normalize_key(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip().lower())


def _normalize_heading_key(raw: str) -> str:
    text = raw.strip()
    text = re.sub(r"^\d+[\.\)\-:\s]+", "", text)
    text = re.sub(r"\([^)]*\)", "", text)
    return _normalize_key(text)


def _extract_code_blocks(lines: list[str]) -> list[str]:
    blocks: list[str] = []
    in_fence = False
    buf: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            if in_fence:
                content = "\n".join(buf).strip()
                if content:
                    blocks.append(content)
                in_fence = False
                buf = []
            else:
                in_fence = True
                buf = []
            continue
        if in_fence:
            buf.append(line)
    return blocks


def _extract_first_code_block(lines: list[str]) -> str | None:
    blocks = _extract_code_blocks(lines)
    return blocks[0] if blocks else None


def _normalize_tags(raw_tags: list[str] | str) -> str:
    if isinstance(raw_tags, list):
        items = raw_tags
    else:
        text = raw_tags.strip()
        if text.startswith("[") and text.endswith("]"):
            text = text[1:-1]
        if "," in text:
            items = text.split(",")
        elif "#" in text:
            items = _HASHTAG_RE.findall(text)
        else:
            items = re.split(r"[\n,;]+", text)

    cleaned: list[str] = []
    seen: set[str] = set()
    for item in items:
        token = str(item).strip().strip("\"'`").lstrip("#").strip()
        if not token:
            continue
        low = token.lower()
        if low not in seen:
            seen.add(low)
            cleaned.append(token)
    return ", ".join(cleaned)


def _parse_frontmatter(block: str) -> dict[str, str]:
    result: dict[str, str] = {}
    lines = block.splitlines()
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        match = re.match(r"^([A-Za-zÀ-ỹ0-9_\-\s]+?)\s*:\s*(.*)$", line)
        if not match:
            idx += 1
            continue
        key = _normalize_key(match.group(1))
        val = match.group(2).strip()
        if val in ("|", ">", "|-", ">-"):
            buf: list[str] = []
            idx += 1
            while idx < len(lines) and (lines[idx].startswith(" ") or lines[idx].startswith("\t") or not lines[idx].strip()):
                buf.append(lines[idx].strip())
                idx += 1
            val = "\n".join(buf).strip()
        elif not val:
            items: list[str] = []
            next_idx = idx + 1
            while next_idx < len(lines):
                sub = lines[next_idx].strip()
                if sub.startswith("- "):
                    items.append(sub[2:].strip().strip("\"'"))
                    next_idx += 1
                elif not sub:
                    next_idx += 1
                else:
                    break
            if items:
                val = ", ".join(items)
                idx = next_idx
            else:
                idx += 1
        else:
            val = val.strip("\"'")
            idx += 1

        if key in _TITLE_KEYS and val:
            result["title"] = val
        elif key in _DESC_KEYS and val:
            result["description"] = val
        elif key in _TAG_KEYS and val:
            result["tags"] = _normalize_tags(val)
    return result


def parse_publish_md(path: Path) -> dict[str, str]:
    """Parse title, description, tags and preferred video filename from a publish.md file.

    Supports YAML frontmatter, numbered/plain Markdown headings with optional fenced code blocks
    (e.g. `## 1. Tiêu đề`, `## 2. Mô tả (sao chép dán)`, `## 3. Tags (12)`),
    key: value metadata lines, and hashtag extraction fallback.
    """
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError:
        return {"title": "", "description": "", "tags": "", "preferred_video": ""}

    title = ""
    description = ""
    tags = ""
    body = raw.strip()

    video_ref_match = _VIDEO_REF_RE.search(raw)
    preferred_video = Path(video_ref_match.group(1)).name if video_ref_match else ""

    fm_match = _FRONTMATTER_RE.match(raw)
    if fm_match:
        fm = _parse_frontmatter(fm_match.group(1))
        title = fm.get("title", "")
        description = fm.get("description", "")
        tags = fm.get("tags", "")
        body = raw[fm_match.end():].strip()

    h1_title = ""
    section_title_lines: list[str] = []
    section_desc_lines: list[str] = []
    section_tag_lines: list[str] = []
    loose_lines: list[str] = []

    current_section: str | None = None
    in_fence = False
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            if current_section == "title":
                section_title_lines.append(line)
            elif current_section == "description":
                section_desc_lines.append(line)
            elif current_section == "tags":
                section_tag_lines.append(line)
            elif current_section is None:
                loose_lines.append(line)
            continue

        if not in_fence:
            heading = _HEADING_RE.match(stripped)
            if heading:
                level = len(heading.group(1))
                text = heading.group(2).strip()
                norm = _normalize_heading_key(text)
                if norm in _TITLE_KEYS:
                    current_section = "title"
                    continue
                if norm in _DESC_KEYS:
                    current_section = "description"
                    continue
                if norm in _TAG_KEYS:
                    current_section = "tags"
                    continue
                if level == 1 and not h1_title:
                    h1_title = text
                    current_section = None
                    continue
                # Any other section heading (e.g. Thumbnail, Pinned comment, Fact-check)
                current_section = "other"
                continue

            if current_section is None:
                kv = _KEY_VALUE_RE.match(stripped)
                if kv:
                    k = _normalize_key(kv.group(1))
                    v = kv.group(2).strip()
                    if k in _TITLE_KEYS and v and not title:
                        title = v
                        continue
                    if k in _DESC_KEYS and v and not description:
                        description = v
                        continue
                    if k in _TAG_KEYS and v and not tags:
                        tags = _normalize_tags(v)
                        continue

        if current_section == "title":
            section_title_lines.append(line)
        elif current_section == "description":
            section_desc_lines.append(line)
        elif current_section == "tags":
            section_tag_lines.append(line)
        elif current_section is None:
            loose_lines.append(line)

    title_options: list[str] = []
    if section_title_lines:
        blocks = _extract_code_blocks(section_title_lines)
        for blk in blocks:
            first_line = next((ln.strip() for ln in blk.splitlines() if ln.strip()), "")
            if first_line and first_line not in title_options:
                title_options.append(first_line)

    if not title:
        if len(title_options) >= 2:
            # Prefer the first Alternative title as default when available
            title = title_options[1]
        elif title_options:
            title = title_options[0]
        elif section_title_lines:
            title = next(
                (
                    ln.strip()
                    for ln in section_title_lines
                    if ln.strip() and not ln.strip().startswith("---")
                ),
                "",
            )
        if not title and h1_title:
            title = h1_title
    if title and title not in title_options:
        title_options.insert(0, title)

    if not description:
        if section_desc_lines:
            code_val = _extract_first_code_block(section_desc_lines)
            if code_val is not None:
                description = code_val
            else:
                cleaned = [ln for ln in section_desc_lines if ln.strip() != "---"]
                description = "\n".join(cleaned).strip()
        else:
            desc_lines = [ln for ln in loose_lines if ln.strip() != "---"]
            while desc_lines and not desc_lines[-1].strip():
                desc_lines.pop()
            if desc_lines:
                last_line = desc_lines[-1].strip()
                tokens = last_line.split()
                if tokens and all(tok.startswith("#") and len(tok) > 1 for tok in tokens):
                    if not tags:
                        tags = _normalize_tags(last_line)
                    desc_lines.pop()
            description = "\n".join(desc_lines).strip()

    if not tags and section_tag_lines:
        code_val = _extract_first_code_block(section_tag_lines)
        if code_val is not None:
            tags = _normalize_tags(code_val)
        else:
            cleaned = [ln.strip() for ln in section_tag_lines if ln.strip() and ln.strip() != "---"]
            tags = _normalize_tags(" ".join(cleaned))

    if not tags and description:
        found = _HASHTAG_RE.findall(description)
        if found:
            tags = _normalize_tags(found)

    return {
        "title": title.strip(),
        "title_options": [t.strip() for t in title_options if t.strip()],
        "description": description.strip(),
        "tags": tags.strip(),
        "preferred_video": preferred_video,
    }


def find_publish_md(folder: Path) -> Path | None:
    """Find dang_video.md or publish.md (case-insensitive) inside folder."""
    try:
        by_name = {
            entry.name.lower(): entry
            for entry in sorted(folder.iterdir(), key=lambda p: p.name.lower())
            if entry.is_file()
        }
    except OSError:
        return None
    for candidate in METADATA_FILENAMES:
        if candidate in by_name:
            return by_name[candidate]
    return None


def pick_primary_video(video_files: list[Path], preferred_name: str = "") -> Path:
    """Choose a single primary video file for a publish.md folder to avoid duplicate entries."""
    if len(video_files) == 1:
        return video_files[0]

    if preferred_name:
        pref_lower = preferred_name.lower()
        for path in video_files:
            if path.name.lower() == pref_lower:
                return path
        pref_stem = Path(preferred_name).stem.lower()
        for path in video_files:
            if path.stem.lower() == pref_stem:
                return path

    return min(
        video_files,
        key=lambda p: (
            VIDEO_EXT_PRIORITY.get(p.suffix.lower(), 99),
            len(p.stem),
            p.name.lower(),
        ),
    )


def _thumbnail_rank(img: Path, video_stem: str) -> tuple[int, int, str]:
    stem = img.stem.lower()
    # 0 = vertical thumbnail (thumb_v, thumb_doc, vertical, portrait) -> preferred default for Shorts
    # 1 = exact video stem match
    # 2 = generic thumbnail keyword (thumbnail, thumb, cover, poster) excluding explicit horizontal
    # 3 = horizontal thumbnail (thumb_h, thumb_ngang, horizontal, landscape)
    # 4+ = other images
    is_h = bool(
        re.search(r"(?:^|[_\-\s])(?:h|ngang)$", stem)
        or "horizontal" in stem
        or "landscape" in stem
    )
    is_v = bool(
        re.search(r"(?:^|[_\-\s])(?:v|doc)$", stem)
        or "vertical" in stem
        or "portrait" in stem
    )
    has_kw = any(kw in stem for kw in THUMBNAIL_PRIORITY_WORDS)

    if has_kw and is_v:
        group = 0
    elif stem == video_stem:
        group = 1
    elif has_kw and not is_h:
        group = 2
    elif has_kw and is_h:
        group = 3
    elif is_v:
        group = 4
    elif is_h:
        group = 5
    else:
        group = 6

    kw_idx = next((i for i, kw in enumerate(THUMBNAIL_PRIORITY_WORDS) if kw in stem), 99)
    return (group, kw_idx, img.name.lower())


def find_thumbnails(folder: Path, video_path: Path, video_count: int) -> list[Path]:
    """Find all candidate thumbnail images in folder, ordered with horizontal (h) first."""
    try:
        images = [
            entry
            for entry in sorted(folder.iterdir(), key=lambda p: p.name.lower())
            if entry.is_file()
            and not entry.name.startswith(".")
            and entry.suffix.lower() in IMAGE_EXTENSIONS
        ]
    except OSError:
        return []

    if not images:
        return []

    video_stem = video_path.stem.lower()
    ranked = sorted(images, key=lambda img: _thumbnail_rank(img, video_stem))

    if video_count == 1:
        return ranked

    # For folders without publish.md that contain multiple unrelated videos,
    # only match thumbnails explicitly matching stem or thumbnail keywords.
    matched = [
        img for img in ranked
        if img.stem.lower() == video_stem or any(kw in img.stem.lower() for kw in THUMBNAIL_PRIORITY_WORDS)
    ]
    return matched


def find_thumbnail(folder: Path, video_path: Path, video_count: int) -> Path | None:
    """Find the best matching thumbnail image inside folder (prefers horizontal `h`)."""
    thumbs = find_thumbnails(folder, video_path, video_count)
    return thumbs[0] if thumbs else None


def scan_video_folder(root: Path) -> list[ScannedVideo]:
    """Recursively scan root for video files along with sibling thumbnail and publish.md.

    When a folder contains a `publish.md`, it is treated as a single video package:
    one primary video is picked (matching the filename in `publish.md` or preferring `.mp4`)
    and subdirectories inside that package are not scanned as separate videos.
    """
    resolved_root = root.expanduser().resolve()
    if not resolved_root.exists() or not resolved_root.is_dir():
        raise ValueError("Đường dẫn thư mục không tồn tại hoặc không phải là thư mục.")

    results: list[ScannedVideo] = []
    for dirpath, dirnames, filenames in os.walk(resolved_root):
        dirnames[:] = sorted(
            (d for d in dirnames if not d.startswith(".") and d != "__MACOSX"),
            key=natural_sort_key,
        )
        folder = Path(dirpath)
        video_files = [
            folder / name
            for name in sorted(filenames, key=natural_sort_key)
            if not name.startswith(".")
            and ".part." not in name.lower()
            and ".tmp." not in name.lower()
            and Path(name).suffix.lower() in VIDEO_EXTENSIONS
        ]
        if not video_files:
            continue

        publish_md = find_publish_md(folder)
        if publish_md:
            meta = parse_publish_md(publish_md)
            primary = pick_primary_video(video_files, meta.get("preferred_video", ""))
            ordered_files = tuple(
                [primary.resolve()] + [p.resolve() for p in video_files if p != primary]
            )
            selected_videos = [(primary, ordered_files)]
            # A folder with publish.md + video is a self-contained video package;
            # don't descend into helper subfolders (e.g. clips/, raw/, assets/).
            dirnames[:] = []
        else:
            meta = {"title": "", "description": "", "tags": ""}
            selected_videos = [(p, (p.resolve(),)) for p in video_files]

        lang = LANG_FOLDER_NAMES.get(folder.name.lower(), "")
        for video_path, group_files in selected_videos:
            thumbs = find_thumbnails(folder, video_path, len(selected_videos))
            thumb = thumbs[0] if thumbs else None
            default_title = meta["title"]
            if not default_title:
                if len(selected_videos) == 1 and folder != resolved_root:
                    default_title = folder.parent.name if lang and folder.parent != resolved_root else folder.name
                else:
                    default_title = video_path.stem
            raw_title_options = meta.get("title_options") or ([default_title] if default_title else [])
            results.append(
                ScannedVideo(
                    video_path=video_path.resolve(),
                    folder_path=folder.resolve(),
                    thumbnail_path=thumb.resolve() if thumb else None,
                    publish_md_path=publish_md.resolve() if publish_md else None,
                    title=default_title,
                    description=meta["description"],
                    tags=meta["tags"],
                    video_files=group_files,
                    title_options=tuple(raw_title_options),
                    thumbnail_files=tuple(t.resolve() for t in thumbs),
                    language=lang,
                )
            )
    return results
