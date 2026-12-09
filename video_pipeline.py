"""
JumboPack - Video Pipeline
Takes approved ideas and helps you:
1. Generate a full Hinglish video script (Gemini)
2. Create intro/outro segments
3. For uploaded footage: extract highlights, add captions
4. Create Instagram clips from YouTube videos (FFmpeg)
"""

import json
import os
import sys
import subprocess
from pathlib import Path
from datetime import datetime

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # python-dotenv not installed yet; run setup.py first

try:
    from google import genai
except ImportError:
    print("Run: pip install google-genai")
    sys.exit(1)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
QUEUE_DIR = Path("queue")
VIDEOS_DIR = Path("videos")
CLIPS_DIR = Path("clips")  # Instagram clips go here

APPROVED_IDEAS = QUEUE_DIR / "approved_ideas.json"
PENDING_VIDEOS = QUEUE_DIR / "pending_videos.json"


def load_json(path):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return []


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def generate_script(idea: dict) -> dict:
    """
    Generate a 10-16 minute Hinglish YouTube script with dual-track narration
    and per-section visual_queries list for dynamic editing.
    """
    if not GEMINI_API_KEY:
        print("ERROR: Set GEMINI_API_KEY")
        sys.exit(1)

    client = genai.Client(api_key=GEMINI_API_KEY)

    prompt = (
        "Tu JumboPack ka script writer hai. Aakar ke liye likh - 22 saal ka creator, Bihar se, "
        "jo tech aur AI pe videos banata hai. Yeh FACELESS video hai - sirf voiceover, koi on-camera presenter nahi.\n\n"
        f"VIDEO IDEA:\n"
        f"Title: {idea['title']}\n"
        f"Hook: {idea.get('hook', '')}\n"
        f"Outline: {json.dumps(idea.get('outline', []))}\n"
        f"Pillar: {idea.get('pillar', '')}\n"
        f"Trend: {idea.get('trend_context', '')}\n\n"
        "====== TONE - MANDATORY ======\n"
        "Asli Hinglish likho jaise koi dost excitedly baat kar raha ho:\n"
        "- Hindi sentence structure + English tech/internet words freely mix karo\n"
        '  Example: "AI ne toh seedha server hi le liya!", "yaar yeh suno, professor ne itna bada claim kiya ki..."\n'
        "- Witty hooks, funny analogies, relatable desi comparisons\n"
        '  Example: "UPSC aspirant ki tarah stressed", "jugaad solution", "chai pite pite soch liya"\n'
        "- Short punchy beats - ek idea per sentence, tight pacing\n"
        '- Address viewer: "yaar", "bhai", "suno", "seedha baat karte hain"\n'
        '- Contrasts and twists: "lekin yahan ek twist hai", "aur doosri taraf", "yeh waala toh mujhe bhi nahi pata tha"\n\n'
        "NEVER USE:\n"
        '- "Chapter one", "Chapter 1:", "Strategy one:", "Point number" - flat essay style hai\n'
        "- Long formal English sentences - yeh Hindi creator hai, English professor nahi\n"
        '- Generic intros like "Hello everyone today we will discuss" - seedha hook se shuru karo\n\n'
        "STRUCTURE: 15-20 sections, total 600-960 seconds (10-16 min)\n"
        "Section names: HOOK, INTRO, then thematic short punchy Hindi/Hinglish names, then CLIMAX, OUTRO\n\n"
        "====== OUTPUT FORMAT ======\n"
        "Return ONLY valid JSON (no markdown, no backticks):\n"
        "{\n"
        '  "title": "catchy YouTube title in Hinglish",\n'
        '  "description": "YouTube description 400-500 chars, Hinglish, with CTA",\n'
        '  "tags": ["tag1","tag2","tag3","tag4","tag5","tag6","tag7","tag8"],\n'
        '  "thumbnail_text": "5-word bold thumbnail text",\n'
        '  "end_screen_cta": "subscribe + next video hook in Hinglish",\n'
        '  "script": [\n'
        "    {\n"
        '      "section": "HOOK",\n'
        '      "duration_sec": 45,\n'
        '      "display_text": "Hinglish captions exactly as spoken - punchy, 1-2 sentences per beat. Max 100 chars per sentence.",\n'
        '      "tts_text": "Same content, pronunciation-safe for hi-IN TTS voice. Spell out acronyms with dots: A.I., I.A.S., U.P.S.C., G.P.T., A.P.I. Keep all Hindi words as-is - the voice handles them natively. No special chars.",\n'
        '      "b_roll": "best 3-4 word English stock footage search query for this whole section",\n'
        '      "visual_queries": ["specific 2-4 word query for beat 1", "query for beat 2", "query for beat 3", "query for beat 4"],\n'
        '      "visual_query": "same as first entry in visual_queries"\n'
        "    }\n"
        "  ]\n"
        "}"
    )

    response = client.models.generate_content(model="gemini-3.5-flash", contents=prompt)
    text = response.text.strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    # strip trailing backticks
    text = text.rstrip("`").strip()

    script = json.loads(text)

    for sec in script.get("script", []):
        # Normalize text aliases
        if "display_text" in sec and "text" not in sec:
            sec["text"] = sec["display_text"]
        elif "text" in sec and "display_text" not in sec:
            sec["display_text"] = sec["text"]
            sec["tts_text"] = sec["text"]
        # Normalize visual_queries: ensure it's a list
        if "visual_queries" not in sec or not isinstance(sec.get("visual_queries"), list):
            q = sec.get("visual_query") or sec.get("b_roll") or sec.get("section", "")
            sec["visual_queries"] = [q[:60]] if q else []
        # Ensure visual_query is set to first entry
        if not sec.get("visual_query") and sec["visual_queries"]:
            sec["visual_query"] = sec["visual_queries"][0]

    return script


