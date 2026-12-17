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

**Browser extensions:** visible GlobalWits windows are separate from your everyday Chrome, so they do not
have its extensions. Add the ones you want once; they stay installed (in `.state/extension_profile`):

```powershell
.\.venv\Scripts\python -m globalwits_mcp.scraper.auth extensions
```

Close that window when you are done. Only one visible window at a time can use the extensions; a second one
opens without them. Background (headless) runs never load extensions.

### 2. Inspect GTIS6.0 selectors & XHR endpoints (one-time)
Run one sample search (**Condition Setting** → **Export**) while the inspector records the exact XHR endpoints and DOM controls to `.state/discovered_endpoints.json`:

```powershell
.\.venv\Scripts\python -m globalwits_mcp.scraper.inspector
```

### 3. Configure Recurring Reports
Add or edit YAML templates in `configs/reports/*.yaml` (see `configs/reports/example_hs_report.yaml`).

The three monthly reports for APP Timber:

| Template | HS codes | From | To |
|---|---|---|---|
| `logs_sawn_veneer_to_sea` | 4403, 4407, 4408 | any origin | ID, MY, TH, VN (one workbook each) |
| `sea_export_to_eu` | 4409, 4410, 4411, 4418 | CN, ID, MY, SG, TH, VN | Europe and Canada |
| `sea_export_to_americas` | 4409, 4410, 4411, 4418 | CN, ID, MY, SG, TH, VN | the Americas |

Each covers the previous 12 whole months (`date_window: previous_12_months`; `previous_6_months`
also exists). 4-digit codes are expanded to the 6- and 8-digit codes GlobalWits uses.

**Automatic monthly caching & complete data fetching.** Reports read **every matching row**. Each search is checked against the filters GlobalWits actually received, and the number of rows against its own total. Results are read from the result pages (30 rows each, roughly 7 rows a second); GlobalWits' own Export is used only when it is sure to be complete, because it needs HS codes of 7+ digits, stops at 1,000 rows, has a limited allowance (Export → Export Times on the portal) and leaves out some sources, such as Malaysian exports.

**If a run stops** (an error, a locked session, a cancelled job), the parts already read are kept for 10 days: run the same report again and it continues from there. If GTIS6.0 shows its unlock prompt in a visible window, the PC beeps until you complete it (up to 30 minutes, `GLOBALWITS_UNLOCK_WAIT_S`), and reading continues from the same page. Reports requested by email go first: a long run pauses for them.

**Speed.** The first run of a large report is the slow one (a 57,000-row year takes about two hours); later runs fetch only the recent months. Fewer countries or HS codes make it faster. `GLOBALWITS_RATE_LIMIT_DELAY_S` in `.env` (default 3.5) is the minimum time between two requests; lowering it makes GlobalWits more likely to ask for an unlock.

**Saved months.** Months are cached in `.state/trade_store/`. Past months are marked final once fetched at least 60 days after month-end and reused on subsequent runs so only recent/open months hit GTIS6.0. Delete a folder under `.state/trade_store/` to force a fresh fetch for those filters.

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

### What a report contains
Workbooks use the APP Timber colours. Each product family (sawn timber, veneer, logs, panels,
other) gets its own sheets, because products are never added together:

| Sheet | What it answers |
|---|---|
| **Summary** | Shipments, value, customers and suppliers; each product with its species, value, share and volume; top 10 customers and suppliers |
| **By Customer** | Customers A–Z, each with its totals (volume, value), then one row per specification (species, origin, grade, thickness, form) and supplier with its price. Collapsible like a pivot (1 / 2 above the row numbers), with drop-downs on the text columns |
| **By Supplier** | The same, grouped by supplier |
| **Price Guide** | What the market paid per specification: shipments, volume, value, average, lowest and highest price |
| **Monthly** | Value by customer and month, then price by specification and month (only when the data spans two or more months) |
| **Shipments** | Every shipment with the computed columns, filterable |

