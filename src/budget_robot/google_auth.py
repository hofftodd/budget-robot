"""Google sign-in as you, with an OAuth "desktop app" client from your own Google Cloud project.

Sign in once with `budget-robot auth`: open the link it prints in any browser, approve, and paste back the address
of the page Google sends you to. The refresh token is saved in the secrets volume, readable only by the worker's
user.
"""

from __future__ import annotations

import os
import urllib.parse
from collections.abc import Callable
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


def code_from_pasted(text: str) -> str:
    """Accept the whole redirect address from the browser's address bar, or just the code in it."""
    text = text.strip().strip("'\"")
    if "code=" in text:
        query = urllib.parse.urlparse(text).query or text.split("?", 1)[-1]
        values = urllib.parse.parse_qs(query).get("code")
        if values:
            return values[0]
    if not text or " " in text or text.startswith("http"):
        raise NotSignedIn("That doesn't look like the sign-in address. Run auth again and paste the whole address.")
    return text


def sign_in(
    client_secret_file: Path,
    token_file: Path,
    port: int,
    client_id: str = "",
    client_secret: str = "",
    read_line: Callable[[str], str] = input,
) -> None:
    """Sign in by copy and paste, so no network path between the browser and the worker is needed.

    You open the printed link anywhere, approve, and land on a localhost page that fails to load. That page's
    address holds a one-time code; pasting it back here finishes the sign-in.
    """
    from google_auth_oauthlib.flow import Flow

    if client_secret_file.exists():
        flow = Flow.from_client_secrets_file(str(client_secret_file), SCOPES)
    elif client_id and client_secret:
        flow = Flow.from_client_config(client_config(client_id, client_secret), SCOPES)
    else:
        raise NotSignedIn(
            f"No OAuth client: save its JSON file as {client_secret_file}, or set BUDGET_ROBOT_GOOGLE_CLIENT_ID and "
            "BUDGET_ROBOT_GOOGLE_CLIENT_SECRET in .env (see README, Google setup)."
        )
    flow.redirect_uri = f"http://localhost:{port}/"
    url, _ = flow.authorization_url(access_type="offline", prompt="consent")
    print("\n1. Open this link in any browser and approve:\n")
    print(url)
    print(
        "\n2. The browser then shows \"This site can't be reached\" (that's expected)."
        "\n3. Copy the whole address from its address bar (it starts with http://localhost) and paste it here.\n"
    )
    code = code_from_pasted(read_line("Address: "))
    flow.fetch_token(code=code)
    _write_private(token_file, flow.credentials.to_json())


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
