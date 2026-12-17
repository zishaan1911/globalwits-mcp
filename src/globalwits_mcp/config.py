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
        default=False,
        description="Run report searches without a window. Off: reports show their window, so unlock prompts "
        "can be completed and extensions are available (login is always headed)",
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
        description="Minimum seconds between the starts of two portal requests, to avoid GTIS6.0 code=50020 rate "
        "limits. Lower is faster but makes the portal more likely to ask for a manual unlock",
    )

    unlock_wait_s: int = Field(
        default=1800,
        description="Seconds to wait, beeping, for someone to complete GTIS6.0's unlock prompt in a visible window",
    )

    # --- Email (Gmail SMTP) for scheduled reports ---------------------------------------------
    smtp_host: str = Field(default="smtp.gmail.com", description="SMTP server")
    smtp_port: int = Field(default=587, description="SMTP port (587 = STARTTLS, 465 = SSL)")
    smtp_user: str | None = Field(default=None, description="Gmail address that sends the reports")
    smtp_password: str | None = Field(
        default=None, description="Gmail app password (myaccount.google.com/apppasswords), not the account password"
    )
    mail_from_name: str = Field(default="GlobalWits Reports", description="Sender name shown in the inbox")
    max_attachment_mb: float = Field(default=20.0, description="Larger workbooks are linked, not attached")

    # --- Email-to-Report inbox listener (IMAP) & scheduler daemon -----------------------------
    imap_host: str = Field(default="imap.gmail.com", description="IMAP server for incoming report request emails")
    imap_port: int = Field(default=993, description="IMAP SSL port")
    imap_folder: str = Field(default="INBOX", description="Mailbox folder to poll for report requests")
    inbox_poll_s: float = Field(default=60.0, description="Seconds between inbox checks")
    inbox_allowed_senders: str = Field(
        default="",
        description="Comma-separated allowed sender emails or @domains (e.g. '@apptimber.com'). Empty = only smtp_user.",
    )
    inbox_subject_prefix: str = Field(
        default="",
        description="Optional case-insensitive subject prefix filter (empty = accept any natural-language email from allowed senders)",
    )
    advisor_subject_prefixes: str = Field(
        default="Globalwits: Ask, Globalwits: Advisor, Globalwits: Chat, Ask:, Advisor:",
        description="Comma-separated subject prefixes that route to the AI Trade Decision Advisor chatbot",
    )
    session_check_hours: float = Field(
        default=12.0,
        description="Hours between proactive GTIS6.0 session health checks in globalwits-mail",
    )

    review_emails: bool = Field(
        default=True,
        description="Before an email with a workbook goes out, have the AI (agy first) check its text against the "
        "workbook and send a corrected version when it finds mistakes",
    )

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_user and self.smtp_password)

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
    def extension_profile_dir(self) -> Path:
        """Browser profile of the visible windows; keeps the extensions installed in them."""
        return self.state_dir / "extension_profile"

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
