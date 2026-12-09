"""
JumboPack - Auto Builder (Phase B)
Full faceless 10–16 min YouTube pipeline:
  1. edge-tts voiceover from tts_text (with pronunciation map)
  2. Real stock visuals per scene (Pexels/Pixabay/Wikipedia) + Pillow fallback
  3. .srt subtitles from display_text
  4. FFmpeg assembly -> 1280x720 or 1920x1080 MP4
  5. Gemini-powered viral clip extraction -> 9:16 Shorts/Reels
  6. Instagram ready_to_post/ bundle
"""

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

TTS_VOICE = os.getenv("TTS_VOICE", "en-IN-NeerjaNeural")
OUTPUT_RES = os.getenv("AUTO_VIDEO_RES", "1280x720")

QUEUE_DIR = Path("queue")
VIDEOS_DIR = Path("videos")
CLIPS_DIR = Path("clips")
ASSETS_DIR = Path("assets")
CONFIG_DIR = Path("config")

PRONUNCIATION_MAP_PATH = CONFIG_DIR / "pronunciation_map.json"


def _require_ffmpeg():
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        print("[FAIL] FFmpeg not found. Install: winget install --id Gyan.FFmpeg -e")
        sys.exit(1)


# ── Pronunciation map ─────────────────────────────────────────────────────────

def load_pronunciation_map() -> dict:
    if PRONUNCIATION_MAP_PATH.exists():
        try:
            data = json.loads(PRONUNCIATION_MAP_PATH.read_text(encoding="utf-8"))
            return {k: v for k, v in data.items() if not k.startswith("_")}
        except Exception:
            pass
    return {}


def apply_pronunciation_map(text: str, pmap: dict) -> str:
    for orig, replacement in sorted(pmap.items(), key=lambda x: -len(x[0])):
        text = re.sub(r'\b' + re.escape(orig) + r'\b', replacement, text, flags=re.IGNORECASE)
    return text


def _strip_stage_directions(text: str) -> str:
    """
    Remove script metadata and stage cues from TTS narration text.
    Strips: [SECTION] labels, (~30s) timestamps, B-ROLL:/VISUAL:/DISPLAY:/TTS: markers,
    END SCREEN: lines, === headers, --- separators.
    Only actual spoken narration passes through.
    """
    # [SECTION_NAME] (~30s) or [SECTION NAME]
    text = re.sub(r'\[[\w /~()\d:]+\]\s*\(~?\d+s?\)?', '', text)
    text = re.sub(r'\[[\w /~()\d:]+\]', '', text)
    # (~30s) standalone timestamps
    text = re.sub(r'\(~?\d+\s*s?\)', '', text, flags=re.IGNORECASE)
    # Whole-line markers (allow optional leading whitespace after bracket removal)
    text = re.sub(r'^\s*END\s+SCREEN:.*$', '', text, flags=re.MULTILINE | re.IGNORECASE)
    text = re.sub(r'^\s*(B-ROLL|VISUAL|DISPLAY|TTS|Tags|THUMBNAIL TEXT|Title|Generated|Est\. Duration)\s*:.*$',
                  '', text, flags=re.MULTILINE | re.IGNORECASE)
    # === headers and --- separators
    text = re.sub(r'^[=\-]{3,}.*$', '', text, flags=re.MULTILINE)
    # Collapse whitespace
    text = re.sub(r'\s+', ' ', text).strip()
    return text


# ── TTS Voiceover ─────────────────────────────────────────────────────────────

async def _tts_async(text: str, out_mp3: Path, voice: str):
    import edge_tts
    communicate = edge_tts.Communicate(text, voice)
    subs = edge_tts.SubMaker()
    with open(out_mp3, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] in ("WordBoundary", "SentenceBoundary"):
                subs.feed(chunk)
    return subs.get_srt()


