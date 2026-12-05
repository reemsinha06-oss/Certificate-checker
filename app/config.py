"""Configuration, read once from environment variables (see .env.example)."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", "./data")).resolve())
    admin_username: str = os.getenv("ADMIN_USERNAME", "admin")
    admin_password: str = os.getenv("ADMIN_PASSWORD", "admin123")
    demo_users: bool = _bool("DEMO_USERS", True)
    token_hours: int = int(os.getenv("TOKEN_HOURS", "12"))
    max_upload_mb: int = int(os.getenv("MAX_UPLOAD_MB", "15"))
    workers: int = int(os.getenv("WORKERS", "2"))
    llm_provider: str = os.getenv("LLM_PROVIDER", "none").lower()        # none | anthropic | openai
    llm_api_key: str = os.getenv("LLM_API_KEY", "")
    llm_model: str = os.getenv("LLM_MODEL", "claude-haiku-5-5")
    llm_base_url: str = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1")
    cors_origins: list[str] = field(default_factory=lambda: [
        o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()])
    # --- running on the public internet (scripts/go_live.sh sets these) ---
    access_code: str = os.getenv("ACCESS_CODE", "").strip()      # demo accounts only shown with ?code=...
    demo_password: str = os.getenv("DEMO_PASSWORD", "").strip()  # replaces the documented demo passwords
    privacy_default: bool = _bool("PRIVACY_DEFAULT", False)      # Privacy mode starts switched on

    @property
    def secret_key(self) -> bytes:
        """SECRET_KEY from the environment, else a random key persisted in the data folder."""
        env = os.getenv("SECRET_KEY")
        if env:
            return env.encode()
        path = self.data_dir / "secret.key"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(secrets.token_hex(32))
        return path.read_text().strip().encode()

    def path(self, *parts: str) -> Path:
        p = self.data_dir.joinpath(*parts)
        p.mkdir(parents=True, exist_ok=True)
        return p


settings = Settings()
