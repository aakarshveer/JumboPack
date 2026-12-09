"""
JumboPack - Visual Fetcher
Fetches real visuals for each scene.
Priority: Pexels video -> Pixabay video -> Wikipedia image -> Pillow stylized card
Never returns a plain black screen.
"""

import json
import math
import os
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


# ── Pillow clean cinematic card (no raw text) ─────────────────────────────────

# Accent palette — cycles through segments for visual variety
_ACCENTS = [
    (60, 100, 220), (200, 60, 60), (40, 160, 100),
    (160, 80, 200), (200, 130, 30), (30, 150, 180),
]


def _pillow_scene_card(label: str, out_png: Path, width: int, height: int,
                       seg_idx: int = 0, bg=(10, 12, 22)):
    """
    Render a clean dark cinematic backdrop.
    `label` is the section name (HOOK, CHAPTER_1 etc.) shown minimally.
    Raw search queries are NEVER shown — no keyword text on screen.
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        raise RuntimeError("Pillow not installed. Run: pip install Pillow")

    accent = _ACCENTS[seg_idx % len(_ACCENTS)]
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)

    # Vertical gradient
    for y in range(height):
        v = int(12 * math.sin(math.pi * y / height))
        c = (bg[0] + v, bg[1] + v, bg[2] + v + 4)
        draw.line([(0, y), (width, y)], fill=c)

    # Subtle diagonal accent lines for depth
    for i in range(0, width + height, 120):
        x0 = i - height
        draw.line([(x0, 0), (x0 + height, height)],
                  fill=(accent[0]//6, accent[1]//6, accent[2]//6), width=1)

    # Accent bar at bottom
    draw.rectangle([(0, height - 5), (width, height)], fill=accent)

    # Small section label — clean, minimal (not the raw search query)
    clean_label = label.upper().replace("_", " ")[:20]
    fs = max(18, width // 50)
    font = ImageFont.load_default()
    for candidate in ["C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/calibrib.ttf"]:
        if Path(candidate).exists():
            try:
                font = ImageFont.truetype(candidate, fs)
                break
            except Exception:
                pass
    # Bottom-left label, small and subtle
    draw.text((20, height - fs - 16), clean_label, font=font,
              fill=(accent[0], accent[1], accent[2]))

    img.save(out_png)


def _image_to_video(img_path: Path, out_mp4: Path, duration: float, width: int, height: int):
    """PNG/JPEG → video with subtle Ken Burns zoom."""
    zoompan = (
        f"zoompan=z='min(zoom+0.0003,1.06)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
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
    """Fetch the main image from a Wikipedia article."""
    if _req is None:
        return False
    try:
        # Try progressively shorter queries until we get a result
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

        # Step 2: get page image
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


# ── Lorem Picsum — real landscape photo, no API key ──────────────────────────

def _picsum_image(query: str, out_img: Path, width: int, height: int) -> bool:
    """
    Download a real landscape photo from picsum.photos.
    No API key needed; seed is derived from query so the same query
    always gets the same photo (deterministic, not random each run).
    """
    if _req is None:
        return False
    try:
        seed = abs(hash(query)) % 1000
        url = f"https://picsum.photos/seed/{seed}/{width}/{height}"
        return _download(url, out_img, timeout=15)
    except Exception:
        return False


# ── Clip a stock video to exact duration ──────────────────────────────────────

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


# ── Main public function ───────────────────────────────────────────────────────

def fetch_scene_visual(query: str, out_dir: Path, idx: int,
                       duration: float, width: int, height: int,
                       section_label: str = "") -> Path:
    """
    Return a silent .mp4 segment matching (width x height, duration seconds).
    Priority: Pexels video → Pixabay video → Wikipedia image → Picsum real photo → clean card.
    Retries with progressively shorter queries; never shows raw keyword text on screen.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    final_mp4 = out_dir / f"seg_{idx:02d}.mp4"
    raw_vid   = out_dir / f"raw_{idx:02d}.mp4"
    raw_img   = out_dir / f"raw_{idx:02d}.jpg"

    # Build progressive query list: full → 3 words → 2 words → 1 word
    words = query.split()
    queries = [query]
    if len(words) > 3:
        queries.append(" ".join(words[:3]))
    if len(words) > 2:
        queries.append(" ".join(words[:2]))
    if len(words) > 1:
        queries.append(words[0])

    # 1 & 2: Stock video (Pexels / Pixabay) — try each query variant
    for q in queries:
        if _pexels_video(q, raw_vid, width):
            if _trim_stock_video(raw_vid, final_mp4, duration, width, height):
                return final_mp4
        if _pixabay_video(q, raw_vid):
            if _trim_stock_video(raw_vid, final_mp4, duration, width, height):
                return final_mp4

    # 3: Wikipedia image → Ken Burns
    for q in queries:
        if _wikipedia_image(q, raw_img):
            try:
                _image_to_video(raw_img, final_mp4, duration, width, height)
                if final_mp4.exists() and final_mp4.stat().st_size > 1000:
                    return final_mp4
            except Exception:
                pass

    # 4: Picsum — real landscape photo, no API key, deterministic per query
    if _picsum_image(query, raw_img, width, height):
        try:
            _image_to_video(raw_img, final_mp4, duration, width, height)
            if final_mp4.exists() and final_mp4.stat().st_size > 1000:
                return final_mp4
        except Exception:
            pass

    # 5: Clean cinematic card — no raw keywords shown
    label = section_label or (words[0] if words else f"seg{idx}")
    card_png = out_dir / f"card_{idx:02d}.png"
    _pillow_scene_card(label, card_png, width, height, seg_idx=idx)
    _image_to_video(card_png, final_mp4, duration, width, height)
    return final_mp4
