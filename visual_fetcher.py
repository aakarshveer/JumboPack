"""
JumboPack - Visual Fetcher (Phase B+)
Fetches topic-matched visuals for each scene and assembles multi-cut segments.

Fallback chain per image beat:
  1. Pexels video (if API key)
  2. Pixabay video (if API key)
  3. Wikipedia image
  4. Picsum real photo
  5. Clean cinematic Pillow card (no raw keyword text)

Each section produces multiple rapid cuts (one per visual_query beat) with
varied Ken Burns directions for dynamic editing feel.
"""

import json
import math
import os
import shutil
import subprocess
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

PEXELS_API_KEY = os.getenv("PEXELS_API_KEY", "")
PIXABAY_API_KEY = os.getenv("PIXABAY_API_KEY", "")

try:
    import requests as _req
except ImportError:
    _req = None


# ── Cinematic card (clean, no raw keyword text) ───────────────────────────────

_ACCENTS = [
    (60, 100, 220), (200, 60, 60), (40, 160, 100),
    (160, 80, 200), (200, 130, 30), (30, 150, 180),
]


def _pillow_scene_card(label: str, out_png: Path, width: int, height: int,
                       seg_idx: int = 0, bg=(10, 12, 22)):
    """
    Render a clean dark cinematic backdrop.
    `label` is the section name (HOOK, INTRO etc.) shown minimally.
    Raw search queries are NEVER shown.
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        raise RuntimeError("Pillow not installed. Run: pip install Pillow")

    accent = _ACCENTS[seg_idx % len(_ACCENTS)]
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)

    for y in range(height):
        v = int(12 * math.sin(math.pi * y / height))
        c = (bg[0] + v, bg[1] + v, bg[2] + v + 4)
        draw.line([(0, y), (width, y)], fill=c)

    for i in range(0, width + height, 120):
        x0 = i - height
        draw.line([(x0, 0), (x0 + height, height)],
                  fill=(accent[0]//6, accent[1]//6, accent[2]//6), width=1)

    draw.rectangle([(0, height - 5), (width, height)], fill=accent)

    clean_label = label.upper().replace("_", " ")[:20]
    fs = max(18, width // 50)
    font = None
    try:
        from PIL import ImageFont
        for candidate in ["C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/calibrib.ttf"]:
            if Path(candidate).exists():
                font = ImageFont.truetype(candidate, fs)
                break
    except Exception:
        pass
    if font is None:
        from PIL import ImageFont
        font = ImageFont.load_default()

    draw.text((20, height - fs - 16), clean_label, font=font,
              fill=(accent[0], accent[1], accent[2]))

    img.save(out_png)


# ── Dynamic Ken Burns zoom styles ─────────────────────────────────────────────

# 6 varied zoom/pan styles — cycled per cut to avoid repetition
_ZOOM_STYLES = [
    # zoom in from center
    "z='min(zoom+0.0004,1.08)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'",
    # zoom in from top-left
    "z='min(zoom+0.0004,1.08)':x='0':y='0'",
    # zoom in from top-right
    "z='min(zoom+0.0004,1.08)':x='iw*(1-1/zoom)':y='0'",
    # zoom in from bottom-left
    "z='min(zoom+0.0004,1.08)':x='0':y='ih*(1-1/zoom)'",
    # zoom in from bottom-right
    "z='min(zoom+0.0004,1.08)':x='iw*(1-1/zoom)':y='ih*(1-1/zoom)'",
    # zoom out from center
    "z='if(eq(on,1),1.08,max(1.001,zoom-0.0004))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'",
]


def _image_to_video_dynamic(img_path: Path, out_mp4: Path, duration: float,
                              width: int, height: int, style_idx: int = 0):
    """PNG/JPEG -> video with style-varied Ken Burns."""
    style = _ZOOM_STYLES[style_idx % len(_ZOOM_STYLES)]
    zoompan = (
        f"zoompan={style}"
        f":d={max(25, int(duration * 25))}:s={width}x{height}:fps=25"
    )
    cmd = [
        "ffmpeg", "-y", "-loop", "1", "-i", str(img_path),
        "-vf", zoompan,
        "-t", str(duration),
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-threads", "4",
        str(out_mp4)
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        # Fallback: static scale without zoompan
        cmd2 = [
            "ffmpeg", "-y", "-loop", "1", "-i", str(img_path),
            "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}",
            "-t", str(duration),
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(out_mp4)
        ]
        subprocess.run(cmd2, capture_output=True, check=True)


# ── Web fetchers ───────────────────────────────────────────────────────────────

def _download(url: str, out_path: Path, timeout: int = 20) -> bool:
    if _req is None:
        return False
    try:
        r = _req.get(url, timeout=timeout, stream=True,
                     headers={"User-Agent": "JumboPack/2.0"})
        r.raise_for_status()
        with open(out_path, "wb") as f:
            for chunk in r.iter_content(65536):
                f.write(chunk)
        return out_path.stat().st_size > 5000
    except Exception:
        return False


def _pexels_video(query: str, out_mp4: Path, width: int) -> bool:
    if not PEXELS_API_KEY or _req is None:
        return False
    try:
        r = _req.get(
            "https://api.pexels.com/videos/search",
            headers={"Authorization": PEXELS_API_KEY},
            params={"query": query[:60], "per_page": 3, "orientation": "landscape"},
            timeout=10
        )
        r.raise_for_status()
        videos = r.json().get("videos", [])
        if not videos:
            return False
        files = videos[0].get("video_files", [])
        files.sort(key=lambda f: abs(f.get("width", 0) - width))
        return _download(files[0]["link"], out_mp4, timeout=30)
    except Exception:
        return False


def _pixabay_video(query: str, out_mp4: Path) -> bool:
    if not PIXABAY_API_KEY or _req is None:
        return False
    try:
        r = _req.get(
            "https://pixabay.com/api/videos/",
            params={"key": PIXABAY_API_KEY, "q": query[:60], "per_page": 3},
            timeout=10
        )
        r.raise_for_status()
        hits = r.json().get("hits", [])
        if not hits:
            return False
        url = hits[0]["videos"]["medium"]["url"]
        return _download(url, out_mp4, timeout=30)
    except Exception:
        return False


def _wikipedia_image(query: str, out_img: Path) -> bool:
    """Fetch the main image from a Wikipedia article, with progressive query shortening."""
    if _req is None:
        return False
    try:
        words = query.split()
        candidates = [query]
        if len(words) > 2:
            candidates.append(" ".join(words[:2]))
        if len(words) > 1:
            candidates.append(words[0])

        title = None
        for q in candidates:
            search_r = _req.get(
                "https://en.wikipedia.org/w/api.php",
                params={"action": "opensearch", "search": q, "limit": "1", "format": "json"},
                timeout=8,
                headers={"User-Agent": "JumboPack/2.0"}
            )
            search_r.raise_for_status()
            results = search_r.json()
            if results and results[1]:
                title = results[1][0]
                break
        if not title:
            return False

        img_r = _req.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query", "titles": title,
                "prop": "pageimages", "pithumbsize": "1280",
                "pilimit": "1", "format": "json", "redirects": "1"
            },
            timeout=8,
            headers={"User-Agent": "JumboPack/2.0"}
        )
        img_r.raise_for_status()
        pages = img_r.json().get("query", {}).get("pages", {})
        for page in pages.values():
            thumb = page.get("thumbnail", {})
            if thumb.get("source"):
                return _download(thumb["source"], out_img, timeout=15)
        return False
    except Exception:
        return False


def _picsum_image(query: str, out_img: Path, width: int, height: int) -> bool:
    """Real landscape photo from picsum.photos — deterministic seed per query."""
    if _req is None:
        return False
    try:
        seed = abs(hash(query)) % 1000
        url = f"https://picsum.photos/seed/{seed}/{width}/{height}"
        return _download(url, out_img, timeout=15)
    except Exception:
        return False


def _trim_stock_video(src: Path, out: Path, duration: float, width: int, height: int) -> bool:
    cmd = [
        "ffmpeg", "-y", "-i", str(src),
        "-t", str(duration),
        "-vf", (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height}"
        ),
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-an",
        str(out)
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    return r.returncode == 0 and out.exists() and out.stat().st_size > 1000


# ── Single-beat image fetcher ──────────────────────────────────────────────────

def _fetch_image_for_beat(query: str, out_img: Path, width: int, height: int) -> bool:
    """Try Wikipedia then Picsum to get a topic-relevant image."""
    # Try progressive query shortening on Wikipedia
    for q in _shorten_queries(query):
        if _wikipedia_image(q, out_img):
            return True
    # Picsum as final fallback (real photo, any subject)
    return _picsum_image(query, out_img, width, height)


def _shorten_queries(query: str) -> list:
    """Return list of queries from full to 1 word."""
    words = query.split()
    seen, out = set(), []
    for n in [len(words), 3, 2, 1]:
        if n <= len(words):
            q = " ".join(words[:n])
            if q not in seen:
                seen.add(q)
                out.append(q)
    return out


# ── Multi-cut assembler ────────────────────────────────────────────────────────

def _assemble_cuts(cut_paths: list, out_mp4: Path) -> bool:
    """Hard-cut assemble multiple clips — fast, modern editing feel."""
    if not cut_paths:
        return False
    if len(cut_paths) == 1:
        shutil.copy(str(cut_paths[0]), str(out_mp4))
        return True

    concat_txt = out_mp4.parent / f"{out_mp4.stem}_concat.txt"
    concat_txt.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in cut_paths),
        encoding="utf-8"
    )
    r = subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", str(concat_txt),
        "-c", "copy", str(out_mp4)
    ], capture_output=True)
    concat_txt.unlink(missing_ok=True)
    return r.returncode == 0 and out_mp4.exists()


# ── Main public functions ──────────────────────────────────────────────────────

def fetch_scene_visual_cuts(queries: list, out_dir: Path, idx: int,
                             total_duration: float, width: int, height: int,
                             section_label: str = "") -> Path:
    """
    Return one mp4 assembled from multiple rapid cuts — one per query.
    Each cut uses a different Ken Burns direction for visual dynamism.
    Falls back to single clean card if all fetches fail.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    final_mp4 = out_dir / f"seg_{idx:02d}.mp4"

    if not queries:
        queries = [section_label or f"scene {idx}"]

    # Clamp cut duration: 3-8s per beat
    n = max(1, len(queries))
    cut_dur = max(3.0, min(8.0, total_duration / n))

    cut_paths = []
    global_cut_idx = 0  # for zoom style cycling across the whole video

    for ci, query in enumerate(queries):
        raw_vid = out_dir / f"raw_{idx:02d}_{ci}.mp4"
        raw_img = out_dir / f"raw_{idx:02d}_{ci}.jpg"
        cut_mp4 = out_dir / f"cut_{idx:02d}_{ci}.mp4"

        # Style varies per cut so adjacent cuts look different
        style_idx = (idx * 4 + ci) % len(_ZOOM_STYLES)
        got = False

        # Try stock video first (Pexels/Pixabay) for first beat of section
        if ci == 0:
            for q in _shorten_queries(query):
                if _pexels_video(q, raw_vid, width):
                    if _trim_stock_video(raw_vid, cut_mp4, cut_dur, width, height):
                        got = True
                        break
                if _pixabay_video(q, raw_vid):
                    if _trim_stock_video(raw_vid, cut_mp4, cut_dur, width, height):
                        got = True
                        break

        # Image-based path (Wikipedia -> Picsum -> Pillow card)
        if not got:
            if _fetch_image_for_beat(query, raw_img, width, height):
                try:
                    _image_to_video_dynamic(raw_img, cut_mp4, cut_dur, width, height, style_idx)
                    got = cut_mp4.exists() and cut_mp4.stat().st_size > 1000
                except Exception:
                    got = False

        # Last resort: clean cinematic card
        if not got:
            label = section_label or query.split()[0] if query.split() else f"seg{idx}"
            card_png = out_dir / f"card_{idx:02d}_{ci}.png"
            _pillow_scene_card(label, card_png, width, height, seg_idx=idx + ci)
            _image_to_video_dynamic(card_png, cut_mp4, cut_dur, width, height, style_idx)

        if cut_mp4.exists():
            cut_paths.append(cut_mp4)

    if not cut_paths:
        # Nuclear fallback
        card_png = out_dir / f"card_{idx:02d}_fallback.png"
        _pillow_scene_card(section_label or f"seg{idx}", card_png, width, height, seg_idx=idx)
        _image_to_video_dynamic(card_png, final_mp4, total_duration, width, height, 0)
        return final_mp4

    _assemble_cuts(cut_paths, final_mp4)
    return final_mp4


def fetch_scene_visual(query: str, out_dir: Path, idx: int,
                       duration: float, width: int, height: int,
                       section_label: str = "") -> Path:
    """
    Backward-compatible single-query wrapper — calls fetch_scene_visual_cuts internally.
    """
    return fetch_scene_visual_cuts([query], out_dir, idx, duration, width, height, section_label)
