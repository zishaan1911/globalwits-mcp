import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import "./styles.css";

// ---------------------------------------------------------------------------
// Types mirrored from the Python server payloads
// ---------------------------------------------------------------------------

interface AuthStatus {
  authenticated: boolean;
  storage_state_exists: boolean;
  portal_url: string;
  message: string;
  auto_login_configured?: boolean;
}

interface SignInInfo {
  auto_login: boolean;
  source: "env" | "credential_store" | null;
  username: string | null;
}

interface TrashBatch {
  batch_id: string;
  templates: string[];
}

interface ReportTemplate {
  name: string;
  title: string;
  description: string;
  date_window: string;
  start_date?: string | null;
  end_date?: string | null;
  hs_code?: string | null;
  hs_codes?: string[];
  hs_category?: string | null;
  hs_expand_4digit?: boolean;
  hs_auto_expand_to_8?: boolean;
  buyer?: string | null;
  supplier?: string | null;
  origin_group?: string | null;
  origin_countries?: string[];
  destination_group?: string | null;
  destination_countries?: string[];
  split_by?: string;
  split_output_mode?: string;
  output_views?: string[];
  classify_species?: boolean;
  ai_insights?: boolean;
  limit?: number;
  top_n?: number;
}

interface CountryGroup {
  name: string;
  label: string;
  count: number;
  countries: string[];
}

interface HSCategorySummary {
  category: string;
  label: string;
  code_count: number;
  codes: string[];
}

interface ReportFileEntry {
  name: string;
  path: string;
  size_bytes: number;
  modified_utc: string;
}

interface ReportSummary {
  output_path: string;
  title: string;
  slice_label?: string;
  total_shipments: number;
  total_value_usd: number;
  total_weight_kg: number;
  unique_buyers: number;
  unique_suppliers: number;
  unique_species?: number;
  unique_hs_codes: number;
  date_range: string;
  sheets: string[];
  insights?: string[];
  ai_brief?: string[];
  ai_status?: string;
}

type Cell = string | number | null;

interface WorkbookPreview {
  path: string;
  sheets: Record<string, { headers: string[]; rows: Cell[][]; total_rows?: number }>;
}

type JobStatus = "queued" | "running" | "completed" | "failed" | "cancelled";

interface JobInfo {
  job_id: string;
  kind: "report" | "login";
  label: string;
  status: JobStatus;
  progress: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  error_code: string | null;
  action_required: string | null;
  result?: Record<string, unknown> | null;
  log?: { at: string; msg: string }[];
}

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

const ALL_OUTPUT_VIEWS: { id: string; label: string }[] = [
  { id: "summary", label: "Summary" },
  { id: "by_customer", label: "By Customer" },
  { id: "by_supplier", label: "By Supplier" },
  { id: "by_species", label: "Price Guide" },
  { id: "monthly", label: "Monthly" },
  { id: "shipments", label: "Shipments" },
  { id: "executive_summary", label: "Old: Executive Summary" },
  { id: "purchaser_supplier", label: "Old: Purchaser × Supplier" },
  { id: "purchaser_species", label: "Old: Purchaser × Species" },
  { id: "supplier_purchaser", label: "Old: Supplier × Purchaser" },
  { id: "monthly_trend", label: "Old: Monthly Trend" },
  { id: "geography_ports", label: "Old: Geography & Ports" },
  { id: "raw_data", label: "Old: Raw Data" },
];

const BLANK_TEMPLATE: ReportTemplate = {
  name: "",
  title: "New report",
  description: "",
  date_window: "last_6_months",
  hs_codes: [],
  split_by: "none",
  split_output_mode: "separate_files",
  classify_species: true,
  ai_insights: true,
  limit: 100,
  top_n: 25,
};

const DEFAULT_VIEWS = ["summary", "by_customer", "by_supplier", "by_species", "monthly", "shipments"];

const DATE_WINDOWS: { id: string; label: string }[] = [
  { id: "last_30_days", label: "Last 30 days" },
  { id: "last_90_days", label: "Last 90 days" },
  { id: "last_6_months", label: "Last 6 months" },
  { id: "last_12_months", label: "Last 12 months" },
  { id: "ytd", label: "Year to date" },
  { id: "last_7_days", label: "Last 7 days" },
  { id: "previous_month", label: "Previous calendar month" },
  { id: "previous_quarter", label: "Previous calendar quarter" },
  { id: "previous_year", label: "Previous calendar year" },
  { id: "previous_6_months", label: "Previous 6 whole months" },
  { id: "previous_12_months", label: "Previous 12 whole months" },
  { id: "custom", label: "Custom range" },
];

const APP_TIMBER_ORDER = [
  "logs_to_sea",
  "eu_sawn_timber_to_sea",
  "us_hardwood_sawn_to_sea",
  "sam_timber_to_sea",
  "eu_veneer_to_sea",
  "usa_veneer_to_sea",
  "sea_export_to_eu",
  "sea_export_to_americas",
];

/** Rows per query above this level tend to trigger GTIS6.0's code=50020 unlock prompt. */
const SAFE_ROW_LIMIT = 100;

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

interface FormState {
  name: string;
  title: string;
  description: string;
  date_window: string;
  start_date: string;
  end_date: string;
  hs_codes: string;
  hs_expand_4digit: boolean;
  hs_auto_expand_to_8: boolean;
  buyer: string;
  supplier: string;
  origin_group: string;
  origin_countries: string;
  destination_group: string;
  destination_countries: string;
  split_by: string;
  split_output_mode: string;
  scope: string;
  classify_species: boolean;
  ai_insights: boolean;
  show_browser: boolean;
  limit: number;
  top_n: number;
  output_views: string[];
}

interface Banner {
  kind: "ok" | "warn" | "error";
  text: string;
  action?: { label: string; action: string; value?: string };
}

interface AppState {
  activeTab: "studio" | "reports" | "catalog";
  connected: boolean;
  canMessage: boolean;
  canUpdateContext: boolean;
  auth: AuthStatus | null;
  templates: ReportTemplate[];
  countryGroups: CountryGroup[];
  hsCategories: HSCategorySummary[];
  reports: ReportFileEntry[];
  selectedTemplateName: string;
  form: FormState;
  job: JobInfo | null;
  jobLogOpen: boolean;
  saving: boolean;
  banner: Banner | null;
  signIn: SignInInfo | null;
  ai: { provider: string | null; model: string | null } | null;
  deletedBatches: TrashBatch[];
  settingsOpen: boolean;
  savingCreds: boolean;
  confirmDelete: "" | "selected" | "all";
  lastSummaries: ReportSummary[];
  preview: WorkbookPreview | null;
  previewSheet: string;
  previewFilter: string;
  previewLoading: boolean;
  reportsFilter: string;
  catalogSearch: string;
}

const state: AppState = {
  activeTab: "studio",
  connected: false,
  canMessage: false,
  canUpdateContext: false,
  auth: null,
  templates: [],
  countryGroups: [],
  hsCategories: [],
  reports: [],
  selectedTemplateName: "logs_to_sea",
  form: {
    name: "logs_to_sea",
    title: "Logs to SEA",
    description: "",
    date_window: "last_6_months",
    start_date: "",
    end_date: "",
    hs_codes: "4403",
    hs_expand_4digit: true,
    hs_auto_expand_to_8: true,
    buyer: "",
    supplier: "",
    origin_group: "logs_origins",
    origin_countries: "",
    destination_group: "sea",
    destination_countries: "",
    split_by: "destination_country",
    split_output_mode: "separate_files",
    scope: "INDONESIA",
    classify_species: true,
    ai_insights: true,
    show_browser: true,
    limit: SAFE_ROW_LIMIT,
    top_n: 25,
    output_views: [...DEFAULT_VIEWS],
  },
  job: null,
  jobLogOpen: false,
  saving: false,
  banner: null,
  signIn: null,
  ai: null,
  deletedBatches: [],
  settingsOpen: false,
  savingCreds: false,
  confirmDelete: "",
  lastSummaries: [],
  preview: null,
  previewSheet: "",
  previewFilter: "",
  previewLoading: false,
  reportsFilter: "",
  catalogSearch: "",
};

