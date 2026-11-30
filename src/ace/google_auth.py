"""Google sign in for Drive.

`ace drive login` opens a browser once, then the refresh token is saved in
data/google_token.json and reused (and refreshed) from then on.

Only the drive.file scope is asked for: ACE can see and change the files it
uploaded itself, nothing else in your Drive.
"""
from __future__ import annotations

from typing import Callable

from .config import Settings

SCOPES = ["https://www.googleapis.com/auth/drive.file"]


def login(cfg: Settings) -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not cfg.google_client_id or not cfg.google_client_secret:
        raise SystemExit("Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env first (see README).")
    client = {"installed": {
        "client_id": cfg.google_client_id,
        "client_secret": cfg.google_client_secret,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"],
    }}
    flow = InstalledAppFlow.from_client_config(client, SCOPES)
    # prompt=consent makes google send a refresh token every time
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    cfg.google_token_path.write_text(creds.to_json(), encoding="utf-8")


def token_getter(cfg: Settings) -> Callable[[], str]:
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not cfg.google_token_path.exists():
        raise SystemExit("Not signed in to Google yet, run: ace drive login")
    creds = Credentials.from_authorized_user_file(str(cfg.google_token_path), SCOPES)

    def get() -> str:
        if not creds.valid:
            try:
                creds.refresh(Request())
            except RefreshError:
                raise SystemExit("Google sign in expired, run: ace drive login") from None
            cfg.google_token_path.write_text(creds.to_json(), encoding="utf-8")
        return creds.token

    return get
