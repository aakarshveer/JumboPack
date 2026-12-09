"""
JumboPack - Uploader
Uploads approved videos to YouTube and clips to Instagram.

YouTube: Uses YouTube Data API v3 (free, 10,000 units/day)
Instagram: Uses Instagram Graph API (free, requires Meta Business account)

Setup:
  YouTube  -> Get credentials from Google Cloud Console
  Instagram -> Get token from Meta for Developers
"""

import json
import os
import sys
from pathlib import Path
from datetime import datetime

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # python-dotenv not installed yet; run setup.py first

QUEUE_DIR = Path("queue")
APPROVED_VIDEOS = QUEUE_DIR / "approved_videos.json"
UPLOADED_LOG = QUEUE_DIR / "uploaded_log.json"
CLIPS_DIR = Path("clips")

YOUTUBE_CLIENT_SECRET = os.getenv("YOUTUBE_CLIENT_SECRET_PATH", "credentials/youtube_client_secret.json")
INSTAGRAM_ACCESS_TOKEN = os.getenv("INSTAGRAM_ACCESS_TOKEN", "")
INSTAGRAM_ACCOUNT_ID = os.getenv("INSTAGRAM_ACCOUNT_ID", "")


def load_json(path):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return []


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


# ─────────────────────────────────────────────
# YOUTUBE UPLOAD
# ─────────────────────────────────────────────