With more than one product family the sheets are named per family ("Sawn - By Customer",
"Veneer - Price Guide" ...). Spec columns that are empty for the whole sheet are left out.

Prices are shown only on comparable rows: one species, origin, grade, thickness and form.
Customer, supplier and species rows carry totals only, since an average across different specs
means nothing. Logs, sawn timber and panels are priced per m³; veneer and other products per
declared unit (m², piece, ton ...). The Summary's total volume counts solid wood only.

Volume comes from the declared quantity when it is in m³, else the m³ written in the description
(Indonesian decimal commas such as `27, 9530 M3` are handled), else piece size × count (or m² ×
thickness), else it is estimated from the net weight with a typical density for the species. The
Shipments sheet's "Volume from" column says which; prices that rely on an estimate are in grey
italics, and a price outside 50–50,000 USD/m³ is flagged instead of shown. Grade, thickness and
form are read from the customs description and stay blank when it does not state them. Generic oak
from a European origin is reported as European Oak.

Customers and suppliers are listed A–Z under one name each, with legal forms (PT, CV, GmbH, Ltd,
A/S, S.A. de C.V. ...) dropped. Spellings are merged: legal forms, punctuation and spacing are
ignored ("PT. APP TIMBER", "APP TIMBER" and "AP/P TIMBER" are one company), German spellings match
(HÄBERLEIN, HAEBERLEIN), "C/O <agent>" and "<forwarder> AS NVOCC FOR <company>" count as the
company itself, and near-identical names (small typos) are joined. The Shipments sheet keeps each
name as recorded. For anything else, list the spellings in `configs/company_aliases.yaml` (that
file can also keep two similar-looking companies apart).

The earlier layout (`executive_summary`, `purchaser_supplier`, `purchaser_species`,
`supplier_purchaser`, `monthly_trend`, `geography_ports`, `raw_data`) can still be chosen per
template in `output_views`; a template listing exactly the old default set gets the new layout.

### AI insights in reports
Every workbook also gets an **AI Insights** sheet (turn it off per report or template with `ai_insights`).
It always includes findings computed from the data: momentum, new and lapsed purchasers,
concentration, single-supplier dependence, price outliers, top lanes and data-quality caveats.
Every AI request (species classification and the written brief: summary, opportunities, risks,
actions) goes through the **Antigravity CLI** (`agy`) first, signed in with your Antigravity
account. No API key is needed, and it works in scheduled runs too. Install it and sign in once
(`agy login`); the server finds it on the PATH or in its default install folder. Settings in `.env`:
`GLOBALWITS_AGY_PATH` (where it is, if not found), `GLOBALWITS_AGY_MODEL` (a model from `agy models`;
default is the CLI's own) and `GLOBALWITS_USE_AGY=false` (to skip it).

The prompts include text from customs records, so `agy` runs headless, where every tool (commands,
files, browser) is refused, in an empty folder (`.state/agy_workspace`), and is told to answer from
the prompt alone. Each request takes a few seconds; species batches run three at a time.

If `agy` is missing or fails, the request goes to the next option:
1. Antigravity's own model through MCP sampling, when the report runs from Antigravity and it offers that;
2. an API key (`GEMINI_API_KEY` / `OPENAI_API_KEY` in `.env`), if set;
3. for the brief only: it is marked pending and the Antigravity agent writes it (click **Write AI
   brief with Antigravity** in the Studio, or ask the agent). It calls `globalwits_get_brief_request`
   and `globalwits_save_ai_brief`, and the workbook is regenerated with the brief. Species then come
   from keywords and HS codes.

### GlobalWits popups during a run
Notices, announcements and promo windows that GlobalWits shows on top of Trade Search are closed
automatically, so they no longer stall a report. Confirmations are cancelled rather than accepted,
and verification, slider and unlock prompts are never touched: those are still yours to finish. Each
closed popup is listed in the job's progress, and a screenshot is kept in `.state/popups/` (the last
30). If a popup still gets in the way, send one of those screenshots so it can be handled too.

## Natural-language Email-to-Report & Scheduled Reports (`globalwits-mail`)

