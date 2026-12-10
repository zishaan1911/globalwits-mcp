"""Configuration settings for GlobalWits GTIS6.0 MCP server."""

from __future__ import annotations

import sys
from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_root() -> Path:
    """Resolve the repository root relative to this module."""
    return Path(__file__).resolve().parents[2]


ENV_FILE = _default_root() / ".env"

# The command that signs in manually, as typed in a terminal opened in the project folder.
LOGIN_COMMAND = (
    ".\\.venv\\Scripts\\python -m globalwits_mcp.scraper.auth login"
    if sys.platform == "win32"
    else ".venv/bin/python -m globalwits_mcp.scraper.auth login"
)

# Make keys in the project's .env (GEMINI_API_KEY, OPENAI_API_KEY, ...) visible to os.getenv as well,
# whatever directory the MCP host launches the server from. Real environment variables win.
load_dotenv(ENV_FILE, override=False)


class GlobalWitsSettings(BaseSettings):
    """Runtime settings loaded from environment variables or defaults."""

    model_config = SettingsConfigDict(
        env_prefix="GLOBALWITS_",
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    auto_login: bool = Field(
        default=True,
        description="Sign in automatically when the session expires and credentials are configured "
        "(GLOBALWITS_USERNAME / GLOBALWITS_PASSWORD in .env, or saved from the Report Studio)",
    )

    @property
    def has_credentials(self) -> bool:
        from globalwits_mcp.credentials import get_credentials

        return get_credentials() is not None

    base_url: str = Field(
        default="https://g4.globalwits.cn",
        description="GlobalWits GTIS6.0 portal base URL",
    )
    trade_search_path: str = Field(
        default="/tradesearch/index",
        description="Path to the Trade Search page",
    )
    project_root: Path = Field(
        default_factory=_default_root,
        description="Root workspace directory for configs, state, downloads, and reports",
    )
    headless: bool = Field(
        default=True,
        description="Run Playwright headless for scraping queries (login is always headed)",
    )
    timeout_ms: int = Field(
        default=45_000,
        description="Default Playwright action/navigation timeout in milliseconds",
    )
    export_timeout_ms: int = Field(
        default=120_000,
        description="Timeout in milliseconds when waiting for GTIS6.0 Export download",
    )
    rate_limit_delay_s: float = Field(
        default=3.5,
        description="Polite delay between portal pagination/batch requests in seconds to avoid GTIS6.0 code=50020 rate limits",
    )

    @property
    def trade_search_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/{self.trade_search_path.lstrip('/')}"

    @property
    def state_dir(self) -> Path:
        path = self.project_root / ".state"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def storage_state_path(self) -> Path:
        return self.state_dir / "storage_state.json"

    @property
    def site_map_path(self) -> Path:
        return self.state_dir / "discovered_endpoints.json"

    @property
    def downloads_dir(self) -> Path:
        path = self.project_root / "downloads"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def reports_dir(self) -> Path:
        path = self.project_root / "reports"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def report_configs_dir(self) -> Path:
        path = self.project_root / "configs" / "reports"
        path.mkdir(parents=True, exist_ok=True)
        return path


def get_settings() -> GlobalWitsSettings:
    """Return a freshly loaded settings instance."""
    return GlobalWitsSettings()