const app = new App({ name: "GlobalWits Report Studio", version: "0.2.0" }, {});

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function esc(val: unknown): string {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtUsd(n: number): string {
  const v = Number(n || 0);
  if (Math.abs(v) >= 1e6) return "$" + (v / 1e6).toLocaleString("en-US", { maximumFractionDigits: 2 }) + "M";
  return "$" + v.toLocaleString("en-US", { maximumFractionDigits: 0 });
}

function fmtNum(n: number): string {
  return Number(n || 0).toLocaleString("en-US", { maximumFractionDigits: 0 });
}

function fmtTonnes(kg: number): string {
  const t = Number(kg || 0) / 1000;
  return t.toLocaleString("en-US", { maximumFractionDigits: t < 10 ? 2 : 0 }) + " t";
}

function fmtBytes(b: number): string {
  if (b >= 1024 * 1024) return (b / 1024 / 1024).toFixed(1) + " MB";
  return Math.max(1, Math.round(b / 1024)) + " KB";
}

function fmtLocalTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function fmtDuration(sec: number): string {
  const s = Math.max(0, Math.round(sec));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

function titleCase(s: string): string {
  return s.toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());
}

function splitList(raw: string, sep: RegExp = /,/): string[] {
  return raw
    .split(sep)
    .map((s) => s.trim())
    .filter(Boolean);
}

function baseName(path: string): string {
  return path.split(/[\\/]/).pop() || path;
}

function windowLabel(id: string): string {
  return DATE_WINDOWS.find((w) => w.id === id)?.label || id;
}

function groupByName(name: string): CountryGroup | undefined {
  return state.countryGroups.find((g) => g.name === name);
}

/** Countries for one side of the route: group members plus the extra list, de-duplicated. */
function routeCountries(group: string, extra: string): string[] {
  const out: string[] = [];
  for (const c of [...(groupByName(group)?.countries || []), ...splitList(extra).map((s) => s.toUpperCase())]) {
    if (!out.includes(c)) out.push(c);
  }
  return out;
}

function scopeCountries(): string[] {
  const f = state.form;
  if (f.split_by === "destination_country") return routeCountries(f.destination_group, f.destination_countries);
  if (f.split_by === "origin_country") return routeCountries(f.origin_group, f.origin_countries);
  return [];
}

function normalizeScope(): void {
  const list = scopeCountries();
  if (list.length <= 1) {
    state.form.scope = "ALL";
  } else if (state.form.scope !== "ALL" && !list.includes(state.form.scope)) {
    state.form.scope = list[0];
  }
}

function hsCodeHint(token: string): string {
  if (!/^\d+$/.test(token)) return `${token} (not numeric)`;
  if (token.length === 4 && state.form.hs_expand_4digit) {
    const n = new Set(state.hsCategories.flatMap((c) => c.codes).filter((c) => c.startsWith(token))).size;
    return n ? `${token} → ${n} codes` : token;
  }
  return token;
}

function routeSideLabel(group: string, extra: string): string {
  const g = groupByName(group);
  const extras = splitList(extra);
  const parts: string[] = [];
  if (g) parts.push(`${g.label}`);
  if (extras.length) parts.push(extras.map(titleCase).join(", "));
  return parts.join(" + ") || "Any country";
}

// ---------------------------------------------------------------------------
// Form <-> template
// ---------------------------------------------------------------------------

function loadTemplateIntoForm(tmpl: ReportTemplate): void {
  state.selectedTemplateName = tmpl.name;
  const codes = [...(tmpl.hs_code ? [tmpl.hs_code] : []), ...(tmpl.hs_codes || [])];
  const prev = state.form;
  state.form = {
    name: tmpl.name,
    title: tmpl.title,
    description: tmpl.description || "",
    date_window: tmpl.date_window || "last_6_months",
    start_date: tmpl.start_date || "",
    end_date: tmpl.end_date || "",
    hs_codes: codes.join(", "),
    hs_expand_4digit: tmpl.hs_expand_4digit !== false,
    hs_auto_expand_to_8: tmpl.hs_auto_expand_to_8 !== false,
    buyer: tmpl.buyer || "",
    supplier: tmpl.supplier || "",
    origin_group: tmpl.origin_group || "",
    origin_countries: (tmpl.origin_countries || []).join(", "),
    destination_group: tmpl.destination_group || "",
    destination_countries: (tmpl.destination_countries || []).join(", "),
    split_by: tmpl.split_by || "none",
    split_output_mode: tmpl.split_output_mode || "separate_files",
    scope: prev.scope,
    classify_species: tmpl.classify_species !== false,
    ai_insights: tmpl.ai_insights !== false,
    show_browser: prev.show_browser,
    limit: Math.min(tmpl.limit || SAFE_ROW_LIMIT, SAFE_ROW_LIMIT),
    top_n: tmpl.top_n || 25,
    output_views: tmpl.output_views?.length ? [...tmpl.output_views] : [...DEFAULT_VIEWS],
  };
  normalizeScope();
}

function startBlankReport(): void {
  loadTemplateIntoForm(BLANK_TEMPLATE);
  state.selectedTemplateName = "";
  state.confirmDelete = "";
  state.lastSummaries = [];
}

function slugify(text: string): string {
  return text.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 48);
}

function validateForm(): string | null {
  const f = state.form;
  if (!splitList(f.hs_codes, /[,\s]+/).length && !f.buyer.trim() && !f.supplier.trim()) {
    return "Add at least one HS code, purchaser or supplier.";
  }
  const bad = splitList(f.hs_codes, /[,\s]+/).find((c) => !/^\d{4,10}$/.test(c));
  if (bad) return `HS code "${bad}" should be 4–10 digits.`;
  if (f.date_window === "custom") {
    if (!f.start_date || !f.end_date) return "Custom range needs both a start and an end date.";
    if (f.start_date > f.end_date) return "Start date is after end date.";
  }
  if (!f.output_views.length) return "Pick at least one output view.";
  return null;
}

function buildRunArgs(): Record<string, unknown> {
  const f = state.form;
  const args: Record<string, unknown> = {
    title: f.title || f.name,
    hs_codes: splitList(f.hs_codes, /[,\s]+/),
    hs_expand_4digit: f.hs_expand_4digit,
    hs_auto_expand_to_8: f.hs_auto_expand_to_8,
    date_window: f.date_window,
    split_by: f.split_by,
    split_output_mode: f.split_output_mode,
    output_views: f.output_views,
    classify_species: f.classify_species,
    ai_insights: f.ai_insights,
    show_browser: f.show_browser,
    limit: Number(f.limit) || SAFE_ROW_LIMIT,
    top_n: Number(f.top_n) || 25,
  };
  if (f.date_window === "custom") {
    args.start_date = f.start_date;
    args.end_date = f.end_date;
  }
  if (f.buyer.trim()) args.buyer = f.buyer.trim();
  if (f.supplier.trim()) args.supplier = f.supplier.trim();

  const origins = splitList(f.origin_countries);
  const dests = splitList(f.destination_countries);
  const single = f.split_by !== "none" && f.scope !== "ALL" ? f.scope : "";

  // A single scoped country replaces that side of the route; the other side is kept as configured.
  if (single && f.split_by === "destination_country") {
    args.destination_countries = [single];
  } else {
    if (f.destination_group) args.destination_group = f.destination_group;
    if (dests.length) args.destination_countries = dests;
  }
  if (single && f.split_by === "origin_country") {
    args.origin_countries = [single];
  } else {
    if (f.origin_group) args.origin_group = f.origin_group;
    if (origins.length) args.origin_countries = origins;
  }
  return args;
}

// ---------------------------------------------------------------------------
// Server calls
// ---------------------------------------------------------------------------

function parseToolResult(res: unknown): Record<string, unknown> | null {
  if (!res || typeof res !== "object") return null;
  const r = res as Record<string, unknown>;
  if (r.structuredContent && typeof r.structuredContent === "object") {
    return r.structuredContent as Record<string, unknown>;
  }
  if (Array.isArray(r.content)) {
    for (const item of r.content) {
      if (item && typeof item === "object" && (item as Record<string, unknown>).type === "text") {
        try {
          return JSON.parse(String((item as Record<string, unknown>).text));
        } catch {
          // ignore non-json text
        }
      }
    }
  }
  return r;
}

async function callServer(name: string, args: Record<string, unknown> = {}): Promise<Record<string, unknown> | null> {
  if (!state.connected) {
    setBanner("warn", "Preview mode: open this panel inside Antigravity to run live GlobalWits tools.");
    return null;
  }
  const result = await app.callServerTool({ name, arguments: args });
  return parseToolResult(result);
}

function hydrateFromPayload(payload: Record<string, unknown> | null): void {
  if (!payload) return;
  if (payload.auth_status && typeof payload.auth_status === "object") {
    state.auth = payload.auth_status as AuthStatus;
  }
  if (Array.isArray(payload.country_groups)) state.countryGroups = payload.country_groups as CountryGroup[];
  if (Array.isArray(payload.hs_categories)) state.hsCategories = payload.hs_categories as HSCategorySummary[];
  if (Array.isArray(payload.templates)) {
    state.templates = payload.templates as ReportTemplate[];
    const match = state.templates.find((t) => t.name === state.selectedTemplateName) || orderedTemplates()[0];
    if (match) loadTemplateIntoForm(match);
  }
  if (Array.isArray(payload.reports)) state.reports = payload.reports as ReportFileEntry[];
  if (payload.sign_in && typeof payload.sign_in === "object") state.signIn = payload.sign_in as SignInInfo;
  if (payload.ai && typeof payload.ai === "object") state.ai = payload.ai as AppState["ai"];
  if (Array.isArray(payload.deleted_template_batches)) state.deletedBatches = payload.deleted_template_batches as TrashBatch[];
  if (payload.summary && typeof payload.summary === "object") {
    state.lastSummaries = [payload.summary as ReportSummary];
  } else if (Array.isArray(payload.summaries)) {
    state.lastSummaries = payload.summaries as ReportSummary[];
  }
  if (Array.isArray(payload.jobs) && !state.job) {
    const active = (payload.jobs as JobInfo[]).find((j) => j.status === "running" || j.status === "queued");
    if (active) void watchJob(active);
  }
}

