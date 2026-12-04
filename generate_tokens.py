"""
Auth Token Generator for Headless Cloud Automation.
Run this script ONCE locally on your workstation to produce:
1. youtube_tokens.json
2. instagram_session.json
"""
from story_pipeline.structured_log import log_print

import os
import sys

def generate_youtube_tokens():
    log_print("\n--- 1. Generating YouTube OAuth Tokens ---")
    client_secrets_file = "client_secrets.json"
    if not os.path.exists(client_secrets_file):
        log_print(f"Error: '{client_secrets_file}' not found.")
        log_print("Please download your OAuth 2.0 Client credentials JSON from Google Cloud Console,")
        log_print(f"rename it to '{client_secrets_file}', and place it in this directory.")
        return False

    try:
        import json
        from google_auth_oauthlib.flow import InstalledAppFlow

        with open(client_secrets_file) as f:
            secret_data = json.load(f)

        client_type = list(secret_data.keys())[0]
        port = 8080 if client_type == "web" else 0

        if client_type == "web":
            log_print("⚠️ Notice: Your client_secrets.json is configured as 'Web application'.")
            log_print(f"👉 Please make sure 'http://localhost:{port}/' is added in Google Cloud Console under:")
            log_print("   'Authorized redirect URIs' for this OAuth Client ID.\n")

        scopes = ["https://www.googleapis.com/auth/youtube.upload"]
        flow = InstalledAppFlow.from_client_secrets_file(client_secrets_file, scopes)
        credentials = flow.run_local_server(port=port)

        with open("youtube_tokens.json", "w") as token_file:
            token_file.write(credentials.to_json())

        log_print("✅ Successfully created 'youtube_tokens.json'!")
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
    log_print("==================================================")
    log_print(" Local Auth Token Generator for Video Automation ")
    log_print("==================================================")

    choice = input("Generate (1) YouTube tokens, (2) Instagram session, (3) Both? [1/2/3]: ").strip()

    if choice in ["1", "3"]:
        generate_youtube_tokens()

    if choice in ["2", "3"]:
        generate_instagram_session()

    log_print("\nDone! Upload the generated JSON file(s) securely to your cloud environment.")