def save_script(idea: dict, script: dict):
    """Save script as a readable text file with VISUAL_QUERIES for multi-cut editing."""
    VIDEOS_DIR.mkdir(exist_ok=True)
    script_path = VIDEOS_DIR / f"{idea['id']}_script.txt"

    total_sec = sum(s.get("duration_sec", 0) for s in script.get("script", []))
    lines = [
        "=== JUMBPACK SCRIPT ===",
        f"Title: {script['title']}",
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"Est. Duration: {total_sec//60}:{total_sec%60:02d}",
        "",
        "--- YOUTUBE DESCRIPTION ---",
        script.get("description", ""),
        "",
        f"Tags: {', '.join(script.get('tags', []))}",
        "",
        "--- THUMBNAIL TEXT ---",
        script.get("thumbnail_text", ""),
        "",
        "="*60,
        "SCRIPT (dual-track: DISPLAY / TTS)",
        "="*60,
    ]

    for section in script.get("script", []):
        vq_list = section.get("visual_queries", [])
        vq_str = " | ".join(vq_list[:4]) if vq_list else section.get("visual_query", "")
        lines.extend([
            "",
            f"[{section['section']}] (~{section.get('duration_sec', 0)}s)",
            f"VISUAL: {section.get('visual_query', section.get('b_roll', ''))}",
            f"VISUAL_QUERIES: {vq_str}",
            f"B-ROLL: {section.get('b_roll', '')}",
            "",
            "DISPLAY:",
            section.get("display_text", section.get("text", "")),
            "",
            "TTS:",
            section.get("tts_text", section.get("text", "")),
            "---",
        ])

    lines.append(f"\nEND SCREEN: {script.get('end_screen_cta', '')}")
    script_path.write_text("\n".join(lines), encoding="utf-8")
    return str(script_path)


