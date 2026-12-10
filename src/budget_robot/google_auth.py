"""Google sign-in as you, with an OAuth "desktop app" client from your own Google Cloud project.

Sign in once with `budget-robot auth`. It listens on the auth port inside the container; with an SSH tunnel from
your computer (ssh -L 8765:localhost:8765 your-docker-host) the sign-in page's redirect reaches it. The refresh token is
saved in the secrets volume, readable only by the worker's user.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

SCOPES = [
    "https://www.googleapis.com/auth/drive",  # to see and move the statements you upload
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/documents",  # monthly summaries (Phase 4)
]


class NotSignedIn(RuntimeError):
    pass


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def client_config(client_id: str, client_secret: str) -> dict[str, Any]:
    """The same structure as the JSON file Google offers for a desktop client."""
    return {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }


def sign_in(
    client_secret_file: Path, token_file: Path, port: int, client_id: str = "", client_secret: str = ""
) -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow

    if client_secret_file.exists():
        flow = InstalledAppFlow.from_client_secrets_file(str(client_secret_file), SCOPES)
    elif client_id and client_secret:
        flow = InstalledAppFlow.from_client_config(client_config(client_id, client_secret), SCOPES)
    else:
        raise NotSignedIn(
            f"No OAuth client: save its JSON file as {client_secret_file}, or set BUDGET_ROBOT_GOOGLE_CLIENT_ID and "
            "BUDGET_ROBOT_GOOGLE_CLIENT_SECRET in .env (see README, Google setup)."
        )
    creds = flow.run_local_server(
        host="localhost",
        bind_addr="0.0.0.0",
        port=port,
        open_browser=False,
        authorization_prompt_message="Open this link in a browser on the computer with the SSH tunnel:\n{url}\n",
        success_message="Budget Robot is signed in. You can close this tab.",
        access_type="offline",
        prompt="consent",
    )
    _write_private(token_file, creds.to_json())


def credentials(token_file: Path) -> Credentials:
    if not token_file.exists():
        raise NotSignedIn("Not signed in to Google yet: run `budget-robot auth` once.")
    creds: Credentials = Credentials.from_authorized_user_file(  # type: ignore[no-untyped-call]
        str(token_file), SCOPES
    )
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())  # type: ignore[no-untyped-call]
            _write_private(token_file, creds.to_json())  # type: ignore[no-untyped-call]
        else:
            raise NotSignedIn("The saved Google sign-in no longer works: run `budget-robot auth` again.")
    return creds


def services(token_file: Path) -> tuple[Any, Any]:
    """Drive and Sheets API clients."""
    from googleapiclient.discovery import build

    creds = credentials(token_file)
    drive = build("drive", "v3", credentials=creds, cache_discovery=False)
    sheets = build("sheets", "v4", credentials=creds, cache_discovery=False)
    return drive, sheets