def upload_to_youtube(video: dict) -> str | None:
    """Upload a video to YouTube. Returns video URL or None on failure."""
    try:
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
        from google_auth_oauthlib.flow import InstalledAppFlow
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        import pickle
    except ImportError:
        print("Run: pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib")
        return None

    SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
    TOKEN_PATH = Path("credentials/youtube_token.pickle")

    creds = None
    if TOKEN_PATH.exists():
        with open(TOKEN_PATH, "rb") as f:
            creds = pickle.load(f)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(YOUTUBE_CLIENT_SECRET, SCOPES)
            creds = flow.run_local_server(port=0)
        TOKEN_PATH.parent.mkdir(exist_ok=True)
        with open(TOKEN_PATH, "wb") as f:
            pickle.dump(creds, f)

    youtube = build("youtube", "v3", credentials=creds)

    file_path = video.get("file_path", "")
    if not file_path or not Path(file_path).exists():
        print(f"  ERROR: Video file not found: {file_path}")
        return None

    # Map pillar to category
    pillar_category = {
        "travel_vlog": "19",        # Travel & Events
        "ai_tech": "28",            # Science & Technology
        "project_build": "28",
        "daily_interesting": "22",  # People & Blogs
        "bihar_documentary": "19",
    }
    category_id = pillar_category.get(video.get("pillar", ""), "22")

    body = {
        "snippet": {
            "title": video["title"],
            "description": video.get("description", ""),
            "tags": video.get("tags", []),
            "categoryId": category_id,
            "defaultLanguage": "hi",
        },
        "status": {
            "privacyStatus": "private",  # Upload as private first, then you review
            "selfDeclaredMadeForKids": False,
        }
    }

    media = MediaFileUpload(file_path, chunksize=5 * 1024 * 1024, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    print(f"  Uploading to YouTube: {video['title']}")
    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            print(f"  Progress: {int(status.progress() * 100)}%")

    video_id = response["id"]
    url = f"https://www.youtube.com/watch?v={video_id}"
    print(f"  [OK] Uploaded (private): {url}")
    return url


# ─────────────────────────────────────────────
# INSTAGRAM UPLOAD
# ─────────────────────────────────────────────

def upload_reel_to_instagram(clip_path: str, caption: str) -> bool:
    """
    Upload a Reel via Instagram Graph API.
    Requires: INSTAGRAM_ACCESS_TOKEN + INSTAGRAM_ACCOUNT_ID in .env
    AND the video must be reachable at a public URL (we support direct upload
    via the resumable container upload endpoint added in Graph API v18+).

    If credentials are missing, prints instructions and returns False.
    """
    if not INSTAGRAM_ACCESS_TOKEN or not INSTAGRAM_ACCOUNT_ID:
        print("  [Instagram] Credentials not configured.")
        print("  Set INSTAGRAM_ACCESS_TOKEN and INSTAGRAM_ACCOUNT_ID in .env")
        print("  How to get them: Meta for Developers -> Instagram Basic Display")
        print(f"  Your clip is ready at: {clip_path}")
        return False

    try:
        import requests as req
    except ImportError:
        print("  Run: pip install requests")
        return False

    base = f"https://graph.facebook.com/v19.0/{INSTAGRAM_ACCOUNT_ID}"

    # Step 1: Upload video bytes to get a container
    print("  [IG] Uploading video container...")
    with open(clip_path, "rb") as f:
        upload_resp = req.post(
            f"{base}/media",
            params={"access_token": INSTAGRAM_ACCESS_TOKEN},
            data={"media_type": "REELS", "caption": caption[:2200]},
            files={"video_file": f},
            timeout=120,
        )
    if not upload_resp.ok:
        print(f"  [IG] Container creation failed: {upload_resp.text[:200]}")
        return False

    container_id = upload_resp.json().get("id")
    if not container_id:
        print("  [IG] No container ID returned.")
        return False

    # Step 2: Publish
    print("  [IG] Publishing Reel...")
    pub_resp = req.post(
        f"{base}/media_publish",
        params={"access_token": INSTAGRAM_ACCESS_TOKEN},
        data={"creation_id": container_id},
        timeout=30,
    )
    if pub_resp.ok and pub_resp.json().get("id"):
        print(f"  [OK] Reel published! ID: {pub_resp.json()['id']}")
        return True

    print(f"  [IG] Publish failed: {pub_resp.text[:200]}")
    print(f"  Clip available locally: {clip_path}")
    return False


def show_instagram_bundle(idea_id: str):
    """Print contents of the ready_to_post bundle for an idea."""
    bundle_dir = Path("ready_to_post") / idea_id[:30]
    if not bundle_dir.exists():
        print(f"  No bundle found at {bundle_dir}")
        print("  Run auto_builder.py first to generate clips.")
        return
    print(f"\n  Instagram bundle: {bundle_dir}/")
    for f in sorted(bundle_dir.iterdir()):
        size = f.stat().st_size // 1024
        print(f"    {f.name:30s} {size:>6} KB")
    caption_path = bundle_dir / "caption.txt"
    if caption_path.exists():
        print(f"\n  Caption preview:\n")
        print("  " + caption_path.read_text(encoding="utf-8")[:300].replace("\n", "\n  "))


# ─────────────────────────────────────────────
# MAIN UPLOAD FLOW
# ─────────────────────────────────────────────

def upload_all_approved():
    approved = load_json(APPROVED_VIDEOS)
    if not approved:
        print("No approved videos to upload.")
        return

    uploaded_log = load_json(UPLOADED_LOG)
    uploaded_ids = {u["id"] for u in uploaded_log}

    for video in approved:
        if video["id"] in uploaded_ids:
            print(f"Already uploaded: {video['title']}")
            continue

        print(f"\nProcessing: {video['title']}")

        yt_url = upload_to_youtube(video)
        if yt_url:
            # Find corresponding clips
            clip_files = list(CLIPS_DIR.glob(f"*{video.get('idea_id', '')[:15]}*.mp4"))

            log_entry = {
                "id": video["id"],
                "title": video["title"],
                "youtube_url": yt_url,
                "instagram_clips": [str(c) for c in clip_files],
                "uploaded_at": datetime.now().isoformat(),
                "pillar": video.get("pillar"),
            }
            uploaded_log.append(log_entry)
            save_json(UPLOADED_LOG, uploaded_log)

            if clip_files:
                print(f"\n  {len(clip_files)} Instagram clips ready:")
                for c in clip_files:
                    print(f"    {c}")
                print("  Upload these to Instagram manually or set up Graph API.")

    save_json(UPLOADED_LOG, uploaded_log)
    print("\nUpload session complete. Log saved to queue/uploaded_log.json")


def main():
    print("\n=== JumboPack Uploader ===\n")

    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        if cmd == "upload":
            upload_all_approved()
        elif cmd == "log":
            log = load_json(UPLOADED_LOG)
            for entry in log:
                print(f"  [{entry['uploaded_at'][:10]}] {entry['title']}")
                print(f"    YouTube: {entry.get('youtube_url', 'N/A')}")
                clips = entry.get("instagram_clips", [])
                print(f"    IG Clips: {len(clips)}")
        elif cmd == "instagram" and len(sys.argv) > 2:
            # Upload best reel from ready_to_post bundle
            idea_id = sys.argv[2]
            bundle_dir = Path("ready_to_post") / idea_id[:30]
            reels = sorted(bundle_dir.glob("reel_*.mp4"))
            if not reels:
                print(f"No reels found in {bundle_dir}")
                return
            caption_path = bundle_dir / "caption.txt"
            caption = caption_path.read_text(encoding="utf-8") if caption_path.exists() else ""
            upload_reel_to_instagram(str(reels[0]), caption)
        elif cmd == "bundle" and len(sys.argv) > 2:
            show_instagram_bundle(sys.argv[2])
        return

    print("Setup required:")
    print("  YouTube:   Put client_secret.json in credentials/")
    print("  Instagram: Set INSTAGRAM_ACCESS_TOKEN + INSTAGRAM_ACCOUNT_ID env vars")
    print()
    upload_all_approved()


if __name__ == "__main__":
    main()
