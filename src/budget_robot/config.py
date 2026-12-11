"""Settings, read from environment variables (the Compose service loads them from .env)."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BUDGET_ROBOT_", env_file=".env", extra="ignore")

    data_dir: Path = Path("/data")
    drive_folder_name: str = "Budget Robot"
    drive_folder_id: str = ""  # optional: use this folder instead of finding one by name in My Drive
    sheet_id: str = ""  # optional: `init` creates the Sheet and remembers its id in state/ids.json
    poll_minutes: float = 5.0
    auth_port: int = 8765
    # The OAuth client, if you'd rather not save its JSON file: copy these from the client's page in Google Cloud.
    google_client_id: str = ""
    google_client_secret: str = ""
    log_level: str = "INFO"

    # Your LLM server: any OpenAI-compatible endpoint, e.g. http://your-llm-server:8080/v1. Empty = rules only.
    llm_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""  # the model that categorizes; empty = the server's default
    llm_timeout_seconds: float = 120.0
    llm_max_tokens: int = 4000  # room for thinking models to reason before answering
    llm_confidence: float = 0.75  # below this, the model's category isn't applied and the merchant is researched
    llm_per_poll: int = 200  # merchants asked about per poll, so a big backfill is spread over a few polls

    # PDFs (statements, bills, pay stubs) are read by the LLM too. Long answers, so more room and time.
    llm_pdf_model: str = ""  # empty = llm_model
    llm_retry_model: str = ""  # a stronger model to ask again when an answer fails its check; empty = the same one
    llm_pdf_max_tokens: int = 16000
    llm_pdf_timeout_seconds: float = 600.0
    pdf_chunk_chars: int = 12000  # a long statement is read this many characters of text at a time

    # Web research for merchants the model can't place: a self-hosted SearxNG. Empty = no research.
    searxng_url: str = ""  # e.g. http://searxng:8080 (the Compose service of that name)
    research_per_poll: int = 20

    @property
    def secrets_dir(self) -> Path:
        return self.data_dir / "secrets"

    @property
    def state_dir(self) -> Path:
        return self.data_dir / "state"

    @property
    def client_secret_file(self) -> Path:
        return self.secrets_dir / "client_secret.json"

    @property
    def token_file(self) -> Path:
        return self.secrets_dir / "token.json"

    @property
    def heartbeat_file(self) -> Path:
        return self.state_dir / "heartbeat"

    @property
    def ids_file(self) -> Path:
        return self.state_dir / "ids.json"

    def load_ids(self) -> dict[str, str]:
        try:
            return dict(json.loads(self.ids_file.read_text()))
        except (FileNotFoundError, ValueError):
            return {}

    def save_ids(self, ids: dict[str, str]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.ids_file.write_text(json.dumps(ids, indent=2, sort_keys=True))