async function refreshAuth(): Promise<void> {
  const data = await callServer("globalwits_auth_status");
  if (data) {
    state.auth = data as unknown as AuthStatus;
    if (data.sign_in) state.signIn = data.sign_in as SignInInfo;
    render();
  }
}

async function refreshReports(): Promise<void> {
  const data = await callServer("globalwits_list_reports", { limit: 50 });
  if (data && Array.isArray(data.reports)) {
    state.reports = data.reports as ReportFileEntry[];
    render();
  }
}

// ---------------------------------------------------------------------------
// Background jobs (reports + sign-in)
// ---------------------------------------------------------------------------

let elapsedTimer: number | undefined;

function jobElapsedSec(job: JobInfo): number {
  const start = Date.parse(job.started_at || job.created_at);
  const end = job.finished_at ? Date.parse(job.finished_at) : Date.now();
  return (end - start) / 1000;
}

function isJobActive(job: JobInfo | null): boolean {
  return !!job && (job.status === "queued" || job.status === "running");
}

async function watchJob(initial: JobInfo): Promise<void> {
  state.job = initial;
  state.banner = null;
  render();
  window.clearInterval(elapsedTimer);
  elapsedTimer = window.setInterval(() => {
    const el = document.getElementById("job-elapsed");
    if (el && state.job) el.textContent = fmtDuration(jobElapsedSec(state.job));
  }, 1000);

  let failures = 0;
  const pollStarted = Date.now();
  try {
    while (isJobActive(state.job) && state.job?.job_id === initial.job_id) {
      const delay = Date.now() - pollStarted < 30_000 ? 1500 : 3000;
      await new Promise((r) => setTimeout(r, delay));
      let snap: Record<string, unknown> | null;
      try {
        snap = await callServer("globalwits_job_status", { job_id: initial.job_id, include_log: state.jobLogOpen });
        failures = 0;
      } catch (err) {
        // A dropped poll doesn't stop the server-side job; retry a few times before giving up.
        if (++failures >= 5) {
          setBanner("error", `Lost contact with the job: ${err instanceof Error ? err.message : String(err)}`);
          return;
        }
        continue;
      }
      if (!snap) return;
      if (snap.ok === false) {
        setBanner("error", String(snap.message || "Job not found (the MCP server may have restarted)."));
        state.job = null;
        render();
        return;
      }
      const prevLog = state.job?.log;
      state.job = snap as unknown as JobInfo;
      if (!state.job.log && prevLog) state.job.log = prevLog;
      if (isJobActive(state.job)) renderJobPanel();
    }
    if (state.job && state.job.job_id === initial.job_id) await onJobFinished(state.job);
  } finally {
    window.clearInterval(elapsedTimer);
    render();
  }
}

async function onJobFinished(job: JobInfo): Promise<void> {
  if (job.kind === "login") {
    await refreshAuth();
    return;
  }
  if (job.status !== "completed") {
    if (job.error_code === "SESSION_EXPIRED") await refreshAuth();
    return;
  }
  hydrateFromPayload((job.result || {}) as Record<string, unknown>);
  await refreshReports();
  if (state.canUpdateContext && state.lastSummaries.length) {
    try {
      await app.updateModelContext({ content: [{ type: "text", text: summariesAsText() }] });
    } catch {
      // Context sync is best-effort
    }
  }
}

async function runReport(): Promise<void> {
  const problem = validateForm();
  if (problem) {
    setBanner("error", problem);
    return;
  }
  try {
    const res = await callServer("globalwits_start_report", buildRunArgs());
    if (!res) return;
    if (res.ok === false || !res.job_id) {
      setBanner("error", String(res.message || "Failed to start the report."));
      return;
    }
    state.lastSummaries = [];
    await watchJob(res as unknown as JobInfo);
  } catch (err) {
    setBanner("error", `Error: ${err instanceof Error ? err.message : String(err)}`);
  }
}

async function startLogin(): Promise<void> {
  try {
    const res = await callServer("globalwits_start_login");
    if (!res) return;
    if (res.ok === false || !res.job_id) {
      setBanner("error", String(res.message || "Could not open the sign-in window."));
      return;
    }
    await watchJob(res as unknown as JobInfo);
  } catch (err) {
    setBanner("error", `Sign-in error: ${err instanceof Error ? err.message : String(err)}`);
  }
}

async function cancelJob(): Promise<void> {
  if (!state.job) return;
  await callServer("globalwits_cancel_job", { job_id: state.job.job_id });
}

// ---------------------------------------------------------------------------
// Other actions
// ---------------------------------------------------------------------------

async function saveTemplate(): Promise<void> {
  const problem = validateForm();
  if (problem) {
    setBanner("error", problem);
    return;
  }
  state.saving = true;
  render();
  try {
    const f = state.form;
    const data = await callServer("globalwits_app_save_template", {
      name: f.name.trim() || slugify(f.title) || "custom_report",
      title: f.title.trim() || f.name.trim() || "Custom Report",
      description: f.description,
      date_window: f.date_window,
      start_date: f.start_date || null,
      end_date: f.end_date || null,
      hs_codes: splitList(f.hs_codes, /[,\s]+/),
      hs_expand_4digit: f.hs_expand_4digit,
      hs_auto_expand_to_8: f.hs_auto_expand_to_8,
      buyer: f.buyer.trim() || null,
      supplier: f.supplier.trim() || null,
      origin_group: f.origin_group || null,
      origin_countries: splitList(f.origin_countries),
      destination_group: f.destination_group || null,
      destination_countries: splitList(f.destination_countries),
      split_by: f.split_by,
      split_output_mode: f.split_output_mode,
      output_views: f.output_views,
      classify_species: f.classify_species,
      ai_insights: f.ai_insights,
      limit: Number(f.limit) || SAFE_ROW_LIMIT,
      top_n: Number(f.top_n) || 25,
    });
    if (!data) return;
    if (data.ok) {
      state.selectedTemplateName = String(data.name);
      state.form.name = String(data.name);
      setBanner("ok", `Saved template "${data.name}".`, false);
      const listRes = await callServer("globalwits_list_templates");
      if (listRes && Array.isArray(listRes.templates)) state.templates = listRes.templates as ReportTemplate[];
    } else {
      setBanner("error", String(data.message || "Failed to save template"), false);
    }
  } catch (err) {
    setBanner("error", `Save error: ${err instanceof Error ? err.message : String(err)}`, false);
  } finally {
    state.saving = false;
    render();
  }
}

async function refreshTemplates(): Promise<void> {
  const listRes = await callServer("globalwits_list_templates");
  if (listRes && Array.isArray(listRes.templates)) state.templates = listRes.templates as ReportTemplate[];
}

async function deleteTemplates(scope: "selected" | "all"): Promise<void> {
  state.confirmDelete = "";
  const args = scope === "all" ? { delete_all: true } : { names: [state.selectedTemplateName] };
  const res = await callServer("globalwits_delete_templates", args);
  if (!res) return;
  if (res.ok === false) {
    setBanner("error", String(res.message || "Could not delete."), false);
    render();
    return;
  }
  const deleted = (res.deleted as string[]) || [];
  await refreshTemplates();
  state.deletedBatches = [{ batch_id: String(res.batch_id), templates: deleted }, ...state.deletedBatches];
  // After deleting, start from a clean slate rather than a template that no longer exists
  startBlankReport();
  setBanner(
    "ok",
    scope === "all" ? `Deleted all ${deleted.length} templates. You're starting fresh.` : `Deleted "${deleted[0]}".`,
    false,
    { label: "Undo", action: "restore-templates", value: String(res.batch_id) }
  );
  render();
}

async function restoreTemplates(batchId: string): Promise<void> {
  const res = await callServer("globalwits_restore_templates", batchId ? { batch_id: batchId } : {});
  if (!res) return;
  if (res.ok === false) {
    setBanner("error", String(res.message || "Nothing to restore."), false);
  } else {
    setBanner("ok", String(res.message), false);
    await refreshTemplates();
    state.deletedBatches = state.deletedBatches.filter((b) => b.batch_id !== batchId);
    const restored = (res.restored as string[]) || [];
    const first = state.templates.find((t) => restored.includes(t.name));
    if (first) loadTemplateIntoForm(first);
  }
  render();
}

async function saveCredentials(): Promise<void> {
  const user = (document.getElementById("cred-user") as HTMLInputElement | null)?.value.trim() || "";
  const pwdEl = document.getElementById("cred-pass") as HTMLInputElement | null;
  const pwd = pwdEl?.value || "";
  if (!user || !pwd) {
    setBanner("error", "Enter both your GlobalWits username and password.");
    return;
  }
  state.savingCreds = true;
  render();
  try {
    // The password goes straight from the input to an app-only tool; it is never kept in state.
    const res = await callServer("globalwits_app_save_credentials", { username: user, password: pwd, sign_in_now: true });
    if (!res) return;
    if (res.ok === false) {
      setBanner("error", String(res.message || "Could not save the login."), false);
      return;
    }
    state.signIn = res.sign_in as SignInInfo;
    state.settingsOpen = false;
    setBanner("ok", "Login saved to your system credential store. Signing in...", false);
    if (res.job && (res.job as JobInfo).job_id) void watchJob(res.job as JobInfo);
  } finally {
    state.savingCreds = false;
    render();
  }
}

