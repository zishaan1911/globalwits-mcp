# GlobalWits GTIS6.0 Local MCP Server & Excel Reporting

Local Python **FastMCP** server, Playwright scraper/exporter, and **openpyxl** Excel report builder for **GlobalWits GTIS6.0** (`https://g4.globalwits.cn/tradesearch/index`).

## Install (Antigravity)

### Windows

You need [Python 3.11+](https://www.python.org/downloads/) and [Git](https://git-scm.com/download/win).
Open PowerShell and run:

```powershell
irm https://raw.githubusercontent.com/zishaan1911/globalwits-mcp/main/install.ps1 | iex
```

This clones the project into `%USERPROFILE%\globalwits-mcp`, creates a virtual environment, installs
the dependencies and Playwright Chromium, registers the `globalwits` MCP server in
`~/.gemini/config/mcp_config.json` (other servers are kept, a `.bak` copy is saved), and installs
the `globalwits-reporting` skill. Restart Antigravity afterwards. Run the same command again to update.

Already cloned the repo? Run `powershell -ExecutionPolicy Bypass -File .\install.ps1` from its folder.
To install somewhere else, set `$env:GLOBALWITS_INSTALL_DIR` before running the one-liner.

You need your own GlobalWits GTIS6.0 account.

### Linux and macOS

You need Python 3.11+ and Git (on Debian/Ubuntu: `sudo apt install python3 python3-venv git`). Run:

```bash
curl -fsSL https://raw.githubusercontent.com/zishaan1911/globalwits-mcp/main/install.sh | bash
```

It does the same as the Windows installer, into `~/globalwits-mcp`. On Linux it also installs the
system libraries Chromium needs, which asks for your `sudo` password. From a cloned repo, run `bash install.sh`.

Notes for Linux:
- **Saved login** ("Sign-in settings" in the Report Studio) uses the system keyring (GNOME Keyring or
  KWallet). If the keyring is locked, Ubuntu shows its own prompt asking only for a password: enter your
  computer login password there (not your GlobalWits one), then click Save again.
- **Or use `.env` instead of the keyring**, for example on a server. `.env` is a hidden file in the
  project folder (`ls -a`, or Ctrl+H in Files). Create it if it isn't there, then restart Antigravity:
  ```bash
  cd ~/globalwits-mcp && cp -n .env.example .env && chmod 600 .env
  # edit .env: uncomment and fill in GLOBALWITS_USERNAME= and GLOBALWITS_PASSWORD=
  ```
- **Verification slider:** when GlobalWits asks for it, a visible browser window opens for you to finish,
  so that step needs a desktop session.
- Commands in this README are written for Windows: use `.venv/bin/python` instead of `.\.venv\Scripts\python`.

## Quick Start

### 1. Sign in

**Automatic (recommended):** open the Report Studio, click **Sign-in settings**, and save your
GlobalWits login. It is stored in your system credential store (Windows Credential Manager, macOS Keychain or the Linux keyring), and reports sign in again by
themselves whenever the session expires. You can use `GLOBALWITS_USERNAME` / `GLOBALWITS_PASSWORD`
in `.env` instead (see `.env.example`). If GlobalWits asks for its verification slider, a browser
window opens with the login filled in for you to finish; that step is never automated.

**Manual, one-off (headed browser):**
Opens Chromium to `https://g4.globalwits.cn/tradesearch/index` so you can sign in manually (including any 2FA/CAPTCHA) and save your local session to `.state/storage_state.json`:

```powershell
.\.venv\Scripts\python -m globalwits_mcp.scraper.auth login
```

Verify session health anytime:

```powershell
.\.venv\Scripts\python -m globalwits_mcp.scraper.auth status
```

### 2. Inspect GTIS6.0 selectors & XHR endpoints (one-time)
Run one sample search (**Condition Setting** → **Export**) while the inspector records the exact XHR endpoints and DOM controls to `.state/discovered_endpoints.json`:

```powershell
.\.venv\Scripts\python -m globalwits_mcp.scraper.inspector
```

### 3. Configure Recurring Reports
Add or edit YAML templates in `configs/reports/*.yaml` (see `configs/reports/example_hs_report.yaml`).

### 4. Use via Antigravity MCP
`install.ps1` registers the `globalwits` MCP server in `~/.gemini/config/mcp_config.json` and installs the skill `.agents/skills/globalwits-reporting/SKILL.md` to `~/.gemini/config/skills/`.

Exposed MCP tools:
- `globalwits_open_studio`: opens the Report Studio panel
- `globalwits_auth_status`, `globalwits_start_login`: check the session, or sign in again (automatically if a login is saved)
- `globalwits_start_report`, `globalwits_job_status`, `globalwits_list_jobs`, `globalwits_cancel_job`: background report runs (one at a time)
- `globalwits_generate_report`: blocking run, for quick jobs such as a local export file
- `globalwits_search_shipments`, `globalwits_company_profile`
- `globalwits_list_templates`, `globalwits_delete_templates`, `globalwits_restore_templates`
- `globalwits_list_reports`, `globalwits_list_hs_catalog`, `globalwits_list_country_groups`

### AI insights in reports
Every workbook gets an **AI Insights** sheet (turn it off per report or template with `ai_insights`).
It always includes findings computed from the data: momentum, new and lapsed purchasers,
concentration, single-supplier dependence, price outliers, top lanes and data-quality caveats.
The written brief (summary, opportunities, risks, actions) needs **no API key**. It uses
Antigravity's own model:
1. if Antigravity offers MCP sampling, the server asks Antigravity's model directly while the report runs;
2. otherwise the report is saved with the brief marked pending, and the Antigravity agent writes it
   (click **Write AI brief with Antigravity** in the Studio, or ask the agent). It calls
   `globalwits_get_brief_request` and `globalwits_save_ai_brief`, and the workbook is regenerated with the brief.

An API key (`GEMINI_API_KEY` / `OPENAI_API_KEY` in `.env`) is only an optional fallback, for
unattended runs where no agent is involved.

### Rebuilding the Report Studio UI
After editing `ui/src/*`, rebuild the bundled panel, then restart the MCP server in Antigravity:

```powershell
cd ui; npm install; npm run build
```

### If you move this folder
The venv and `~/.gemini/config/mcp_config.json` store absolute paths. After moving the project,
delete `.venv` and run `.\install.ps1` again.

## Tests

```powershell
.\.venv\Scripts\pytest -v
```