def generate_voiceover(sections: list[dict], out_dir: Path, idea_id: str) -> tuple[Path, str]:
    """
    Concatenate tts_text from all sections, run edge-tts.
    Returns (mp3_path, srt_text).
    """
    try:
        import edge_tts  # noqa: F401
    except ImportError:
        print("[FAIL] edge-tts not installed. Run: pip install edge-tts")
        sys.exit(1)

    pmap = load_pronunciation_map()
    # Build narration from tts_text, fall back to display_text then text
    parts = []
    for sec in sections:
        raw = sec.get("tts_text") or sec.get("display_text") or sec.get("text", "")
        clean = _strip_stage_directions(raw)
        if clean:
            parts.append(apply_pronunciation_map(clean, pmap))
    full_text = " ".join(parts)

    out_dir.mkdir(parents=True, exist_ok=True)
    mp3_path = out_dir / f"{idea_id}_vo.mp3"

    print(f"  [TTS] Generating voiceover ({TTS_VOICE}, {len(full_text)} chars)...")
    srt_text = asyncio.run(_tts_async(full_text, mp3_path, TTS_VOICE))
    size_kb = mp3_path.stat().st_size // 1024
    print(f"  [OK] Voiceover: {mp3_path.name} ({size_kb} KB)")
    return mp3_path, srt_text


def get_audio_duration(mp3_path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(mp3_path)],
        capture_output=True, text=True
    )
    if result.returncode == 0:
        return float(json.loads(result.stdout)["format"].get("duration", 0))
    return 0.0


# ── SRT builder from display_text (fallback when edge-tts SRT is empty) ───────

