# GlobalWits MCP — System Architecture

## Overview
Local Python FastMCP server, Playwright GTIS6.0 exporter, Excel reporting engine, industrial MCP App Studio UI, and natural-language IMAP Email-to-Report + scheduler daemon.

## Core Modules

| Module | Responsibility |
|---|---|
| `src/globalwits_mcp/server.py` | FastMCP stdio server exposing agent tools and `APP_ONLY_META` Studio UI tools (templates, reports, preview, email, delete, schedules, contacts, credentials). |
| `src/globalwits_mcp/scraper/client.py` | Fetches every shipment for a query: HS batches of 10, month-by-month pieces for large results, retries, progress with time left, and pieces saved for resuming (`limit: int \| None = None`). |
| `src/globalwits_mcp/scraper/search_page.py` | Drives the Trade Search page: sets filters on the form components and checks them against the request sent, reads result pages, and uses native Export only when its row count matches the total. Its docstring lists the portal quirks. |
| `src/globalwits_mcp/reporting/trade_store.py` | Always-on month-by-month shipment cache under `.state/trade_store/<query_key>/<YYYY-MM>.json`. Fetches pending months in one query and marks months final 60 days after month-end. `unfinished/` holds the pieces of a stopped run (10 days). Months saved before format version 2 are ignored. |
| `src/globalwits_mcp/reporting/templates.py` | YAML template schema (`configs/reports/*.yaml`) with `limit=None`, `reuse_saved_data=True`, and default `recipients`, `cc`, `split_recipients`. |
| `src/globalwits_mcp/reporting/excel_builder.py` & `price_sheets.py` | Formatted `.xlsx` workbooks with 6 current views (`Summary`, `By Customer`, `By Supplier`, `Price Guide`, `Monthly`, `Shipments`) + `AI Insights`. |
| `src/globalwits_mcp/contacts.py` | Persistent Address Book / recipient preset store (`.state/contacts.json`) shared by Studio UI. |
| `src/globalwits_mcp/mailer.py` | Gmail SMTP delivery with `To`, `CC`, `In-Reply-To` / `References` threading, `Auto-Submitted` loop protection, per-country split batches (`send_report_result`), and single-file email (`compose_single_file_email`). |
| `src/globalwits_mcp/schedules.py` | Recurring schedule store (`.state/schedules.json`) and background `scheduler_loop()`. |
| `src/globalwits_mcp/inbox.py` | `globalwits-mail` daemon combining IMAP natural-language Email-to-Report (`ai_parse_email_request` via `llm_json`, multi-turn `.state/inbox_threads.json` memory, `run` / `manage` / `clarify` / `help` / `ignore` actions, immediate acknowledgement reply) with `schedules.scheduler_loop()`. |
| `ui/src/main.ts` & `ui/src/styles.css` | Industrial MCP App Studio built via Vite single-file plugin to `src/globalwits_mcp/ui/dist/index.html`. Tabs: Report Studio (with inline HS catalog picker & Email Delivery), Reports (Open/Preview/Email/Folder/Delete), Schedules, Address Book. |

## State & Config Files
- `configs/reports/*.yaml` — Saved report templates
- `.state/storage_state.json` — GTIS6.0 Playwright session cookies
- `.state/trade_store/<key>/<YYYY-MM>.json` — Monthly shipment cache
- `.state/species_cache.json` — Cached AI species classifications
- `.state/contacts.json` — Address Book recipient presets
- `.state/schedules.json` — Recurring report schedules
- `.state/inbox_threads.json` — Email thread memory (clarification Q&A + `last_report` parameters)
- `.state/mail.log` — `globalwits-mail` daemon log
