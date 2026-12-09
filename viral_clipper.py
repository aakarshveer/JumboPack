"""
JumboPack - Viral Clipper
Uses Gemini to identify the top 2-4 most viral/retention moments in a script,
then cuts them from the final video into vertical 9:16 clips with banner text.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

try:
    from google import genai
except ImportError:
    genai = None

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
CLIPS_DIR = Path("clips")


def pick_viral_moments(script_sections: list[dict], title: str,
                       total_duration: float) -> list[dict]:
    """
    Ask Gemini which sections have the highest viral/retention potential.
    Returns list of {start_sec, end_sec, headline, type} dicts, capped at 4.
    Falls back to heuristic selection if Gemini fails.
    """
    if not GEMINI_API_KEY or genai is None:
        return _heuristic_moments(script_sections, total_duration)

    # Build section index with timestamps
    sections_with_ts = []
    t = 0.0
    for i, sec in enumerate(script_sections):
        dur = float(sec.get("duration_sec", 30))
        sections_with_ts.append({
            "idx": i,
            "section": sec.get("section", f"Scene {i}"),
            "start_sec": round(t, 1),
            "end_sec": round(t + dur, 1),
            "text_preview": (sec.get("display_text") or sec.get("text", ""))[:200],
        })
        t += dur

    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        prompt = f"""You are a viral content strategist for YouTube Shorts and Instagram Reels.