`globalwits-mail` is a lightweight background daemon that runs **both** the recurring report scheduler (daily, weekly, monthly, quarterly, yearly) and a **natural-language IMAP Email-to-Report bot**. No public web server, Tailscale Funnel, open ports, or login passwords are needed.

**1. Set up Gmail (SMTP + IMAP).** Turn on 2-Step Verification for the mailbox, create an [app password](https://myaccount.google.com/apppasswords), and add it to `.env` along with your allowed senders:

```ini
GLOBALWITS_SMTP_USER=reports@yourcompany.com
GLOBALWITS_SMTP_PASSWORD=abcd efgh ijkl mnop
GLOBALWITS_INBOX_ALLOWED_SENDERS=@yourcompany.com
```

Verify email delivery with:
```powershell
.\.venv\Scripts\python -m globalwits_mcp.inbox test-email
```

**2. Start the bot + scheduler (or install login autostart):**

```powershell
# Run in foreground:
.\.venv\Scripts\python -m globalwits_mcp.inbox run

# Or start automatically on Windows login / Linux systemd:
.\.venv\Scripts\python -m globalwits_mcp.inbox autostart on
```

**3. Request reports, dossiers, or AI commercial advice by email (zero formatting required):**
- **Reports (`Globalwits: Report ...` or plain English):**
  - *"Send me the last 6 months of Indonesian MDF exports to Syria"*
  - *"Run EU Sawn Timber to SEA for Malaysia only, previous quarter, and cc director@company.com"*
- **Company 360° Dossiers (`Globalwits: Profile ...`):**
  - *"Profile PT Sumatera Prima Fibreboard"* → 5-sheet dossier (`Executive Dossier` + AI brief, `Partner Roster`, `Specs & Pricing`, `Monthly Trend`, `Shipments`).
- **AI Trade Decision Advisor (`Globalwits: Ask ...` / `Globalwits: Advisor ...`):**
  - *"Globalwits: Ask should we shift European Oak sourcing from Germany to Poland based on the last 12 months?"*
  - Pulls live/cached GTIS6.0 data across up to 4 slices, attaches a custom Excel workbook (`Decision Memo` + AI-designed comparison tables + `Underlying Data`), and writes a balanced commercial recommendation (Direct Answer, Key Findings, Risks & Trade-Offs, Next Steps). Reply in-thread for multi-turn follow-ups.
- **Manage schedules & Address Book by email:**
  - Reply to any finished report with *"save this template, and schedule monthly"*, or email *"list my schedules"*, *"pause Syria MDF schedule"*, *"add john@company.com to SEA Sales"*.
- **Proactive session watchdog:** Automatically checks GTIS6.0 session health every 12 hours (`GLOBALWITS_SESSION_CHECK_HOURS`) and emails you early if re-authentication is needed before a scheduled run fails.

**Managing templates, schedules & Address Book in Report Studio:**
- Open the **Report Studio** panel in Antigravity (`globalwits_open_studio`) to manage:
  - **Report Studio**: Build ad-hoc reports or templates with inline **Browse HS Catalog**, default `Send To` / `CC` / per-country `Split` delivery, and one-click Address Book preset insertion.
  - **Reports**: Open, Preview, **Email** (with `To`, `CC`, note & presets), open folder, or **Delete** workbooks.
  - **Schedules**: Create, edit, pause/resume, run now, or delete recurring schedules.
  - **Address Book**: Save reusable recipient groups (e.g., *SEA Sales*, *Management CC*) stored in `.state/contacts.json`.

**Security:**
- Only senders matching `GLOBALWITS_INBOX_ALLOWED_SENDERS` (exact address or `@domain.com`) are processed; if unset, only `GLOBALWITS_SMTP_USER` itself is allowed.
- Unrelated or unauthorized emails are left unread; `Auto-Submitted` and bot-authored replies are ignored to prevent loops.
- The mail daemon and Antigravity share a portal lock so runs take turns safely on GTIS6.0.

## Maintenance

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
