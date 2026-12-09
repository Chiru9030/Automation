"""
Auth Token Generator for Headless Cloud Automation.
Run this script ONCE locally on your workstation to produce:
1. youtube_tokens.json (optionally pushed directly to GitHub secret YOUTUBE_TOKENS)
2. instagram_session.json
"""
from story_pipeline.structured_log import log_print

import argparse
import json
import os
import subprocess
from pathlib import Path


def _load_normalized_client_config(client_secrets_file: str = "client_secrets.json", port: int = 8080) -> tuple[dict, str]:
    """Loads Google OAuth client secrets and injects localhost redirect URI if omitted on web clients."""
    data = json.loads(Path(client_secrets_file).read_text(encoding="utf-8"))
    client_type = next(iter(data.keys()))
    if client_type == "web":
        redirects = data["web"].setdefault("redirect_uris", [])
        local_uri = f"http://localhost:{port}/"
        if not redirects:
            redirects.append(local_uri)
    return data, client_type


def generate_youtube_tokens(push_gh: bool = False) -> bool:
    log_print("\n--- 1. Generating YouTube OAuth Tokens ---")
    client_secrets_file = "client_secrets.json"
    if not os.path.exists(client_secrets_file):
        log_print(f"Error: '{client_secrets_file}' not found.")
        log_print("Please download your OAuth 2.0 Client credentials JSON from Google Cloud Console,")
        log_print(f"rename it to '{client_secrets_file}', and place it in this directory.")
        return False

    try:
        from google_auth_oauthlib.flow import InstalledAppFlow

        port = 8080
        client_config, client_type = _load_normalized_client_config(client_secrets_file, port=port)

        if client_type == "web":
            log_print("⚠️ Notice: client_secrets.json is configured as 'Web application'.")
            log_print(f"   Make sure 'http://localhost:{port}/' is listed in Authorized redirect URIs in Google Cloud Console")
            log_print("   AND publish the OAuth Consent Screen to 'In production' so refresh tokens do not expire after 7 days.\n")

        scopes = [
            "https://www.googleapis.com/auth/youtube.upload",
            "https://www.googleapis.com/auth/youtube.force-ssl",
            "https://www.googleapis.com/auth/yt-analytics.readonly",
        ]
        flow = InstalledAppFlow.from_client_config(client_config, scopes)
        credentials = flow.run_local_server(port=(port if client_type == "web" else 0), access_type="offline", prompt="consent")

        Path("youtube_tokens.json").write_text(credentials.to_json(), encoding="utf-8")
        log_print("✅ Successfully created 'youtube_tokens.json'!")

        if push_gh:
            res = subprocess.run(
                ["gh", "secret", "set", "YOUTUBE_TOKENS", "-R", "Chiru9030/Automation"],
                input=Path("youtube_tokens.json").read_text(encoding="utf-8"),
                text=True,
                capture_output=True,
            )
            if res.returncode == 0:
                log_print("✅ Uploaded refreshed YOUTUBE_TOKENS directly to Chiru9030/Automation GitHub Secrets!")
            else:
                log_print(f"⚠️ GitHub secret upload skipped ({res.stderr.strip()}); run: gh secret set YOUTUBE_TOKENS -R Chiru9030/Automation < youtube_tokens.json")
        return True
    except Exception as e:
        log_print(f"Failed to generate YouTube tokens: {e}")
        return False


def generate_instagram_session():
    log_print("\n--- 2. Generating Instagram Session ---")
    username = os.getenv("IG_USERNAME") or input("Enter Instagram Username: ").strip()
    password = os.getenv("IG_PASSWORD") or input("Enter Instagram Password: ").strip()

    if not username or not password:
        log_print("Username and password are required.")
        return False

    try:
        from instagrapi import Client

        cl = Client()
        cl.login(username, password)
        cl.dump_settings("instagram_session.json")
        log_print(" Successfully created 'instagram_session.json'!")
        return True
    except Exception as e:
        log_print(f"Failed to generate Instagram session: {e}")
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Local Auth Token Generator for Video Automation")
    parser.add_argument("--youtube", action="store_true", help="Generate YouTube OAuth token non-interactively")
    parser.add_argument("--instagram", action="store_true", help="Generate Instagram session")
    parser.add_argument("--push-gh", action="store_true", help="Upload youtube_tokens.json to GitHub Actions Secret")
    args = parser.parse_args()

    log_print("==================================================")
    log_print(" Local Auth Token Generator for Video Automation ")
    log_print("==================================================")

    if args.youtube or args.instagram:
        if args.youtube:
            generate_youtube_tokens(push_gh=args.push_gh)
        if args.instagram:
            generate_instagram_session()
    else:
        choice = input("Generate (1) YouTube tokens, (2) Instagram session, (3) Both? [1/2/3]: ").strip()
        if choice in ["1", "3"]:
            generate_youtube_tokens(push_gh=args.push_gh)
        if choice in ["2", "3"]:
            generate_instagram_session()

    log_print("\nDone! Upload the generated JSON file(s) securely to your cloud environment.")