def _srt_time(seconds: float) -> str:
    td = timedelta(seconds=seconds)
    total = int(td.total_seconds())
    ms = int((td.total_seconds() - total) * 1000)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt_from_sections(sections: list[dict], scaled_durs: list[float]) -> str:
    """Build .srt from display_text with section-proportional timestamps."""
    lines = []
    t = 0.0
    for i, (sec, dur) in enumerate(zip(sections, scaled_durs), 1):
        txt = (sec.get("display_text") or sec.get("text", ""))
        # Chunk into ~80-char subtitle lines
        words = txt.split()
        chunk, chunks = [], []
        for w in words:
            chunk.append(w)
            if len(" ".join(chunk)) > 70:
                chunks.append(" ".join(chunk))
                chunk = []
        if chunk:
            chunks.append(" ".join(chunk))

        sub_dur = dur / max(len(chunks), 1)
        for j, chunk_text in enumerate(chunks):
            start = t + j * sub_dur
            end = t + (j + 1) * sub_dur
            lines += [str(len(lines)//4 + 1), f"{_srt_time(start)} --> {_srt_time(end)}", chunk_text, ""]
        t += dur
    return "\n".join(lines)


# ── Video assembly ─────────────────────────────────────────────────────────────

def _safe_srt_path(srt_path: Path) -> str:
    """Copy SRT to work_dir root with simple name to avoid Windows path issues."""
    safe = srt_path.parent / "subs.srt"
    shutil.copy(str(srt_path), str(safe))
    # Use relative path — no drive letter colon problem
    return str(safe).replace("\\", "/").replace(":", "\\:")


def build_video(video_entry: dict, script_data: dict, preview: bool = False) -> str:
    """Full pipeline: script -> voiceover -> visuals -> assembled MP4."""
    _require_ffmpeg()

    from visual_fetcher import fetch_scene_visual_cuts

    idea_id = video_entry["id"]
    w_str, h_str = OUTPUT_RES.split("x")
    width, height = int(w_str), int(h_str)

    VIDEOS_DIR.mkdir(exist_ok=True)
    work_dir = ASSETS_DIR / idea_id
    work_dir.mkdir(parents=True, exist_ok=True)

    sections = script_data.get("script", [])
    if not sections:
        print("[FAIL] Script has no sections.")
        sys.exit(1)

    # Preview mode: render only first sections that add up to ~90s
    if preview:
        preview_secs, preview_sections = 0.0, []
        for sec in sections:
            preview_sections.append(sec)
            preview_secs += float(sec.get("duration_sec", 30))
            if preview_secs >= 90:
                break
        sections = preview_sections
        print(f"  [PREVIEW] Rendering {len(sections)} sections (~{preview_secs:.0f}s) — fast check only")

    total_script_dur = sum(float(s.get("duration_sec", 30)) for s in sections) or 600.0
    mode_tag = " [PREVIEW]" if preview else ""
    print(f"  Script: {len(sections)} sections, est. {total_script_dur/60:.1f} min{mode_tag}")

    # ── 1. Voiceover ──────────────────────────────────────────────────────────
    try:
        vo_mp3, srt_raw = generate_voiceover(sections, work_dir, idea_id)
        audio_dur = get_audio_duration(vo_mp3)
        print(f"  Audio duration: {audio_dur/60:.1f} min ({audio_dur:.0f}s)")
    except Exception as e:
        print(f"  [!] TTS failed ({e}). Silent video fallback.")
        vo_mp3 = None
        audio_dur = total_script_dur
        srt_raw = ""

    # Scale section durations to match actual audio
    scale = audio_dur / total_script_dur if audio_dur > 0 else 1.0
    scaled_durs = [max(2.0, float(s.get("duration_sec", 30)) * scale) for s in sections]

    # ── 2. Build SRT ─────────────────────────────────────────────────────────
    srt_text = srt_raw if srt_raw.strip() else build_srt_from_sections(sections, scaled_durs)
    srt_path = work_dir / "subs.srt"
    srt_path.write_text(srt_text, encoding="utf-8")

    # ── 3. Visual segments (multi-cut per section) ───────────────────────────
    print(f"  Building {len(sections)} visual segments (multi-cut)...")
    seg_paths = []
    for idx, (section, dur) in enumerate(zip(sections, scaled_durs)):
        # Use visual_queries list for multi-cut; fall back to single query
        queries_list = section.get("visual_queries")
        if not queries_list or not isinstance(queries_list, list):
            q = section.get("visual_query") or section.get("b_roll") or section.get("section", f"scene {idx}")
            queries_list = [q[:80]]
        queries_list = [q[:80] for q in queries_list if q][:4]  # max 4 cuts per section
        seg_path = fetch_scene_visual_cuts(queries_list, work_dir, idx, dur, width, height,
                                           section_label=section.get("section", ""))
        seg_paths.append(seg_path)
        label = queries_list[0][:40] if queries_list else section.get("section", "")
        print(f"  [OK] Segment {idx+1}/{len(sections)} ({dur:.0f}s) — {label}")

    # ── 4. Concatenate segments ───────────────────────────────────────────────
    concat_list = work_dir / "concat.txt"
    concat_list.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in seg_paths),
        encoding="utf-8"
    )
    silent_video = work_dir / "silent_full.mp4"
    subprocess.run([
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0", "-i", str(concat_list),
        "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
        str(silent_video)
    ], capture_output=True, check=True)
    print(f"  [OK] Concatenated {len(seg_paths)} segments")

    # ── 5. Burn subtitles (bold, high-contrast, YouTube-style) ───────────────
    srt_safe = str(srt_path.resolve()).replace("\\", "/").replace(":", "\\:")
    subtitled_video = work_dir / "with_subs.mp4"
    # Bold white text, thick black stroke, slight shadow — high retention style
    caption_style = (
        "FontSize=28,Bold=1,"
        "PrimaryColour=&H00FFFFFF,"   # white text
        "OutlineColour=&H00000000,"   # black stroke
        "BackColour=&H60000000,"      # semi-transparent background strip
        "BorderStyle=4,"              # box background
        "Outline=2,Shadow=1,"
        "MarginV=50"                  # lift from bottom edge
    )
    sub_cmd = [
        "ffmpeg", "-y", "-i", str(silent_video),
        "-vf", f"subtitles='{srt_safe}':force_style='{caption_style}'",
        "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
        str(subtitled_video)
    ]
    result_sub = subprocess.run(sub_cmd, capture_output=True, text=True)
    if result_sub.returncode != 0:
        print("  [!] Subtitle burn skipped (path issue) — raw video kept, .srt alongside")
        subtitled_video = silent_video

    # ── 6. Mux audio ──────────────────────────────────────────────────────────
    final_path = VIDEOS_DIR / f"final_{idea_id}.mp4"
    if vo_mp3 and vo_mp3.exists():
        mux_result = subprocess.run([
            "ffmpeg", "-y",
            "-i", str(subtitled_video),
            "-i", str(vo_mp3),
            "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
            "-shortest", str(final_path)
        ], capture_output=True, text=True)
        if mux_result.returncode != 0:
            shutil.copy(str(subtitled_video), str(final_path))
    else:
        shutil.copy(str(subtitled_video), str(final_path))

    size_mb = final_path.stat().st_size / 1024 / 1024
    actual_dur = get_audio_duration(final_path)
    print(f"\n  [OK] Final video: {final_path}")
    print(f"       Size: {size_mb:.1f} MB | Duration: {actual_dur/60:.1f} min")

    # ── 7. Viral clips ────────────────────────────────────────────────────────
    try:
        from viral_clipper import create_viral_clips
        clips = create_viral_clips(final_path, sections, idea_id, actual_dur)
        print(f"  [OK] {len(clips)} viral clips created")
    except Exception as e:
        print(f"  [!] Viral clip creation failed: {e}")
        clips = []

    # ── 8. Instagram ready_to_post bundle ─────────────────────────────────────
    if clips:
        _export_instagram_bundle(video_entry, script_data, clips, idea_id)

    return str(final_path)


