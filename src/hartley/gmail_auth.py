"""One-time Gmail authorisation for the pilot test inbox (read-only).

Run:  uv run python -m hartley.gmail_auth
The token is saved only if the signed-in account is the expected demo inbox, and only
after that check passes. Nothing here prints tokens or secrets."""
from __future__ import annotations

import os
import sys
from pathlib import Path

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]   # sending is added in Phase 4, never before
CONFIG_DIR = Path.home() / ".config" / "hartley"
CLIENT_SECRET = CONFIG_DIR / "client_secret.json"
TOKEN = CONFIG_DIR / "token.json"


class WrongAccount(RuntimeError):
    pass


def check_account(actual: str, expected: str) -> None:
    if actual.strip().lower() != expected.strip().lower():
        raise WrongAccount("signed in with a different Google account than the pilot inbox; nothing was saved")


def save_token(token_json: str, path: Path = TOKEN) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(token_json)
    os.chmod(path, 0o600)


def authorize(expected_email: str) -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    if not CLIENT_SECRET.exists():
        sys.exit(f"Missing {CLIENT_SECRET}. See the setup steps; then run this again.")
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
    creds = flow.run_local_server(port=0)
    me = build("gmail", "v1", credentials=creds).users().getProfile(userId="me").execute()
    check_account(me["emailAddress"], expected_email)
    save_token(creds.to_json())
    print(f"Connected to the pilot inbox ({me.get('messagesTotal', '?')} messages). Token saved privately.")


def load_credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        save_token(creds.to_json())
    return creds


if __name__ == "__main__":
    from .config import Config
    authorize(Config().firm_address)