def create_instagram_clips(video_path: str, idea: dict) -> list[str]:
    """
    Cut a YouTube video into 60-90 second Instagram Reels clips using FFmpeg.
    Returns list of clip paths.
    """
    CLIPS_DIR.mkdir(exist_ok=True)
    clip_paths = []

    # Check FFmpeg available
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        print("WARNING: FFmpeg not found. Install from https://ffmpeg.org/download.html")
        return []

    # Get video duration
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", video_path],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        print(f"Could not probe video: {video_path}")
        return []

    info = json.loads(result.stdout)
    total_duration = float(info["format"]["duration"])

    safe_id = idea["id"][:20]

    clip_points = [
        (total_duration * 0.10, 60, "intro_hook"),
        (total_duration * 0.40, 90, "mid_highlight"),
        (total_duration * 0.70, 75, "outro_cta"),
    ]

    for start, duration, label in clip_points:
        if start + duration > total_duration:
            continue

        out_path = CLIPS_DIR / f"{safe_id}_{label}.mp4"

        cmd = [
            "ffmpeg", "-y",
            "-ss", str(int(start)),
            "-i", video_path,
            "-t", str(duration),
            "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2",
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "23",
            "-c:a", "aac",
            "-b:a", "128k",
            str(out_path)
        ]

        print(f"  Creating clip: {label}...")
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode == 0:
            clip_paths.append(str(out_path))
            print(f"  [OK] {out_path}")
        else:
            print(f"  [FAIL] FFmpeg error: {result.stderr[-200:]}")

    return clip_paths


def process_approved_ideas():
    """Generate scripts for all approved ideas."""
    ideas = load_json(APPROVED_IDEAS)
    if not ideas:
        print("No approved ideas found. Run approval_cli.py first.")
        return

    pending_videos = load_json(PENDING_VIDEOS)
    processed_ids = {v["idea_id"] for v in pending_videos}

    new_scripts = 0
    for idea in ideas:
        if idea["id"] in processed_ids:
            continue

        print(f"\nGenerating script for: {idea['title']}")
        try:
            script = generate_script(idea)
            script_path = save_script(idea, script)

            video_entry = {
                "id": f"vid_{idea['id']}",
                "idea_id": idea["id"],
                "title": script["title"],
                "pillar": idea["pillar"],
                "script_path": script_path,
                "description": script.get("description", ""),
                "tags": script.get("tags", []),
                "file_path": "",
                "platform": "youtube",
                "status": "pending",
                "created_at": datetime.now().isoformat(),
            }
            pending_videos.append(video_entry)
            new_scripts += 1
            print(f"  [OK] Script saved: {script_path}")

        except Exception as e:
            print(f"  ERROR: {e}")

    save_json(PENDING_VIDEOS, pending_videos)
    print(f"\n{new_scripts} scripts generated.")
    print("Next: python auto_builder.py <video_id>   or   python auto_builder.py preview <video_id>")


def add_video_file(video_id: str, file_path: str):
    """After recording, link the actual video file to its queue entry."""
    pending = load_json(PENDING_VIDEOS)
    for v in pending:
        if v["id"] == video_id:
            v["file_path"] = file_path
            v["status"] = "pending"
            print(f"[OK] Linked {file_path} to {v['title']}")
            save_json(PENDING_VIDEOS, pending)
            return
    print(f"Video ID not found: {video_id}")


def clip_approved_video(video_path: str, idea_title: str = "clip"):
    """Create Instagram clips from a video file."""
    fake_idea = {"id": f"manual_{datetime.now().strftime('%Y%m%d_%H%M')}", "title": idea_title}
    clips = create_instagram_clips(video_path, fake_idea)
    if clips:
        print(f"\n{len(clips)} Instagram clips created in /clips/")
    return clips


def main():
    print("\n=== JumboPack Video Pipeline ===\n")

    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        if cmd == "scripts":
            process_approved_ideas()
        elif cmd == "clip" and len(sys.argv) > 2:
            clip_approved_video(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "clip")
        elif cmd == "link" and len(sys.argv) > 3:
            add_video_file(sys.argv[2], sys.argv[3])
        return

    print("Commands:")
    print("  python video_pipeline.py scripts         - Generate scripts for approved ideas")
    print("  python video_pipeline.py clip <file.mp4> - Create Instagram clips from video")
    print("  python video_pipeline.py link <id> <file> - Link recorded video to queue entry")
    print()

    choice = input("Generate scripts for approved ideas now? [Y/n]: ").strip().lower()
    if choice != "n":
        process_approved_ideas()


if __name__ == "__main__":
    main()