Video: "{title}" (total {int(total_duration//60)}:{int(total_duration%60):02d})

Script sections with timestamps:
{json.dumps(sections_with_ts, ensure_ascii=False, indent=2)}

Pick the 2-4 BEST moments for viral Shorts/Reels. Criteria:
- Strong hook or shocking fact
- Emotional peak or climax
- Satisfying reveal or punchline
- Action-packed or visually interesting B-roll

Return ONLY a JSON array, each object:
{{
  "idx": <section index>,
  "start_sec": <float>,
  "end_sec": <float>,
  "headline": "<punchy 6-word max hook for banner text>",
  "type": "hook" or "climax" or "reveal" or "cta"
}}

Clips must be 20–59 seconds each. Adjust start/end within the section if needed."""

        response = client.models.generate_content(model="gemini-3.5-flash", contents=prompt)
        text = response.text.strip()
        if text.startswith("```"):
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]
        moments = json.loads(text)
        # Validate
        valid = []
        for m in moments:
            dur = float(m["end_sec"]) - float(m["start_sec"])
            if 15 <= dur <= 65 and float(m["end_sec"]) <= total_duration + 5:
                valid.append(m)
        return valid[:4] if valid else _heuristic_moments(script_sections, total_duration)
    except Exception as e:
        print(f"  [!] Gemini viral pick failed ({e}), using heuristic")
        return _heuristic_moments(script_sections, total_duration)


def _heuristic_moments(sections: list[dict], total_duration: float) -> list[dict]:
    """Heuristic: pick hook (10%), mid-climax (40%), and reveal (75%)."""
    moments = []
    t = 0.0
    for sec in sections:
        sec["_start"] = t
        t += float(sec.get("duration_sec", 30))

    targets = [0.08, 0.40, 0.72]
    for pct in targets:
        target_t = total_duration * pct
        best = min(sections, key=lambda s: abs(s["_start"] - target_t))
        start = best["_start"]
        dur = min(float(best.get("duration_sec", 30)), 59.0)
        moments.append({
            "start_sec": round(start, 1),
            "end_sec": round(start + dur, 1),
            "headline": best.get("section", "Watch This")[:30],
            "type": "highlight",
        })

    return moments


def _escape_drawtext(s: str) -> str:
    return s.replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:").replace("[", "\\[").replace("]", "\\]")


def _add_banner_and_crop(src_path: Path, out_path: Path,
                          headline: str, start: float, duration: float) -> bool:
    """Cut segment, center-crop to 9:16, burn in headline banner."""
    safe_headline = _escape_drawtext(headline[:40])

    # Font path for Windows
    font_path = ""
    for candidate in ["C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/calibrib.ttf"]:
        if Path(candidate).exists():
            font_path = candidate.replace("\\", "/").replace(":", "\\:")
            break

    font_arg = f":fontfile='{font_path}'" if font_path else ""

    drawtext = (
        f"drawtext=text='{safe_headline}'{font_arg}"
        f":fontsize=52:fontcolor=white:bordercolor=black:borderw=3"
        f":x=(w-text_w)/2:y=80"
    )

    # crop center to 9:16, then scale to 1080x1920
    vf = f"crop=in_h*9/16:in_h,scale=1080:1920,{drawtext}"

    cmd = [
        "ffmpeg", "-y",
        "-ss", str(start),
        "-i", str(src_path),
        "-t", str(duration),
        "-vf", vf,
        "-c:v", "libx264", "-preset", "fast", "-crf", "22",
        "-c:a", "aac", "-b:a", "128k",
        str(out_path)
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        # Fallback without drawtext if font issue
        vf_simple = "crop=in_h*9/16:in_h,scale=1080:1920"
        cmd2 = [
            "ffmpeg", "-y",
            "-ss", str(start), "-i", str(src_path),
            "-t", str(duration),
            "-vf", vf_simple,
            "-c:v", "libx264", "-preset", "fast", "-crf", "22",
            "-c:a", "aac", "-b:a", "128k",
            str(out_path)
        ]
        result2 = subprocess.run(cmd2, capture_output=True, text=True)
        return result2.returncode == 0
    return True


def create_viral_clips(video_path: Path, script_sections: list[dict],
                       idea_id: str, actual_duration: float) -> list[Path]:
    """
    Main entry: analyze script, pick viral moments, cut 9:16 clips.
    Returns list of clip paths.
    """
    CLIPS_DIR.mkdir(exist_ok=True)

    title = idea_id.replace("_", " ")
    print(f"\n  Picking viral moments (Gemini)...")
    moments = pick_viral_moments(script_sections, title, actual_duration)
    print(f"  Found {len(moments)} viral moment(s)")

    clip_paths = []
    for i, moment in enumerate(moments):
        start = float(moment["start_sec"])
        end = float(moment["end_sec"])
        dur = min(end - start, 59.0)
        headline = moment.get("headline", f"Part {i+1}")
        clip_type = moment.get("type", "clip")

        # Clamp to actual video bounds
        if start >= actual_duration:
            continue
        dur = min(dur, actual_duration - start)

        safe_id = idea_id[:18]
        out_path = CLIPS_DIR / f"short_{safe_id}_{i+1}_{clip_type}.mp4"

        print(f"  Cutting clip {i+1}: [{start:.0f}s-{start+dur:.0f}s] '{headline}'")
        if _add_banner_and_crop(video_path, out_path, headline, start, dur):
            clip_paths.append(out_path)
            size_kb = out_path.stat().st_size // 1024
            print(f"  [OK] {out_path.name} ({size_kb} KB)")
        else:
            print(f"  [FAIL] Could not create clip {i+1}")

    return clip_paths


def main():
    if len(sys.argv) < 3:
        print("Usage: python viral_clipper.py <video.mp4> <pending_video_id>")
        return

    video_path = Path(sys.argv[1])
    video_id = sys.argv[2]

    if not video_path.exists():
        print(f"Video not found: {video_path}")
        return

    # Load script sections from queue
    from pathlib import Path as _P
    pending_path = _P("queue/pending_videos.json")
    if not pending_path.exists():
        print("No pending_videos.json found")
        return

    pending = json.loads(pending_path.read_text(encoding="utf-8"))
    entry = next((v for v in pending if v["id"] == video_id), None)
    if not entry:
        print(f"ID not found: {video_id}")
        return

    # Get actual video duration
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(video_path)],
        capture_output=True, text=True
    )
    dur = 60.0
    if result.returncode == 0:
        dur = float(json.loads(result.stdout)["format"].get("duration", 60))

    clips = create_viral_clips(video_path, [], video_id, dur)
    print(f"\n{len(clips)} clips created in clips/")


if __name__ == "__main__":
    main()
