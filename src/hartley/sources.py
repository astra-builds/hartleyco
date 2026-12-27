"""Where emails come from. Every source has the same two calls: list_ids() and fetch(id).

Any connection problem becomes a SourceError, so the runner can retry and alert the same way
whatever the source is (local folder in testing, Gmail in the pilot, Outlook/M365 later)."""
from __future__ import annotations

import base64
from pathlib import Path


class SourceError(RuntimeError):
    """The mailbox could not be reached or read. Nothing was changed."""


class FolderSource:
    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def list_ids(self) -> list[str]:
        try:
            return sorted(p.name for p in self.folder.iterdir() if p.suffix.lower() == ".eml")
        except OSError as e:
            raise SourceError(f"mail folder unavailable: {type(e).__name__}") from e

    def fetch(self, mid: str) -> bytes:
        try:
            return (self.folder / mid).read_bytes()
        except OSError as e:
            raise SourceError(f"could not read message: {type(e).__name__}") from e


class GmailSource:
    """Read-only Gmail access (gmail.readonly scope). Never modifies the mailbox."""

    def __init__(self, service, *, query: str = "in:inbox", page_size: int = 100):
        self.service, self.query, self.page_size = service, query, page_size

    def list_ids(self) -> list[str]:
        ids, token = [], None
        try:
            while True:
                resp = self.service.users().messages().list(
                    userId="me", q=self.query, pageToken=token, maxResults=self.page_size).execute()
                ids += [m["id"] for m in resp.get("messages", [])]
                token = resp.get("nextPageToken")
                if not token:
                    return ids
        except Exception as e:
            raise SourceError(f"Gmail unavailable: {type(e).__name__}") from e

    def fetch(self, mid: str) -> bytes:
        try:
            raw = self.service.users().messages().get(userId="me", id=mid, format="raw").execute()["raw"]
        except Exception as e:
            raise SourceError(f"Gmail message unavailable: {type(e).__name__}") from e
        return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
