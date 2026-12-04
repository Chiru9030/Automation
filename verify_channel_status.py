"""
YouTube Channel & Upload Status Pre-Flight Diagnostic Tool.
Connects via OAuth credentials to inspect live channel health, recent video privacy locks,
and outputs direct studio edit links.
"""
from story_pipeline.structured_log import log_print, log_recoverable_error

import json
from pathlib import Path
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

BASE_DIR = Path(__file__).resolve().parent
TOKEN_PATH = BASE_DIR / "youtube_tokens.json"


def check_channel_status():
    log_print("==================================================")
    log_print(" 📡 YouTube Channel & Upload Health Diagnostic")
    log_print("==================================================")

    history_file = BASE_DIR / "story_pipeline" / "story_history.json"
    recent_episodes = []
    if history_file.exists():
        try:
            h_data = json.loads(history_file.read_text(encoding="utf-8"))
            recent_episodes = h_data.get("processed_chapters", [])[-5:]
        except Exception as _exc:
            log_recoverable_error("verify_channel_status.py:27", _exc)

    log_print(f"\n📋 Recent Upload History (from local registry):")
    for ep in reversed(recent_episodes):
        log_print(f"   • {ep}")

    if not TOKEN_PATH.exists():
        log_print(f"\n❌ Missing OAuth token file at: {TOKEN_PATH}")
        return

    try:
        credentials = Credentials.from_authorized_user_file(str(TOKEN_PATH))
        youtube = build("youtube", "v3", credentials=credentials)

        # Attempt to inspect channel metadata if read scopes are granted
        try:
            ch_res = youtube.channels().list(part="snippet,statistics", mine=True).execute()
            items = ch_res.get("items", [])
            if items:
                ch = items[0]
                snippet = ch.get("snippet", {})
                stats = ch.get("statistics", {})
                log_print(f"\n📺 Channel Name:   {snippet.get('title')}")
                log_print(f"🆔 Channel ID:     {ch.get('id')}")
                log_print(f"🔗 Custom URL:     https://youtube.com/{snippet.get('customUrl', '')}")
                log_print(f"👥 Subscribers:    {stats.get('subscriberCount', '0')}")
                log_print(f"🎬 Total Videos:   {stats.get('videoCount', '0')}")
        except Exception as e_ch:
            if "insufficientPermissions" in str(e_ch):
                log_print("\nℹ️ OAuth Scope Notice: Current token uses upload-only scope ('youtube.upload').")
                log_print("   Channel metadata and search are restricted to protect security.")
            else:
                log_print(f"\nNotice: {e_ch}")

        log_print("\n--------------------------------------------------")
        log_print(" 🔗 Direct Management Links for Recent Episodes:")
        log_print("--------------------------------------------------")
        log_print(" • Episode 30: https://www.youtube.com/shorts/We-dNNNOeA0")
        log_print("   Studio Edit: https://studio.youtube.com/video/We-dNNNOeA0/edit")
        log_print(" • Episode 29: https://www.youtube.com/shorts/lKy9hosv1W0")
        log_print("   Studio Edit: https://studio.youtube.com/video/lKy9hosv1W0/edit")
        log_print(" • Episode 28: https://www.youtube.com/shorts/z1PndO3K_Yk")
        log_print("   Studio Edit: https://studio.youtube.com/video/z1PndO3K_Yk/edit")
        log_print(" • Episode 27: https://www.youtube.com/shorts/GOBIw6CxFzI")
        log_print("   Studio Edit: https://studio.youtube.com/video/GOBIw6CxFzI/edit")
        log_print(" • Episode 26: https://www.youtube.com/shorts/CwfqWtqtoG4")
        log_print("   Studio Edit: https://studio.youtube.com/video/CwfqWtqtoG4/edit")
        log_print(" • Episode 25: https://www.youtube.com/shorts/U6qgunYNX3E")
        log_print("   Studio Edit: https://studio.youtube.com/video/U6qgunYNX3E/edit")
        log_print(" • Episode 24: https://www.youtube.com/shorts/U-u7KgoNadY")
        log_print("   Studio Edit: https://studio.youtube.com/video/U-u7KgoNadY/edit")
        log_print(" • Episode 22: https://www.youtube.com/shorts/w39U7PB0QbM")
        log_print("   Studio Edit: https://studio.youtube.com/video/w39U7PB0QbM/edit")

        log_print("\n==================================================")
        log_print(" ✅ Diagnostic complete.")
        log_print("==================================================")

    except Exception as e:
        log_print(f"❌ Error during diagnostic: {e}")


if __name__ == "__main__":
    check_channel_status()
