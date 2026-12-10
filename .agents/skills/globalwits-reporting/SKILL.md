---
name: globalwits-reporting
description: >-
  Generate recurring formatted Excel (.xlsx) trade intelligence reports from
  GlobalWits GTIS6.0 (g4.globalwits.cn) using the local globalwits MCP server.
  Use whenever the user asks for GlobalWits trade reports, HS code analysis,
  buyer/supplier profiles, or converting a GTIS6.0 export into an executive workbook.
---

# GlobalWits GTIS6.0 Reporting Workflow

## Prerequisites
- The local `globalwits` MCP server must be connected.
- A saved GlobalWits session at `.state/storage_state.json` (created by signing in once).

## Standard Procedure

1. **Verify the session first**
   - Call `globalwits_auth_status()`. Report runs sign in again by themselves when the session has
     expired and a login is saved (`sign_in.auto_login` is true), so an expired session is only a
     blocker when auto sign-in is off.
   - If it is off, or a tool returns `SESSION_EXPIRED` / `RATE_LIMITED_UNLOCK_REQUIRED`, call
     `globalwits_start_login()` and poll `globalwits_job_status(job_id)` every ~15s. With a saved
     login it signs in headlessly; if GlobalWits asks for its verification slider, a Chromium window
     opens with the login filled in and the user must finish that step. Tell them so.
   - To turn on auto sign-in, point the user to **Sign-in settings** in the Report Studio. Never ask
     for, repeat or store their password yourself, and never try to solve verification or CAPTCHA steps.

2. **Pick a template or build an ad-hoc query**
   - `globalwits_list_templates()` lists the recurring reports in `configs/reports/`.
   - `globalwits_list_hs_catalog()` and `globalwits_list_country_groups()` show valid
     HS categories and country groups (e.g. `sea`, `eu_timber`, `logs_origins`).

3. **Run it as a background job (default)**
   - Call `globalwits_start_report(...)` with either `template_name="<name>"` or filters
     (`hs_codes`, `buyer`, `supplier`, `origin_group`, `destination_group`, `date_window`,
     `split_by`, ...). It returns a `job_id` immediately.
   - Poll `globalwits_job_status(job_id)` every 15-20s and relay the `progress` text briefly.
     Jobs run one at a time; a `queued` job is waiting for an earlier one.
   - A template with `split_by` runs one GTIS6.0 query per country, which can take several
     minutes. To keep it short and avoid rate limits, override `destination_countries`
     (or `origin_countries`) with the one country the user cares about.
   - `globalwits_cancel_job(job_id)` stops a run the user no longer wants.
   - Only use the blocking `globalwits_generate_report(...)` for quick work, such as a
     `local_export_path` the user already downloaded. Anything that queries the portal may
     exceed the request timeout.

4. **Present the result**
   - From the finished job's `result` (`summary` or `summaries`), give a concise executive
     summary: shipments, total USD value, weight, unique purchasers/suppliers, date range.
   - Lead with the derived insights: `ai_brief` (LLM-written, when a key is set) and `insights`
     (computed findings: momentum, new and lapsed purchasers, concentration, single-supplier
     dependence, price outliers, top lanes, data-quality caveats). Keep the caveats; for example,
     a "hit the row limit" finding means the totals are incomplete.
   - Include a clickable `file://` link to each generated `.xlsx`. Its "AI Insights" sheet holds
     every finding plus supporting tables.

4b. **Write the AI brief yourself when it is pending (no API key is needed)**
   - If a result contains `ai_brief_request` (or a summary has `ai_status: "pending_agent"`), the
     brief is your job: for each entry in `ai_brief_request.pending` (or from
     `globalwits_get_brief_request(report_path)`), write it from that entry's `facts` only, following
     `instructions`, then call `globalwits_save_ai_brief(report_path, slice_label, summary,
     opportunities, risks, actions)`. The workbook is regenerated with your brief.
   - Never invent figures or company names that are not in the facts. Keep the data-quality and
     row-limit caveats. If saving returns `FILE_LOCKED`, ask the user to close the file in Excel.

5. **Templates**
   - `globalwits_delete_templates(names=[...])` or `(delete_all=True)` moves templates to
     `configs/reports/.trash/`; confirm with the user before `delete_all`.
   - `globalwits_restore_templates(batch_id)` undoes it (latest batch by default).

## Report Studio panel
`globalwits_open_studio()` opens the interactive Report Studio in the Antigravity side pane,
where the user can edit templates, run reports, preview sheets and open workbooks in Excel.
Suggest it when the user wants to tweak filters themselves.