def _export_instagram_bundle(video_entry: dict, script_data: dict,
                              clip_paths: list, idea_id: str):
    """Export ready_to_post/<id>/ folder with clips + caption + instructions."""
    bundle_dir = Path("ready_to_post") / idea_id[:30]
    bundle_dir.mkdir(parents=True, exist_ok=True)

    # Copy best clip (first = hook)
    for i, clip in enumerate(clip_paths[:4]):
        dest = bundle_dir / f"reel_{i+1}.mp4"
        shutil.copy(str(clip), str(dest))

    # Build caption with hashtags
    tags = video_entry.get("tags", script_data.get("tags", []))
    hashtags = " ".join(f"#{t.replace(' ','')}" for t in tags[:15])
    desc_short = (video_entry.get("description") or script_data.get("description", ""))[:300]

    caption = f"""{video_entry.get('title', '')}

{desc_short}

{hashtags}

#Shorts #Reels #Bihar #IndianYouTuber #JumboPack"""

    (bundle_dir / "caption.txt").write_text(caption, encoding="utf-8")

    readme = f"""Instagram Ready-to-Post Bundle
==============================
Video: {video_entry.get('title', '')}
Created: {bundle_dir}

Files:
  reel_1.mp4 ... reel_{len(clip_paths[:4])}.mp4  — 9:16 vertical clips for Reels/Shorts
  caption.txt  — ready caption with hashtags

Upload options:
  A) Manual: Open Instagram app -> Reels -> select reel_1.mp4 -> paste caption
  B) Graph API: Set INSTAGRAM_ACCESS_TOKEN + INSTAGRAM_ACCOUNT_ID in .env
     then run: python uploader.py instagram {idea_id[:30]}
"""
    (bundle_dir / "README.txt").write_text(readme, encoding="utf-8")
    print(f"  [OK] Instagram bundle: {bundle_dir}/")


# ── Script file parser ────────────────────────────────────────────────────────