async function clearCredentials(): Promise<void> {
  const res = await callServer("globalwits_app_clear_credentials");
  if (res && res.sign_in) state.signIn = res.sign_in as SignInInfo;
  setBanner("ok", "Saved login removed. Automatic sign-in is off.", false);
  render();
}

async function openPreview(reportPath: string): Promise<void> {
  state.activeTab = "reports";
  state.previewLoading = true;
  state.preview = null;
  render();
  try {
    const data = await callServer("globalwits_app_preview_report", { report_path: reportPath, max_rows: 300 });
    if (!data) return;
    if (data.ok === false) {
      setBanner("error", String(data.message || "Preview failed"), false);
    } else {
      const sheets = (data.sheets || {}) as WorkbookPreview["sheets"];
      state.preview = { path: reportPath, sheets };
      state.previewSheet = Object.keys(sheets)[0] || "";
      state.previewFilter = "";
    }
  } finally {
    state.previewLoading = false;
    render();
    document.getElementById("preview-card")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

async function openFile(path: string, reveal: boolean): Promise<void> {
  const res = await callServer("globalwits_app_open_file", { path, reveal });
  if (res && res.ok === false) setBanner("error", String(res.message || "Could not open the file."));
}

function summariesAsText(): string {
  const lines = state.lastSummaries.map(
    (s) =>
      `- ${s.title}: ${fmtNum(s.total_shipments)} shipments, ${fmtUsd(s.total_value_usd)}, ` +
      `${fmtNum(s.unique_buyers)} purchasers, ${fmtNum(s.unique_suppliers)} suppliers, ${s.date_range} (${s.output_path})`
  );
  return `GlobalWits reports just generated in the Report Studio:\n${lines.join("\n")}`;
}

async function askAgentForBrief(reportPath: string): Promise<void> {
  if (!state.canMessage) return;
  const pending = state.lastSummaries.filter((s) => s.ai_status === "pending_agent").map((s) => s.output_path);
  const paths = pending.length ? pending : [reportPath];
  await app.sendMessage({
    role: "user",
    content: [
      {
        type: "text",
        text:
          `Write the AI brief for ${paths.length === 1 ? "this GlobalWits report" : "these GlobalWits reports"}:\n` +
          paths.map((p) => `- ${p}`).join("\n") +
          `\n\nFor each, call globalwits_get_brief_request, write the brief from those facts only, ` +
          `save it with globalwits_save_ai_brief, then give me the key points.`,
      },
    ],
  });
  setBanner("ok", "Asked the Antigravity agent to write the brief. It will be saved into the workbook.");
}

async function sendSummaryToChat(): Promise<void> {
  if (!state.canMessage || !state.lastSummaries.length) return;
  await app.sendMessage({
    role: "user",
    content: [
      {
        type: "text",
        text: `${summariesAsText()}\n\nAnalyze these: top purchasers and suppliers, species mix, and anything notable by country.`,
      },
    ],
  });
}

function orderedTemplates(): ReportTemplate[] {
  const orderMap = new Map(APP_TIMBER_ORDER.map((n, i) => [n, i]));
  return [...state.templates].sort((a, b) => {
    const ai = orderMap.get(a.name) ?? 999;
    const bi = orderMap.get(b.name) ?? 999;
    return ai !== bi ? ai - bi : a.title.localeCompare(b.title);
  });
}

// ---------------------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------------------

function setBanner(kind: Banner["kind"], text: string, rerender = true, action?: Banner["action"]): void {
  state.banner = { kind, text, action };
  if (rerender) patch("banner-slot", renderBanner());
}

function patch(id: string, html: string): void {
  const el = document.getElementById(id);
  if (el) el.innerHTML = html;
}

function renderBanner(): string {
  if (!state.banner) return "";
  return `
    <div class="banner ${state.banner.kind}" role="status">
      <div>${esc(state.banner.text)}</div>
      <div class="btn-group">
        ${state.banner.action ? `<button class="btn sm" data-action="${esc(state.banner.action.action)}" data-value="${esc(state.banner.action.value || "")}">${esc(state.banner.action.label)}</button>` : ""}
        <button class="icon-btn" data-action="dismiss-banner" aria-label="Dismiss">×</button>
      </div>
    </div>`;
}

function renderJobPanel(): string {
  const job = state.job;
  if (!job) return "";
  const active = isJobActive(job);
  const statusText: Record<JobStatus, string> = {
    queued: "Queued",
    running: job.kind === "login" ? "Waiting for sign-in" : "Running",
    completed: "Done",
    failed: "Failed",
    cancelled: "Cancelled",
  };
  const tone = active ? "info" : job.status === "completed" ? "ok" : job.status === "cancelled" ? "neutral" : "error";
  const detail = active ? job.progress : job.status === "completed" ? job.progress : job.error || job.progress;
  const needsLogin = !active && (job.error_code === "SESSION_EXPIRED" || job.error_code === "RATE_LIMITED_UNLOCK_REQUIRED");
  const log = job.log || [];

  const html = `
    <div class="job-card tone-${tone}">
      <div class="job-head">
        <div class="job-title">
          ${active ? '<span class="spinner" aria-hidden="true"></span>' : ""}
          <strong>${esc(job.label)}</strong>
          <span class="badge tone-${tone}">${statusText[job.status]}</span>
        </div>
        <div class="job-meta">
          <span id="job-elapsed">${fmtDuration(jobElapsedSec(job))}</span>
          ${active ? `<button class="btn sm" data-action="cancel-job">Cancel</button>` : `<button class="icon-btn" data-action="dismiss-job" aria-label="Dismiss">×</button>`}
        </div>
      </div>
      <div class="job-progress">${esc(detail)}</div>
      ${active ? '<div class="progress-bar"><span></span></div>' : ""}
      ${needsLogin ? `<div class="job-actions"><button class="btn primary sm" data-action="sign-in">Sign in to GlobalWits</button></div>` : ""}
      <button class="link-btn" data-action="toggle-log">${state.jobLogOpen ? "Hide" : "Show"} step log</button>
      ${
        state.jobLogOpen
          ? `<pre class="job-log">${
              log.length
                ? log.map((l) => `${esc(new Date(l.at).toLocaleTimeString())}  ${esc(l.msg)}`).join("\n")
                : "Loading..."
            }</pre>`
          : ""
      }
    </div>`;
  patch("job-panel", html);
  return html;
}

function renderRunSummary(): string {
  const f = state.form;
  const problem = validateForm();
  const scoped = scopeCountries();
  const slices = f.split_by === "none" ? 1 : f.scope === "ALL" ? Math.max(1, scoped.length) : 1;
  const hs = splitList(f.hs_codes, /[,\s]+/);
  const origin =
    f.split_by === "origin_country" && f.scope !== "ALL" ? titleCase(f.scope) : routeSideLabel(f.origin_group, f.origin_countries);
  const dest =
    f.split_by === "destination_country" && f.scope !== "ALL"
      ? titleCase(f.scope)
      : routeSideLabel(f.destination_group, f.destination_countries);
  const period =
    f.date_window === "custom" ? `${f.start_date || "?"} to ${f.end_date || "?"}` : windowLabel(f.date_window);
  const files =
    slices > 1 ? (f.split_output_mode === "single_workbook" ? "1 workbook with a tab set per country" : `${slices} workbooks`) : "1 workbook";

  const html = problem
    ? `<div class="run-summary invalid">${esc(problem)}</div>`
    : `<div class="run-summary">
        <div><strong>${slices}</strong> ${slices === 1 ? "query" : "queries"} → ${esc(files)}</div>
        <div class="muted">${esc(hs.length ? `HS ${hs.join(", ")}` : "Any HS")} · ${esc(origin)} → ${esc(dest)} · ${esc(period)} · up to ${fmtNum(f.limit)} rows each</div>
        ${slices > 2 ? `<div class="hint warn-text">Several queries in a row can trigger GTIS6.0's unlock prompt. Keep "Show browser" on so you can clear it.</div>` : ""}
      </div>`;
  patch("run-summary", html);
  const runBtn = document.getElementById("btn-run") as HTMLButtonElement | null;
  if (runBtn) runBtn.disabled = !!problem || isJobActive(state.job);
  return html;
}

function renderScope(): string {
  const f = state.form;
  const list = scopeCountries();
  let html = "";
  if (f.split_by === "none") {
    html = `<div class="muted">No split: every country runs in one combined query.</div>`;
  } else if (list.length === 0) {
    html = `<div class="muted">Choose a ${f.split_by === "origin_country" ? "origin" : "purchasing"} group or countries to split by.</div>`;
  } else {
    html =
      `<div class="chips">` +
      list
        .map(
          (c) =>
            `<button type="button" class="chip ${f.scope === c ? "active" : ""}" data-action="scope" data-value="${esc(c)}">${esc(titleCase(c))}</button>`
        )
        .join("") +
      (list.length > 1
        ? `<button type="button" class="chip ${f.scope === "ALL" ? "active" : ""}" data-action="scope" data-value="ALL">All ${list.length}</button>`
        : "") +
      `</div>`;
  }
  patch("scope-chips", html);
  return html;
}

function renderHsHint(): string {
  const tokens = splitList(state.form.hs_codes, /[,\s]+/);
  const html = tokens.length ? tokens.map((t) => `<span class="mini-chip">${esc(hsCodeHint(t))}</span>`).join("") : "";
  patch("hs-hint", html);
  return html;
}

function renderSettings(): string {
  const si = state.signIn;
  const status = !si?.source
    ? "Automatic sign-in is off. Save your GlobalWits login below to turn it on."
    : si.source === "env"
      ? `Using the login from the project's .env file (${esc(si.username || "")}). Edit .env to change it.`
      : `Saved login: <strong>${esc(si.username || "")}</strong> in your system credential store.`;
  return `
    <section class="card settings-card">
      <div class="card-head">
        <h2 class="section-title">Automatic sign-in</h2>
        <button class="icon-btn" data-action="toggle-settings" aria-label="Close">×</button>
      </div>
      <p class="muted">${status}</p>
      <p class="muted">When the session expires, reports sign in again by themselves. If GlobalWits asks for its slider/verification check, a browser window opens with your login filled in so you can finish that step.</p>
      ${
        si?.source === "env"
          ? ""
          : `<form class="form-grid creds" autocomplete="off" onsubmit="return false">
              <div class="field"><label for="cred-user">GlobalWits username</label><input id="cred-user" type="text" autocomplete="off" spellcheck="false" /></div>
              <div class="field"><label for="cred-pass">Password</label><input id="cred-pass" type="password" autocomplete="new-password" /></div>
            </form>
            <div class="actions">
              <button class="btn primary" data-action="save-creds" ${state.savingCreds ? "disabled" : ""}>${state.savingCreds ? "Saving..." : "Save & sign in"}</button>
              ${si?.source === "credential_store" ? `<button class="btn ghost danger-text" data-action="clear-creds">Remove saved login</button>` : ""}
            </div>`
      }
    </section>`;
}

function renderStudioTab(): string {
  const tmpls = orderedTemplates();
  const f = state.form;
  const running = isJobActive(state.job);

  const templateCards = tmpls
    .map((t) => {
      const selected = t.name === state.selectedTemplateName ? "selected" : "";
      const hsLabel = t.hs_codes?.length ? t.hs_codes.join(", ") : t.hs_code || t.hs_category || "Custom";
      const o = groupByName(t.origin_group || "")?.label || (t.origin_countries || []).map(titleCase).join(", ") || "Any";
      const d = groupByName(t.destination_group || "")?.label || (t.destination_countries || []).map(titleCase).join(", ") || "Any";
      return `
        <button class="template-card ${selected}" data-action="select-template" data-value="${esc(t.name)}" title="${esc(t.description)}">
          <div class="t-title">${esc(t.title)}</div>
          <div class="t-meta">HS ${esc(hsLabel)}</div>
          <div class="t-route">${esc(o)} → ${esc(d)}</div>
        </button>`;
    })
    .join("");

  const groupOpts = (selected: string) =>
    `<option value="">None</option>` +
    state.countryGroups
      .map((g) => `<option value="${esc(g.name)}" ${g.name === selected ? "selected" : ""}>${esc(g.label)} (${g.count})</option>`)
      .join("");

  const viewChips = ALL_OUTPUT_VIEWS.map(
    (v) => `
      <label class="toggle-chip">
        <input type="checkbox" data-view="${esc(v.id)}" ${f.output_views.includes(v.id) ? "checked" : ""} />
        <span>${esc(v.label)}</span>
      </label>`
  ).join("");

  const results = state.lastSummaries.length
    ? `
      <section class="card">
        <div class="card-head">
          <h2 class="section-title">Latest output (${state.lastSummaries.length})</h2>
          ${state.canMessage ? `<button class="btn sm" data-action="chat">Ask agent to analyze</button>` : ""}
        </div>
        ${state.lastSummaries.map(renderSummary).join("")}
      </section>`
    : "";

  return `
    <div class="studio">
      <aside class="templates">
        <div class="templates-head">
          <h2 class="section-title">Templates (${tmpls.length})</h2>
          <button class="btn sm" data-action="new-report" title="Start a blank report">+ New</button>
        </div>
        <div class="template-list">
          <button class="template-card new-card ${state.selectedTemplateName ? "" : "selected"}" data-action="new-report">
            <div class="t-title">+ Blank report</div>
            <div class="t-meta">Start from scratch</div>
          </button>
          ${templateCards || '<div class="muted empty-note">No saved templates. Build a report, then "Save as template".</div>'}
        </div>
        <div class="templates-foot">
          ${
            state.deletedBatches.length
              ? `<button class="link-btn" data-action="restore-templates" data-value="${esc(state.deletedBatches[0].batch_id)}">Restore last deleted (${state.deletedBatches[0].templates.length})</button>`
              : ""
          }
          ${
            tmpls.length
              ? state.confirmDelete === "all"
                ? `<span class="confirm-row">Delete all ${tmpls.length}? <button class="btn sm danger" data-action="delete-all-confirm">Yes, delete all</button><button class="btn sm" data-action="cancel-delete">Keep</button></span>`
                : `<button class="link-btn danger-text" data-action="delete-all">Delete all templates…</button>`
              : ""
          }
        </div>
      </aside>

      <div class="studio-main">
        <section class="card">
          <div class="field">
            <label for="f-title">Report title</label>
            <input id="f-title" class="title-input" type="text" data-field="title" value="${esc(f.title)}" />
            ${f.description ? `<div class="muted">${esc(f.description)}</div>` : ""}
          </div>

          <h3 class="group-title">Products &amp; partners</h3>
          <div class="form-grid">
            <div class="field span-2">
              <label for="f-hs">HS codes</label>
              <input id="f-hs" type="text" data-field="hs_codes" placeholder="e.g. 4407, or 440791, 440792" value="${esc(f.hs_codes)}" />
              <div class="mini-chips" id="hs-hint">${renderHsHint()}</div>
            </div>
            <div class="field">
              <label for="f-buyer">Purchaser</label>
              <input id="f-buyer" type="text" data-field="buyer" placeholder="Any" value="${esc(f.buyer)}" />
            </div>
            <div class="field">
              <label for="f-supplier">Supplier</label>
              <input id="f-supplier" type="text" data-field="supplier" placeholder="Any" value="${esc(f.supplier)}" />
            </div>
          </div>

          <h3 class="group-title">Route</h3>
          <div class="form-grid">
            <div class="field">
              <label for="f-orig-group">Origin group</label>
              <select id="f-orig-group" data-field="origin_group">${groupOpts(f.origin_group)}</select>
            </div>
            <div class="field">
              <label for="f-orig-list">Extra origin countries</label>
              <input id="f-orig-list" type="text" data-field="origin_countries" placeholder="e.g. GERMANY, AUSTRIA" value="${esc(f.origin_countries)}" />
            </div>
            <div class="field">
              <label for="f-dest-group">Purchasing group</label>
              <select id="f-dest-group" data-field="destination_group">${groupOpts(f.destination_group)}</select>
            </div>
            <div class="field">
              <label for="f-dest-list">Extra purchasing countries</label>
              <input id="f-dest-list" type="text" data-field="destination_countries" placeholder="e.g. INDONESIA, VIETNAM" value="${esc(f.destination_countries)}" />
            </div>
          </div>

          <h3 class="group-title">Period &amp; split</h3>
          <div class="form-grid">
            <div class="field">
              <label for="f-window">Date range</label>
              <select id="f-window" data-field="date_window">
                ${DATE_WINDOWS.map((w) => `<option value="${w.id}" ${f.date_window === w.id ? "selected" : ""}>${w.label}</option>`).join("")}
              </select>
            </div>
            ${
              f.date_window === "custom"
                ? `<div class="field"><label for="f-start">From</label><input id="f-start" type="date" data-field="start_date" value="${esc(f.start_date)}" /></div>
                   <div class="field"><label for="f-end">To</label><input id="f-end" type="date" data-field="end_date" value="${esc(f.end_date)}" /></div>`
                : ""
            }
            <div class="field">
              <label for="f-split-by">Split by</label>
              <select id="f-split-by" data-field="split_by">
                <option value="none" ${f.split_by === "none" ? "selected" : ""}>No split</option>
                <option value="destination_country" ${f.split_by === "destination_country" ? "selected" : ""}>Purchasing country</option>
                <option value="origin_country" ${f.split_by === "origin_country" ? "selected" : ""}>Origin country</option>
              </select>
            </div>
            ${
              f.split_by !== "none"
                ? `<div class="field">
                    <label for="f-split-mode">Output files</label>
                    <select id="f-split-mode" data-field="split_output_mode">
                      <option value="separate_files" ${f.split_output_mode === "separate_files" ? "selected" : ""}>One .xlsx per country</option>
                      <option value="single_workbook" ${f.split_output_mode === "single_workbook" ? "selected" : ""}>One .xlsx, tabs per country</option>
                    </select>
                  </div>`
                : ""
            }
            <div class="field span-all">
              <label>Run for</label>
              <div id="scope-chips">${renderScope()}</div>
            </div>
          </div>

          <h3 class="group-title">Workbook sheets</h3>
          <div class="toggle-row">
            <label class="toggle-chip ai-chip" title="${esc(aiChipTitle())}">
              <input type="checkbox" data-field="ai_insights" ${f.ai_insights ? "checked" : ""} />
              <span>✦ AI Insights</span>
            </label>
            ${viewChips}
          </div>
          ${f.ai_insights && !state.ai?.provider && state.connected ? `<div class="hint muted">Findings are computed from the data. The written brief is done by the Antigravity agent after the run; no API key needed.</div>` : ""}

          <details class="advanced">
            <summary>Advanced</summary>
            <div class="form-grid">
              <div class="field">
                <label for="f-name">Template ID (file name when saved)</label>
                <input id="f-name" type="text" data-field="name" value="${esc(f.name)}" />
              </div>
              <div class="field">
                <label for="f-limit">Max rows per query</label>
                <input id="f-limit" type="number" min="10" max="50000" data-field="limit" value="${esc(f.limit)}" />
                ${f.limit > SAFE_ROW_LIMIT ? `<div class="hint warn-text">Above ${SAFE_ROW_LIMIT} rows GTIS6.0 often asks for an unlock.</div>` : ""}
              </div>
              <div class="field">
                <label for="f-topn">Top N in rankings</label>
                <input id="f-topn" type="number" min="3" max="100" data-field="top_n" value="${esc(f.top_n)}" />
              </div>
            </div>
            <div class="check-list">
              <label><input type="checkbox" data-field="hs_expand_4digit" ${f.hs_expand_4digit ? "checked" : ""} /> Expand 4-digit HS codes to the 6-digit catalog</label>
              <label><input type="checkbox" data-field="hs_auto_expand_to_8" ${f.hs_auto_expand_to_8 ? "checked" : ""} /> Discover 8-digit HS codes (enables one-shot Export)</label>
              <label><input type="checkbox" data-field="classify_species" ${f.classify_species ? "checked" : ""} /> Classify species with AI (cached)</label>
              <label><input type="checkbox" data-field="show_browser" ${f.show_browser ? "checked" : ""} /> Show the Chromium window (lets you clear unlock prompts)</label>
            </div>
          </details>

          <div id="run-summary">${renderRunSummary()}</div>

          <div class="actions">
            <button class="btn primary" id="btn-run" data-action="run" ${running || validateForm() ? "disabled" : ""}>
              ${running ? "Report running..." : "Generate report"}
            </button>
            <button class="btn" data-action="save" ${state.saving ? "disabled" : ""}>${
              state.saving ? "Saving..." : state.selectedTemplateName ? "Save template" : "Save as template"
            }</button>
            ${
              state.selectedTemplateName && state.templates.some((t) => t.name === state.selectedTemplateName)
                ? state.confirmDelete === "selected"
                  ? `<span class="confirm-row">Delete "${esc(state.selectedTemplateName)}"? <button class="btn sm danger" data-action="delete-selected-confirm">Delete</button><button class="btn sm" data-action="cancel-delete">Keep</button></span>`
                  : `<button class="btn ghost danger-text push-right" data-action="delete-selected">Delete template</button>`
                : ""
            }
          </div>
        </section>
        ${results}
      </div>
    </div>`;
}

function renderSummary(s: ReportSummary): string {
  return `
    <div class="summary">
      <div class="summary-head">
        <div>
          <strong>${esc(s.title)}</strong>
          <div class="muted">${esc(s.date_range)}</div>
        </div>
        <div class="btn-group">
          <button class="btn sm primary" data-action="open" data-value="${esc(s.output_path)}">Open in Excel</button>
          <button class="btn sm" data-action="preview" data-value="${esc(s.output_path)}">Preview</button>
          <button class="btn sm" data-action="reveal" data-value="${esc(s.output_path)}">Show in folder</button>
        </div>
      </div>
      <div class="kpi-grid">
        <div class="kpi"><div class="kpi-label">Shipments</div><div class="kpi-value">${fmtNum(s.total_shipments)}</div></div>
        <div class="kpi"><div class="kpi-label">Value</div><div class="kpi-value">${fmtUsd(s.total_value_usd)}</div></div>
        <div class="kpi"><div class="kpi-label">Weight</div><div class="kpi-value">${fmtTonnes(s.total_weight_kg)}</div></div>
        <div class="kpi"><div class="kpi-label">Purchasers</div><div class="kpi-value">${fmtNum(s.unique_buyers)}</div></div>
        <div class="kpi"><div class="kpi-label">Suppliers</div><div class="kpi-value">${fmtNum(s.unique_suppliers)}</div></div>
        <div class="kpi"><div class="kpi-label">Species</div><div class="kpi-value">${fmtNum(s.unique_species ?? 0)}</div></div>
      </div>
      ${renderSummaryInsights(s)}
    </div>`;
}

function aiWriterLabel(): string {
  const p = state.ai?.provider;
  if (p === "host") return "Antigravity's model";
  if (p) return `${p} (${state.ai?.model})`;
  return "the Antigravity agent";
}

function aiChipTitle(): string {
  return `Adds an 'AI Insights' sheet: findings computed from the data, plus a brief written by ${aiWriterLabel()}.`;
}

function renderSummaryInsights(s: ReportSummary): string {
  const brief = s.ai_brief || [];
  const found = s.insights || [];
  if (!brief.length && !found.length) return "";
  const list = brief.length ? brief : found;
  const label = brief.length ? "AI brief" : "Key insights";
  return `
    <div class="insights">
      <div class="insights-head"><span class="ai-badge">✦ ${label}</span>
        ${
          !brief.length && s.ai_status === "pending_agent"
            ? state.canMessage
              ? `<button class="btn sm ai-btn" data-action="agent-brief" data-value="${esc(s.output_path)}">✦ Write AI brief with Antigravity</button>`
              : '<span class="muted">Ask the Antigravity agent to "write the AI brief" for this report.</span>'
            : ""
        }
      </div>
      <ul>${list.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>
      ${brief.length && found.length ? `<details><summary>Computed findings (${found.length})</summary><ul>${found.map((t) => `<li>${esc(t)}</li>`).join("")}</ul></details>` : ""}
      <div class="muted">Full findings and tables are on the workbook's "AI Insights" sheet.</div>
    </div>`;
}

function renderReportRows(): string {
  const q = state.reportsFilter.trim().toLowerCase();
  const rows = state.reports.filter((r) => !q || r.name.toLowerCase().includes(q));
  const html = rows.length
    ? rows
        .map(
          (r) => `
      <tr class="${state.preview?.path === r.path ? "current" : ""}">
        <td class="wrap"><strong>${esc(r.name)}</strong></td>
        <td class="num">${fmtBytes(r.size_bytes)}</td>
        <td>${esc(fmtLocalTime(r.modified_utc))}</td>
        <td class="row-actions">
          <button class="btn sm" data-action="open" data-value="${esc(r.path)}">Open</button>
          <button class="btn sm" data-action="preview" data-value="${esc(r.path)}">Preview</button>
          <button class="btn sm" data-action="reveal" data-value="${esc(r.path)}" title="Show in folder">Folder</button>
        </td>
      </tr>`
        )
        .join("")
    : `<tr><td colspan="4" class="muted">${state.reports.length ? "No reports match." : "No reports yet. Generate one in the Report Studio."}</td></tr>`;
  patch("reports-body", html);
  return html;
}

function fmtCell(val: Cell, header: string): { text: string; num: boolean } {
  if (typeof val === "number") {
    if (/share|%/i.test(header) && Math.abs(val) <= 1) return { text: (val * 100).toFixed(1) + "%", num: true };
    if (/\$|usd|value|price/i.test(header)) {
      return { text: val.toLocaleString("en-US", { maximumFractionDigits: 2, minimumFractionDigits: Number.isInteger(val) ? 0 : 2 }), num: true };
    }
    return { text: val.toLocaleString("en-US", { maximumFractionDigits: 2 }), num: true };
  }
  return { text: String(val ?? ""), num: false };
}

function renderPreviewRows(): string {
  if (!state.preview) return "";
  const sheet = state.preview.sheets[state.previewSheet];
  const headers = sheet?.headers || [];
  const q = state.previewFilter.trim().toLowerCase();
  const rows = (sheet?.rows || []).filter((row) => !q || row.some((c) => String(c ?? "").toLowerCase().includes(q)));
  const html = rows.length
    ? rows
        .map(
          (r) =>
            `<tr>${r
              .map((c, i) => {
                const { text, num } = fmtCell(c, headers[i] || "");
                return `<td class="${num ? "num" : ""}">${esc(text)}</td>`;
              })
              .join("")}</tr>`
        )
        .join("")
    : `<tr><td colspan="${Math.max(1, headers.length)}" class="muted">No matching rows.</td></tr>`;
  patch("preview-body", html);
  const total = sheet?.total_rows ?? sheet?.rows.length ?? 0;
  const count = document.getElementById("preview-count");
  if (count) {
    count.textContent = q
      ? `${rows.length} matching`
      : total > (sheet?.rows.length || 0)
        ? `First ${sheet?.rows.length} of ${fmtNum(total)} rows`
        : `${fmtNum(total)} rows`;
  }
  return html;
}

function renderReportsTab(): string {
  let previewHtml = "";
  if (state.previewLoading) {
    previewHtml = `<section class="card" id="preview-card"><div class="muted"><span class="spinner"></span> Loading workbook...</div></section>`;
  } else if (state.preview) {
    const sheetNames = Object.keys(state.preview.sheets);
    const sheet = state.preview.sheets[state.previewSheet];
    previewHtml = `
      <section class="card" id="preview-card">
        <div class="card-head">
          <h2 class="section-title">${esc(baseName(state.preview.path))}</h2>
          <div class="btn-group">
            <span class="muted" id="preview-count"></span>
            <button class="btn sm primary" data-action="open" data-value="${esc(state.preview.path)}">Open in Excel</button>
          </div>
        </div>
        <div class="chips sheet-tabs">
          ${sheetNames
            .map((s) => `<button class="chip ${s === state.previewSheet ? "active" : ""}" data-action="preview-sheet" data-value="${esc(s)}">${esc(s)}</button>`)
            .join("")}
        </div>
        <input id="preview-filter" class="search" type="search" data-filter="preview" placeholder="Filter rows (purchaser, supplier, species, HS code...)" value="${esc(state.previewFilter)}" />
        <div class="table-wrap tall">
          <table>
            <thead><tr>${(sheet?.headers || []).map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead>
            <tbody id="preview-body">${renderPreviewRows()}</tbody>
          </table>
        </div>
      </section>`;
  }

  return `
    <section class="card">
      <div class="card-head">
        <h2 class="section-title">Generated reports (${state.reports.length})</h2>
        <button class="btn sm" data-action="refresh-reports">Refresh</button>
      </div>
      <input class="search" type="search" data-filter="reports" placeholder="Filter by file name..." value="${esc(state.reportsFilter)}" />
      <div class="table-wrap">
        <table>
          <thead><tr><th>Workbook</th><th class="num">Size</th><th>Modified</th><th></th></tr></thead>
          <tbody id="reports-body">${renderReportRows()}</tbody>
        </table>
      </div>
    </section>
    ${previewHtml}`;
}

function renderCatalogRows(): string {
  const q = state.catalogSearch.trim().toLowerCase();
  const cats = state.hsCategories.filter(
    (c) => !q || c.label.toLowerCase().includes(q) || c.category.toLowerCase().includes(q) || c.codes.some((code) => code.includes(q))
  );
  const html =
    cats
      .map(
        (c) => `
      <tr>
        <td><strong>${esc(c.label)}</strong><div class="muted">${esc(c.category)}</div></td>
        <td class="num">${c.code_count}</td>
        <td class="wrap codes">${c.codes.map((code) => `<span class="mini-chip ${q && code.includes(q) ? "hit" : ""}">${esc(code)}</span>`).join("")}</td>
        <td><button class="btn sm" data-action="use-hs" data-value="${esc(c.codes.join(", "))}">Use</button></td>
      </tr>`
      )
      .join("") || '<tr><td colspan="4" class="muted">No matching HS categories.</td></tr>';
  patch("catalog-body", html);
  return html;
}

function renderCatalogTab(): string {
  return `
    <section class="card">
      <h2 class="section-title">Chapter 44 timber HS catalog</h2>
      <input id="catalog-search" class="search" type="search" data-filter="catalog" placeholder="Search a category or code (e.g. 4407, logs, plywood)..." value="${esc(state.catalogSearch)}" />
      <div class="table-wrap">
        <table>
          <thead><tr><th>Category</th><th class="num">Codes</th><th>6-digit HS codes</th><th></th></tr></thead>
          <tbody id="catalog-body">${renderCatalogRows()}</tbody>
        </table>
      </div>
    </section>

    <section class="card">
      <h2 class="section-title">Country groups</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Group</th><th class="num">Count</th><th>Countries</th></tr></thead>
          <tbody>
            ${
              state.countryGroups
                .map(
                  (g) => `
              <tr>
                <td><strong>${esc(g.label)}</strong><div class="muted">${esc(g.name)}</div></td>
                <td class="num">${g.count}</td>
                <td class="wrap">${esc(g.countries.map(titleCase).join(", "))}</td>
              </tr>`
                )
                .join("") || '<tr><td colspan="3" class="muted">No country groups loaded.</td></tr>'
            }
          </tbody>
        </table>
      </div>
    </section>`;
}

function render(): void {
  const root = document.getElementById("root");
  if (!root) return;

  const loggingIn = state.job?.kind === "login" && isJobActive(state.job);
  const authPill = !state.auth
    ? `<span class="pill info"><span class="pill-dot"></span>Checking session</span>`
    : state.auth.authenticated
      ? `<span class="pill ok" title="${esc(state.auth.message)}"><span class="pill-dot"></span>Connected</span>`
      : `<span class="pill warn" title="${esc(state.auth.message)}"><span class="pill-dot"></span>Signed out</span>`;
  const authButton =
    state.auth && !state.auth.authenticated
      ? `<button class="btn sm primary" data-action="sign-in" ${loggingIn ? "disabled" : ""}>${loggingIn ? "Waiting for sign-in..." : "Sign in"}</button>`
      : `<button class="btn sm" data-action="refresh-auth">Recheck</button>`;
  const autoPill = state.signIn?.auto_login
    ? `<span class="pill ok subtle" title="Signs in by itself when the session expires">Auto sign-in on</span>`
    : "";

  const authBanner =
    state.auth && !state.auth.authenticated && !loggingIn
      ? `<div class="banner warn"><div><strong>Signed out of GlobalWits.</strong> ${
          state.signIn?.auto_login
            ? "Click <em>Sign in</em> to sign in automatically with your saved login."
            : "Click <em>Sign in</em> to log in in a browser window, or save your login under <em>Sign-in settings</em> so it happens automatically."
        }</div></div>`
      : "";

  const tab =
    state.activeTab === "studio" ? renderStudioTab() : state.activeTab === "reports" ? renderReportsTab() : renderCatalogTab();

  // Keep whichever text box has focus focused across the re-render.
  const focused = document.activeElement as HTMLInputElement | null;
  const focusId = focused?.id;
  const caret = focused && "selectionStart" in focused ? focused.selectionStart : null;

  root.innerHTML = `
    <div class="app-shell">
      <header class="topbar">
        <div class="brand">
          <div class="brand-mark" aria-hidden="true">GW</div>
          <div>
            <h1>GlobalWits Report Studio</h1>
            <div class="brand-sub">APP Timber · GTIS6.0 trade reports</div>
          </div>
        </div>
        <div class="status-row">${authPill}${autoPill}${authButton}
          <button class="btn sm" data-action="toggle-settings" aria-expanded="${state.settingsOpen}">Sign-in settings</button>
        </div>
      </header>

      ${authBanner}
      ${state.settingsOpen ? renderSettings() : ""}
      <div id="banner-slot">${renderBanner()}</div>
      <div id="job-panel"></div>

      <nav class="tabs" role="tablist">
        <button class="tab-btn ${state.activeTab === "studio" ? "active" : ""}" data-action="tab" data-value="studio" role="tab">Report Studio</button>
        <button class="tab-btn ${state.activeTab === "reports" ? "active" : ""}" data-action="tab" data-value="reports" role="tab">Reports <span class="count">${state.reports.length}</span></button>
        <button class="tab-btn ${state.activeTab === "catalog" ? "active" : ""}" data-action="tab" data-value="catalog" role="tab">HS catalog &amp; countries</button>
      </nav>

      <main>${tab}</main>
    </div>`;

  renderJobPanel();
  if (state.activeTab === "reports") renderPreviewRows();

  if (focusId) {
    const el = document.getElementById(focusId) as HTMLInputElement | null;
    if (el) {
      el.focus();
      if (caret !== null && typeof el.setSelectionRange === "function") {
        try {
          el.setSelectionRange(caret, caret);
        } catch {
          // number/date inputs don't support selection ranges
        }
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Events (delegated once on #root, so re-renders never need rebinding)
// ---------------------------------------------------------------------------

function handleAction(action: string, value: string): void {
  switch (action) {
    case "tab":
      state.activeTab = value as AppState["activeTab"];
      render();
      break;
    case "select-template": {
      const tmpl = state.templates.find((t) => t.name === value);
      if (tmpl) {
        loadTemplateIntoForm(tmpl);
        state.confirmDelete = "";
        render();
      }
      break;
    }
    case "scope":
      state.form.scope = value;
      renderScope();
      renderRunSummary();
      break;
    case "run":
      void runReport();
      break;
    case "cancel-job":
      void cancelJob();
      break;
    case "dismiss-job":
      state.job = null;
      state.jobLogOpen = false;
      patch("job-panel", "");
      break;
    case "toggle-log":
      state.jobLogOpen = !state.jobLogOpen;
      if (state.jobLogOpen && state.job) {
        void callServer("globalwits_job_status", { job_id: state.job.job_id, include_log: true }).then((snap) => {
          if (snap && snap.ok !== false && state.job && snap.job_id === state.job.job_id) {
            state.job = snap as unknown as JobInfo;
          }
          renderJobPanel();
        });
      }
      renderJobPanel();
      break;
    case "save":
      void saveTemplate();
      break;
    case "chat":
      void sendSummaryToChat();
      break;
    case "sign-in":
      void startLogin();
      break;
    case "refresh-auth":
      void refreshAuth();
      break;
    case "refresh-reports":
      void refreshReports();
      break;
    case "preview":
      void openPreview(value);
      break;
    case "open":
      void openFile(value, false);
      break;
    case "reveal":
      void openFile(value, true);
      break;
    case "preview-sheet":
      state.previewSheet = value;
      render();
      break;
    case "use-hs":
      state.form.hs_codes = value;
      state.activeTab = "studio";
      render();
      break;
    case "agent-brief":
      void askAgentForBrief(value);
      break;
    case "new-report":
      startBlankReport();
      state.activeTab = "studio";
      render();
      document.getElementById("f-title")?.focus();
      break;
    case "delete-selected":
      state.confirmDelete = "selected";
      render();
      break;
    case "delete-all":
      state.confirmDelete = "all";
      render();
      break;
    case "cancel-delete":
      state.confirmDelete = "";
      render();
      break;
    case "delete-selected-confirm":
      void deleteTemplates("selected");
      break;
    case "delete-all-confirm":
      void deleteTemplates("all");
      break;
    case "restore-templates":
      void restoreTemplates(value);
      break;
    case "toggle-settings":
      state.settingsOpen = !state.settingsOpen;
      render();
      if (state.settingsOpen) document.getElementById("cred-user")?.focus();
      break;
    case "save-creds":
      void saveCredentials();
      break;
    case "clear-creds":
      void clearCredentials();
      break;
    case "dismiss-banner":
      state.banner = null;
      patch("banner-slot", "");
      break;
  }
}

const NUMERIC_FIELDS = new Set(["limit", "top_n"]);
/** Fields whose change alters the form's layout (show/hide sections), so they need a full re-render. */
const STRUCTURAL_FIELDS = new Set(["date_window", "split_by", "origin_group", "destination_group", "limit"]);

function handleFieldChange(el: HTMLInputElement | HTMLSelectElement, committed: boolean): void {
  const key = el.dataset.field as keyof FormState;
  const form = state.form as unknown as Record<string, unknown>;
  if (el instanceof HTMLInputElement && el.type === "checkbox") {
    form[key] = el.checked;
  } else if (NUMERIC_FIELDS.has(key)) {
    form[key] = Number(el.value) || 0;
  } else {
    form[key] = el.value;
  }

  if (key === "origin_countries" || key === "destination_countries" || STRUCTURAL_FIELDS.has(key)) normalizeScope();

  if (committed && STRUCTURAL_FIELDS.has(key)) {
    render();
    return;
  }
  // A text box's blur-time "change" adds nothing over its "input" events. Re-rendering here would
  // replace the chips/buttons mid-click (blur fires between mousedown and click) and swallow it.
  const isTextBox = el instanceof HTMLInputElement && el.type !== "checkbox";
  if (committed && isTextBox) return;
  if (key === "hs_codes" || key === "hs_expand_4digit") renderHsHint();
  renderScope();
  renderRunSummary();
}

function bindRootEvents(root: HTMLElement): void {
  root.addEventListener("click", (e) => {
    const target = (e.target as HTMLElement).closest<HTMLElement>("[data-action]");
    if (!target || (target as HTMLButtonElement).disabled) return;
    handleAction(target.dataset.action!, target.dataset.value || "");
  });

  root.addEventListener("input", (e) => {
    const el = e.target as HTMLInputElement;
    if (el.dataset.field && el.type !== "checkbox" && el.tagName !== "SELECT") handleFieldChange(el, false);
    if (el.dataset.filter === "reports") {
      state.reportsFilter = el.value;
      renderReportRows();
    } else if (el.dataset.filter === "preview") {
      state.previewFilter = el.value;
      renderPreviewRows();
    } else if (el.dataset.filter === "catalog") {
      state.catalogSearch = el.value;
      renderCatalogRows();
    }
  });

  root.addEventListener("change", (e) => {
    const el = e.target as HTMLInputElement | HTMLSelectElement;
    if (el.dataset.field) handleFieldChange(el, true);
    if (el instanceof HTMLInputElement && el.dataset.view) {
      const id = el.dataset.view;
      state.form.output_views = el.checked
        ? [...state.form.output_views.filter((v) => v !== id), id]
        : state.form.output_views.filter((v) => v !== id);
      renderRunSummary();
    }
  });

  root.addEventListener("keydown", (e) => {
    const t = e.target as HTMLElement;
    if (e.key === "Enter" && (t.id === "cred-pass" || t.id === "cred-user")) {
      e.preventDefault();
      void saveCredentials();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && state.activeTab === "studio" && !isJobActive(state.job)) {
      e.preventDefault();
      void runReport();
    }
  });
}

// ---------------------------------------------------------------------------
// Standalone demo data (when opened outside an MCP host, e.g. `npm run dev`)
// ---------------------------------------------------------------------------

function seedStandaloneDemo(): void {
  state.auth = {
    authenticated: true,
    storage_state_exists: true,
    portal_url: "https://g4.globalwits.cn/tradesearch/index",
    message: "Standalone browser preview mode.",
  };
  const t = (name: string, title: string, hs: string[], o: string, d: string, split: string): ReportTemplate => ({
    name,
    title,
    description: "",
    date_window: "last_6_months",
    hs_codes: hs,
    origin_group: o,
    destination_group: d,
    split_by: split,
    split_output_mode: "separate_files",
  });
  state.templates = [
    t("logs_to_sea", "Logs to SEA", ["4403"], "logs_origins", "sea", "destination_country"),
    t("eu_sawn_timber_to_sea", "EU Sawn Timber to SEA", ["4407"], "eu_timber", "sea", "destination_country"),
    t("us_hardwood_sawn_to_sea", "US Hardwood Sawn Timber to SEA", ["440791", "440792", "440795"], "us_canada", "sea", "destination_country"),
    t("sea_export_to_eu", "SEA Export to EU", ["4409", "4418"], "sea", "eu_timber", "origin_country"),
  ];
  state.countryGroups = [
    { name: "sea", label: "Southeast Asia", count: 4, countries: ["INDONESIA", "MALAYSIA", "THAILAND", "VIETNAM"] },
    { name: "eu_timber", label: "Europe & Canada Timber", count: 5, countries: ["AUSTRIA", "BELGIUM", "GERMANY", "FRANCE", "UNITED KINGDOM"] },
    { name: "logs_origins", label: "Global Logs Origins", count: 5, countries: ["AUSTRIA", "BRAZIL", "GERMANY", "NEW ZEALAND", "UNITED STATES"] },
    { name: "us_canada", label: "North America", count: 2, countries: ["CANADA", "UNITED STATES"] },
  ];
  state.hsCategories = [
    { category: "logs", label: "Rough Logs", code_count: 5, codes: ["440321", "440325", "440342", "440391", "440399"] },
    { category: "sawn_timber", label: "Sawn Timber & Lumber", code_count: 6, codes: ["440711", "440723", "440791", "440792", "440795", "440799"] },
    { category: "veneer", label: "Veneer Sheets", code_count: 4, codes: ["440810", "440831", "440839", "440890"] },
  ];
  state.lastSummaries = [
    {
      output_path: "reports/2026-12-09/logs_to_sea_ID_084032.xlsx",
      title: "Logs to SEA (ID)",
      total_shipments: 100,
      total_value_usd: 1496199.3,
      total_weight_kg: 148152.82,
      unique_buyers: 18,
      unique_suppliers: 22,
      unique_species: 7,
      unique_hs_codes: 9,
      date_range: "2026-06-12 to 2026-11-30",
      sheets: [],
      ai_status: "ok",
      ai_brief: [
        "Trade value fell 3% in the recent half, driven by BBS Baja cutting purchases by $794K.",
        "13 new purchasers appeared, led by Hutan Makmur Indonesia at $277K.",
        "Oak veneer holds a median 3.95 $/kg; 13 shipments are priced far off the species median.",
      ],
      insights: [
        "14 purchasers went quiet in the recent half (previously $207K).",
        "93% of shipments have no weight, so $/kg covers only the rest.",
      ],
    },
  ];
  state.signIn = { auto_login: true, source: "credential_store", username: "tr•••1" };
  state.ai = { provider: "gemini", model: "gemini-2.5-flash" };
  state.deletedBatches = [{ batch_id: "demo", templates: ["old_template"] }];
  loadTemplateIntoForm(state.templates[0]);
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

async function boot(): Promise<void> {
  const root = document.getElementById("root");
  if (root) bindRootEvents(root);

  // Register MCP App handlers BEFORE connect() so no notification is missed
  app.ontoolresult = (result) => {
    hydrateFromPayload(parseToolResult(result));
    render();
  };
  app.onhostcontextchanged = (ctx) => {
    if (ctx.theme) applyDocumentTheme(ctx.theme);
    if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  };

  render();

  // Only attempt the MCP host handshake when embedded in an iframe (Antigravity host)
  if (window.parent && window.parent !== window) {
    try {
      await app.connect();
      state.connected = true;
      const ctx = app.getHostContext();
      if (ctx?.theme) applyDocumentTheme(ctx.theme);
      if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
      const caps = app.getHostCapabilities();
      state.canMessage = Boolean(caps?.message);
      state.canUpdateContext = Boolean(caps?.updateModelContext);
      render();
      return;
    } catch {
      // Fall through to standalone preview mode
    }
  }

  seedStandaloneDemo();
  render();
}

void boot();
