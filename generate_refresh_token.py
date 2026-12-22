"""Generate a Google OAuth refresh token for Drive + YouTube.

Download an OAuth Desktop App client JSON from Google Cloud Console and save it
as client_secret.json beside this script. Run locally:
    python -m pip install -r requirements.txt
    python generate_refresh_token.py

Copy the printed values into GitHub Actions secrets. Never commit the JSON file.
"""
from __future__ import annotations

import json
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]


def main() -> None:
    client_file = Path("client_secret.json")
    if not client_file.is_file():
        raise SystemExit("Missing client_secret.json. Download an OAuth Desktop App client file first.")

    flow = InstalledAppFlow.from_client_secrets_file(str(client_file), SCOPES)
    credentials = flow.run_local_server(
        host="localhost",
        port=0,
        access_type="offline",
        prompt="consent",
        authorization_prompt_message="Open this URL in your browser: {url}",
        success_message="Google authorization complete. You can close this tab.",
    )

    if not credentials.refresh_token:
        raise SystemExit(
            "Google did not return a refresh token. Revoke this app's access in your Google "
            "Account and run the script again with prompt=consent."
        )

    print("\nAdd these as GitHub Actions repository secrets:")
    print(f"GOOGLE_CLIENT_ID={credentials.client_id}")
    print(f"GOOGLE_CLIENT_SECRET={credentials.client_secret}")
    print(f"GOOGLE_REFRESH_TOKEN={credentials.refresh_token}")
    print("\nTreat all three values as passwords. Do not paste them into source files.")


if __name__ == "__main__":
    main()