def _parse_script_file(script_text: str, entry: dict) -> dict:
    """
    Parse a JumboPack .txt script into structured sections using a strict state machine.
    Only text under DISPLAY:/TTS: labels is captured — all other lines are metadata.
    """
    sections = []
    current = None
    state = None  # 'display' | 'tts' | None
    duration_re = re.compile(r"\(~?(\d+)s?\)")

    for line in script_text.splitlines():
        raw = line.strip()

        # Skip blank lines and pure separators
        if not raw:
            continue
        if re.match(r'^-{3,}$', raw):
            state = None
            continue
        if re.match(r'^={3,}', raw):
            continue

        # Section header: [HOOK], [CHAPTER_1], [OUTRO/CTA] etc.
        m = re.match(r'^\[([A-Z_0-9/& ]+)\]', line)
        if m:
            if current:
                sections.append(current)
            dur_m = duration_re.search(line)
            current = {
                "section": m.group(1).strip(),
                "duration_sec": int(dur_m.group(1)) if dur_m else 45,
                "display_text": "",
                "tts_text": "",
                "b_roll": "",
                "visual_query": "",
                "visual_queries": [],
            }
            state = None
            continue

        if current is None:
            continue

        raw_up = raw.upper()
        if raw_up.startswith("VISUAL_QUERIES:"):
            vqs = [q.strip() for q in raw[15:].split("|") if q.strip()]
            current["visual_queries"] = vqs
            state = None
        elif raw_up.startswith("VISUAL:"):
            current["visual_query"] = raw[7:].strip()
            state = None
        elif raw_up.startswith("B-ROLL:"):
            current["b_roll"] = raw[7:].strip()
            state = None
        elif raw == "DISPLAY:":
            state = "display"
        elif raw == "TTS:":
            state = "tts"
        elif raw_up.startswith("END SCREEN:"):
            state = None  # skip end-screen content
        elif state == "display":
            current["display_text"] += raw + " "
        elif state == "tts":
            current["tts_text"] += raw + " "
        # Lines outside any known state (title/tags/metadata headers) are silently skipped

    if current:
        sections.append(current)

    for sec in sections:
        sec["display_text"] = sec["display_text"].strip()
        sec["tts_text"] = sec["tts_text"].strip()
        if not sec["tts_text"]:
            sec["tts_text"] = sec["display_text"]
        if not sec["display_text"]:
            sec["display_text"] = sec["tts_text"]
        if not sec["visual_query"]:
            sec["visual_query"] = sec.get("b_roll") or sec.get("section", "").lower()

    if not sections:
        sections = [{
            "section": "FULL",
            "duration_sec": 600,
            "display_text": entry.get("title", ""),
            "tts_text": entry.get("title", ""),
            "b_roll": entry.get("title", ""),
            "visual_query": entry.get("title", "technology"),
        }]

    return {
        "title": entry.get("title", ""),
        "description": entry.get("description", ""),
        "tags": entry.get("tags", []),
        "script": sections,
    }


def build_from_queue_entry(video_id: str, preview: bool = False):
    pending_path = QUEUE_DIR / "pending_videos.json"
    if not pending_path.exists():
        print("No pending videos found.")
        return

    pending = json.loads(pending_path.read_text(encoding="utf-8"))
    entry = next((v for v in pending if v["id"] == video_id), None)
    if not entry:
        print(f"Video ID not found: {video_id}")
        print("Available IDs:")
        for v in pending:
            has = "[built]" if v.get("file_path") else "[needs build]"
            print(f"  {has} {v['id']}")
        return

    script_path = Path(entry.get("script_path", ""))
    if not script_path.exists():
        print(f"Script file not found: {script_path}")
        return

    script_text = script_path.read_text(encoding="utf-8")
    script_data = _parse_script_file(script_text, entry)

    mode = "[PREVIEW] " if preview else ""
    print(f"\n=== {mode}Auto-Building: {entry['title']} ===\n")
    final_path = build_video(entry, script_data, preview=preview)

    entry["file_path"] = final_path
    entry["auto_built"] = True
    pending_path.write_text(json.dumps(pending, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n[OK] Queue updated. Next: python approval_cli.py videos")


def main():
    print("\n=== JumboPack Auto Builder ===\n")

    if len(sys.argv) < 2:
        pending_path = QUEUE_DIR / "pending_videos.json"
        if pending_path.exists():
            pending = json.loads(pending_path.read_text(encoding="utf-8"))
            print("Pending videos:")
            for v in pending:
                has = "[built]" if v.get("file_path") else "[needs build]"
                print(f"  {has} {v['id']}")
                print(f"       {v['title']}")
        print("\nUsage:")
        print("  python auto_builder.py preview <id> - Quick preview (~90s, 1-2 min render)")
        print("  python auto_builder.py <video_id>   - Build full video")
        print("  python auto_builder.py all          - Build all unbuilt videos")
        return

    target = sys.argv[1]
    if target == "preview":
        vid_id = sys.argv[2] if len(sys.argv) > 2 else None
        if not vid_id:
            print("Usage: python auto_builder.py preview <video_id>")
            return
        build_from_queue_entry(vid_id, preview=True)
    elif target == "all":
        pending_path = QUEUE_DIR / "pending_videos.json"
        if not pending_path.exists():
            print("No pending videos.")
            return
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
        ids = [v["id"] for v in pending if not v.get("file_path")]
        print(f"Building {len(ids)} video(s)...\n")
        for vid_id in ids:
            build_from_queue_entry(vid_id)
    else:
        build_from_queue_entry(target)


if __name__ == "__main__":
    main()
