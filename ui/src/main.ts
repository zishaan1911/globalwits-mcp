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

interface EmailStatus {
  configured: boolean;
  sender: string | null;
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
  top_n?: number;
  recipients?: string[];
  cc?: string[];
  split_recipients?: Record<string, string[]>;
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

interface ScheduleItem {
  id: string;
  name: string;
  template_name: string;
  frequency: string;
  weekday: number;
  day: number;
  month: number;
  time: string;
  date_window: string;
  recipients: string[];
  cc: string[];
  split_recipients: Record<string, string[]>;
  enabled: boolean;
  description: string;
  next_run_at: string | null;
  last_run_at: string | null;
  last_status: string | null;
  last_message: string | null;
}

interface ContactGroup {
  id: string;
  name: string;
  emails: string[];
  notes: string;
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
  { id: "yoy", label: "YoY Comparison" },
  { id: "shipments", label: "Shipments" },
];

const DEFAULT_VIEWS = ALL_OUTPUT_VIEWS.map((v) => v.id);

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

const FREQUENCIES = ["daily", "weekly", "monthly", "quarterly", "yearly"];
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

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
  top_n: 25,
  recipients: [],
  cc: [],
  split_recipients: {},
};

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
  top_n: number;
  output_views: string[];
  recipients: string;
  cc: string;
  split_recipients: string;
}

interface ScheduleFormState {
  id: string | null;
  name: string;
  template_name: string;
  frequency: string;
  weekday: number;
  day_of_month: number;
  month_of_year: number;
  time_hhmm: string;
  date_window: string;
  recipients: string;
  cc: string;
  split_recipients: string;
  enabled: boolean;
}

interface ContactFormState {
  id: string | null;
  name: string;
  emails: string;
  notes: string;
}

interface Banner {
  kind: "ok" | "warn" | "error";
  text: string;
}

interface AppState {
  activeTab: "studio" | "reports" | "schedules" | "contacts";
  connected: boolean;
  canMessage: boolean;
  auth: AuthStatus | null;
  signIn: SignInInfo | null;
  email: EmailStatus | null;
  ai: { provider: string | null; model: string | null } | null;
  templates: ReportTemplate[];
  countryGroups: CountryGroup[];
  hsCategories: HSCategorySummary[];
  reports: ReportFileEntry[];
  schedules: ScheduleItem[];
  contacts: ContactGroup[];
  selectedTemplateName: string;
  form: FormState;
  hsPickerOpen: boolean;
  hsPickerSearch: string;
  job: JobInfo | null;
  jobLogOpen: boolean;
  saving: boolean;
  banner: Banner | null;
  settingsOpen: boolean;
  savingCreds: boolean;
  confirmDeleteTemplate: boolean;
  confirmDeleteReport: string;
  emailReportPath: string;
  emailReportTo: string;
  emailReportCc: string;
  emailReportNote: string;
  sendingEmail: boolean;
  lastSummaries: ReportSummary[];
  preview: WorkbookPreview | null;
  previewSheet: string;
  previewFilter: string;
  previewLoading: boolean;
  reportsFilter: string;
  scheduleFormOpen: boolean;
  scheduleForm: ScheduleFormState;
  savingSchedule: boolean;
  contactFormOpen: boolean;
  contactForm: ContactFormState;
  savingContact: boolean;
}

const app = new App({ name: "GlobalWits Report Studio", version: "2.0.0" });

const state: AppState = {
  activeTab: "studio",
  connected: false,
  canMessage: false,
  auth: null,
  signIn: null,
  email: null,
  ai: null,
  templates: [],
  countryGroups: [],
  hsCategories: [],
  reports: [],
  schedules: [],
  contacts: [],
  selectedTemplateName: "",
  form: {
    name: "",
    title: "New report",
    description: "",
    date_window: "last_6_months",
    start_date: "",
    end_date: "",
    hs_codes: "",
    buyer: "",
    supplier: "",
    origin_group: "",
    origin_countries: "",
    destination_group: "",
    destination_countries: "",
    split_by: "none",
    split_output_mode: "separate_files",
    scope: "ALL",
    classify_species: true,
    ai_insights: true,
    show_browser: true,
    top_n: 25,
    output_views: [...DEFAULT_VIEWS],
    recipients: "",
    cc: "",
    split_recipients: "",
  },
  hsPickerOpen: false,
  hsPickerSearch: "",
  job: null,
  jobLogOpen: false,
  saving: false,
  banner: null,
  settingsOpen: false,
  savingCreds: false,
  confirmDeleteTemplate: false,
  confirmDeleteReport: "",
  emailReportPath: "",
  emailReportTo: "",
  emailReportCc: "",
  emailReportNote: "",
  sendingEmail: false,
  lastSummaries: [],
  preview: null,
  previewSheet: "",
  previewFilter: "",
  previewLoading: false,
  reportsFilter: "",
  scheduleFormOpen: false,
  scheduleForm: {
    id: null,
    name: "",
    template_name: "",
    frequency: "monthly",
    weekday: 0,
    day_of_month: 1,
    month_of_year: 1,
    time_hhmm: "07:00",
    date_window: "auto",
    recipients: "",
    cc: "",
    split_recipients: "",
    enabled: true,
  },
  savingSchedule: false,
  contactFormOpen: false,
  contactForm: { id: null, name: "", emails: "", notes: "" },
  savingContact: false,
};

let pollTimer: number | null = null;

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
  if (!Number.isFinite(n)) return "$0";
  if (n >= 1_000_000) return `$${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `$${(n / 1_000).toFixed(1)}K`;
  return `$${n.toFixed(0)}`;
}

function fmtNum(n: number): string {
  return Number.isFinite(n) ? n.toLocaleString("en-US") : "0";
}

function fmtTonnes(kg: number): string {
  if (!Number.isFinite(kg) || kg <= 0) return "0 t";
  return `${(kg / 1000).toLocaleString("en-US", { maximumFractionDigits: 1 })} t`;
}

function fmtBytes(b: number): string {
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  return `${(b / (1024 * 1024)).toFixed(2)} MB`;
}

function fmtLocalTime(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function fmtDuration(sec: number): string {
  const s = Math.max(0, Math.round(sec));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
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

function splitToText(m?: Record<string, string[]>): string {
  return Object.entries(m || {})
    .map(([k, v]) => `${k}: ${v.join(", ")}`)
    .join("\n");
}

function parseSplitText(text: string): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const line of text.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || !trimmed.includes(":")) continue;
    const idx = trimmed.indexOf(":");
    const key = trimmed.slice(0, idx).trim().toUpperCase();
    const vals = splitList(trimmed.slice(idx + 1), /[,;]+/);
    if (key && vals.length) out[key] = vals;
  }
  return out;
}

function appendEmails(current: string, toAdd: string[]): string {
  const existing = splitList(current, /[,;\n]+/);
  const seen = new Set(existing.map((e) => e.toLowerCase()));
  for (const e of toAdd) {
    if (!seen.has(e.toLowerCase())) {
      existing.push(e);
      seen.add(e.toLowerCase());
    }
  }
  return existing.join(", ");
}

function baseName(path: string): string {
  return path.split(/[\\/]/).pop() || path;
}

function windowLabel(id: string): string {
  if (id === "auto") return "Auto (matches frequency)";
  return DATE_WINDOWS.find((w) => w.id === id)?.label || id;
}

function groupByName(name: string): CountryGroup | undefined {
  return state.countryGroups.find((g) => g.name === name);
}

function routeCountries(group: string, extra: string): string[] {
  const fromGroup = groupByName(group)?.countries || [];
  const fromExtra = splitList(extra).map((c) => c.toUpperCase());
  return Array.from(new Set([...fromGroup, ...fromExtra]));
}

function scopeCountries(): string[] {
  if (state.form.split_by === "destination_country") {
    return routeCountries(state.form.destination_group, state.form.destination_countries);
  }
  if (state.form.split_by === "origin_country") {
    return routeCountries(state.form.origin_group, state.form.origin_countries);
  }
  return [];
}

function normalizeScope(): void {
  const list = scopeCountries();
  if (state.form.split_by === "none" || list.length === 0) {
    state.form.scope = "ALL";
  } else if (state.form.scope !== "ALL" && !list.includes(state.form.scope)) {
    state.form.scope = "ALL";
  }
}

function hsCodeHint(token: string): string {
  if (token.length === 4) {
    const matches = state.hsCategories.flatMap((c) => c.codes).filter((code) => code.startsWith(token));
    if (matches.length) return `${token} → ${matches.length} codes`;
  }
  return token;
}

function routeSideLabel(group: string, extra: string): string {
  const g = groupByName(group);
  const extras = splitList(extra).map(titleCase);
  if (g && extras.length) return `${g.label} + ${extras.length}`;
  if (g) return g.label;
  if (extras.length) return extras.join(", ");
  return "Any";
}

function slugify(text: string): string {
  return text.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 48);
}

function loadTemplateIntoForm(tmpl: ReportTemplate): void {
  state.selectedTemplateName = tmpl.name;
  state.confirmDeleteTemplate = false;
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
    top_n: tmpl.top_n || 25,
    output_views: (tmpl.output_views || []).filter((v) => DEFAULT_VIEWS.includes(v)).length
      ? (tmpl.output_views || []).filter((v) => DEFAULT_VIEWS.includes(v))
      : [...DEFAULT_VIEWS],
    recipients: (tmpl.recipients || []).join(", "),
    cc: (tmpl.cc || []).join(", "),
    split_recipients: splitToText(tmpl.split_recipients),
  };
  normalizeScope();
}

function startBlankReport(): void {
  loadTemplateIntoForm(BLANK_TEMPLATE);
  state.selectedTemplateName = "";
  state.lastSummaries = [];
}

function validateForm(): string | null {
  const f = state.form;
  const hasFilter =
    splitList(f.hs_codes, /[,\s]+/).length > 0 ||
    f.buyer.trim() !== "" ||
    f.supplier.trim() !== "" ||
    routeCountries(f.origin_group, f.origin_countries).length > 0 ||
    routeCountries(f.destination_group, f.destination_countries).length > 0;
  if (!hasFilter) return "Add at least one filter (HS code, country, purchaser, or supplier).";
  if (f.date_window === "custom" && (!f.start_date || !f.end_date)) {
    return "Pick both a start date and an end date.";
  }
  if (f.output_views.length === 0) return "Select at least one workbook sheet.";
  return null;
}

function buildRunArgs(): Record<string, unknown> {
  const f = state.form;
  const args: Record<string, unknown> = {
    title: f.title.trim() || "Trade Report",
    hs_codes: splitList(f.hs_codes, /[,\s]+/),
    hs_expand_4digit: true,
    hs_auto_expand_to_8: true,
    date_window: f.date_window,
    classify_species: f.classify_species,
    ai_insights: f.ai_insights,
    show_browser: f.show_browser,
    top_n: Math.max(3, Math.min(100, Number(f.top_n) || 25)),
    output_views: f.output_views,
  };
  if (f.date_window === "custom") {
    args.start_date = f.start_date;
    args.end_date = f.end_date;
  }
  if (f.buyer.trim()) args.buyer = f.buyer.trim();
  if (f.supplier.trim()) args.supplier = f.supplier.trim();

  if (f.split_by === "destination_country" && f.scope !== "ALL") {
    args.destination_countries = [f.scope];
    if (f.origin_group) args.origin_group = f.origin_group;
    const extraOrig = splitList(f.origin_countries).map((c) => c.toUpperCase());
    if (extraOrig.length) args.origin_countries = extraOrig;
    args.split_by = "none";
  } else if (f.split_by === "origin_country" && f.scope !== "ALL") {
    args.origin_countries = [f.scope];
    if (f.destination_group) args.destination_group = f.destination_group;
    const extraDest = splitList(f.destination_countries).map((c) => c.toUpperCase());
    if (extraDest.length) args.destination_countries = extraDest;
    args.split_by = "none";
  } else {
    if (f.origin_group) args.origin_group = f.origin_group;
    const extraOrig = splitList(f.origin_countries).map((c) => c.toUpperCase());
    if (extraOrig.length) args.origin_countries = extraOrig;
    if (f.destination_group) args.destination_group = f.destination_group;
    const extraDest = splitList(f.destination_countries).map((c) => c.toUpperCase());
    if (extraDest.length) args.destination_countries = extraDest;
    args.split_by = f.split_by;
    if (f.split_by !== "none") args.split_output_mode = f.split_output_mode;
  }

  const toList = splitList(f.recipients, /[,;\n]+/);
  const ccList = splitList(f.cc, /[,;\n]+/);
  const splitMap = parseSplitText(f.split_recipients);
  if (toList.length) args.email_to = toList;
  if (ccList.length) args.email_cc = ccList;
  if (Object.keys(splitMap).length) args.split_recipients = splitMap;

  return args;
}

// ---------------------------------------------------------------------------
// Server communication
// ---------------------------------------------------------------------------

function parseToolResult(res: unknown): Record<string, unknown> | null {
  if (!res || typeof res !== "object") return null;
  const r = res as Record<string, unknown>;
  if (r.structuredContent && typeof r.structuredContent === "object") {
    return r.structuredContent as Record<string, unknown>;
  }
  const content = r.content as Array<{ type?: string; text?: string }> | undefined;
  const textBlock = content?.find((c) => c.type === "text" && typeof c.text === "string");
  if (textBlock?.text) {
    try {
      return JSON.parse(textBlock.text) as Record<string, unknown>;
    } catch {
      return { ok: !r.isError, message: textBlock.text };
    }
  }
  return r;
}

async function callServer(name: string, args: Record<string, unknown> = {}): Promise<Record<string, unknown> | null> {
  if (!state.connected) {
    setBanner("warn", "Standalone preview mode — open the Studio inside Antigravity to execute live actions.");
    return null;
  }
  const res = await app.callServerTool({ name, arguments: args });
  return parseToolResult(res);
}

function hydrateFromPayload(payload: Record<string, unknown> | null): void {
  if (!payload) return;
  if (payload.auth_status) state.auth = payload.auth_status as AuthStatus;
  if (payload.sign_in) state.signIn = payload.sign_in as SignInInfo;
  if (payload.email) state.email = payload.email as EmailStatus;
  if (payload.ai) state.ai = payload.ai as AppState["ai"];
  if (Array.isArray(payload.country_groups)) state.countryGroups = payload.country_groups as CountryGroup[];
  if (Array.isArray(payload.hs_categories)) state.hsCategories = payload.hs_categories as HSCategorySummary[];
  if (Array.isArray(payload.reports)) state.reports = payload.reports as ReportFileEntry[];
  if (Array.isArray(payload.schedules)) state.schedules = payload.schedules as ScheduleItem[];
  if (Array.isArray(payload.contacts)) state.contacts = payload.contacts as ContactGroup[];
  if (Array.isArray(payload.templates)) {
    state.templates = payload.templates as ReportTemplate[];
    if (!state.selectedTemplateName && state.templates.length > 0) {
      loadTemplateIntoForm(orderedTemplates()[0]);
    }
  }
  if (Array.isArray(payload.jobs)) {
    const active = (payload.jobs as JobInfo[]).find((j) => j.status === "running" || j.status === "queued");
    if (active && !state.job) void watchJob(active);
  }
}

async function refreshReports(): Promise<void> {
  const data = await callServer("globalwits_list_reports", { limit: 50 });
  if (data && Array.isArray(data.reports)) {
    state.reports = data.reports as ReportFileEntry[];
    render();
  }
}

async function refreshSchedules(): Promise<void> {
  const data = await callServer("globalwits_app_list_schedules");
  if (data && Array.isArray(data.schedules)) {
    state.schedules = data.schedules as ScheduleItem[];
    render();
  }
}

async function refreshContacts(): Promise<void> {
  const data = await callServer("globalwits_app_list_contacts");
  if (data && Array.isArray(data.contacts)) {
    state.contacts = data.contacts as ContactGroup[];
    render();
  }
}

function jobElapsedSec(job: JobInfo): number {
  const start = Date.parse(job.started_at || job.created_at);
  const end = job.finished_at ? Date.parse(job.finished_at) : Date.now();
  return Number.isNaN(start) ? 0 : Math.max(0, (end - start) / 1000);
}

function isJobActive(job: JobInfo | null): boolean {
  return Boolean(job && (job.status === "queued" || job.status === "running"));
}

async function watchJob(initial: JobInfo): Promise<void> {
  state.job = initial;
  render();
  if (pollTimer !== null) window.clearTimeout(pollTimer);

  const poll = async (): Promise<void> => {
    if (!state.job || !isJobActive(state.job)) return;
    try {
      const data = await callServer("globalwits_job_status", { job_id: state.job.job_id, include_log: true });
      if (data && data.status) {
        state.job = data as unknown as JobInfo;
        renderJobPanel();
        if (!isJobActive(state.job)) {
          await onJobFinished(state.job);
          return;
        }
      }
    } catch {
      // Transient poll failure; keep trying.
    }
    pollTimer = window.setTimeout(() => void poll(), 2000);
  };
  pollTimer = window.setTimeout(() => void poll(), 1200);
}

async function onJobFinished(job: JobInfo): Promise<void> {
  if (job.kind === "login") {
    const data = await callServer("globalwits_auth_status");
    if (data && typeof data.authenticated === "boolean") state.auth = data as unknown as AuthStatus;
    if (job.status === "completed") setBanner("ok", "Signed in to GlobalWits.");
    else if (job.error) setBanner("error", job.error);
    render();
    return;
  }

  if (job.status === "completed" && job.result) {
    const res = job.result;
    const sums = Array.isArray(res.summaries)
      ? (res.summaries as ReportSummary[])
      : res.summary
        ? [res.summary as ReportSummary]
        : [];
    state.lastSummaries = sums;
    const emailed = Array.isArray(res.emailed_to) ? (res.emailed_to as string[]) : [];
    const emailNote = emailed.length ? ` · Emailed to ${emailed.join(", ")}` : "";
    setBanner("ok", `Generated ${sums.length || 1} workbook(s).${emailNote}`, false);
    await refreshReports();
  } else if (job.status === "failed") {
    setBanner("error", job.error || "Report failed.");
  } else if (job.status === "cancelled") {
    setBanner("warn", "Job cancelled.");
  }
  render();
}

async function runReport(): Promise<void> {
  const err = validateForm();
  if (err) {
    setBanner("error", err);
    return;
  }
  state.banner = null;
  const data = await callServer("globalwits_start_report", buildRunArgs());
  if (!data) return;
  if (data.ok === false) {
    setBanner("error", String(data.message || "Could not start report."));
    return;
  }
  await watchJob(data as unknown as JobInfo);
}

async function startLogin(): Promise<void> {
  const data = await callServer("globalwits_start_login");
  if (!data) return;
  if (data.ok === false) {
    setBanner("error", String(data.message || "Could not start sign-in."));
    return;
  }
  await watchJob(data as unknown as JobInfo);
}

async function cancelJob(): Promise<void> {
  if (!state.job) return;
  await callServer("globalwits_cancel_job", { job_id: state.job.job_id });
}

async function saveTemplate(): Promise<void> {
  const f = state.form;
  const name = state.selectedTemplateName || slugify(f.title);
  if (!name) {
    setBanner("error", "Enter a report title before saving.");
    return;
  }
  state.saving = true;
  render();
  try {
    const res = await callServer("globalwits_app_save_template", {
      name,
      title: f.title.trim() || name,
      description: f.description.trim(),
      date_window: f.date_window,
      start_date: f.date_window === "custom" ? f.start_date || null : null,
      end_date: f.date_window === "custom" ? f.end_date || null : null,
      hs_codes: splitList(f.hs_codes, /[,\s]+/),
      buyer: f.buyer.trim() || null,
      supplier: f.supplier.trim() || null,
      origin_group: f.origin_group || null,
      origin_countries: splitList(f.origin_countries).map((c) => c.toUpperCase()),
      destination_group: f.destination_group || null,
      destination_countries: splitList(f.destination_countries).map((c) => c.toUpperCase()),
      split_by: f.split_by,
      split_output_mode: f.split_output_mode,
      output_views: f.output_views,
      classify_species: f.classify_species,
      ai_insights: f.ai_insights,
      top_n: Math.max(3, Math.min(100, Number(f.top_n) || 25)),
      recipients: splitList(f.recipients, /[,;\n]+/),
      cc: splitList(f.cc, /[,;\n]+/),
      split_recipients: parseSplitText(f.split_recipients),
    });
    if (res?.ok) {
      state.selectedTemplateName = String(res.name || name);
      state.form.name = state.selectedTemplateName;
      const list = await callServer("globalwits_list_templates");
      if (list && Array.isArray(list.templates)) state.templates = list.templates as ReportTemplate[];
      setBanner("ok", `Saved template "${f.title.trim() || name}".`, false);
    } else if (res) {
      setBanner("error", String(res.message || "Could not save template."), false);
    }
  } finally {
    state.saving = false;
    render();
  }
}

async function deleteSelectedTemplate(): Promise<void> {
  if (!state.selectedTemplateName) return;
  const res = await callServer("globalwits_delete_templates", { names: [state.selectedTemplateName] });
  if (res?.ok) {
    state.confirmDeleteTemplate = false;
    const list = await callServer("globalwits_list_templates");
    if (list && Array.isArray(list.templates)) state.templates = list.templates as ReportTemplate[];
    if (state.templates.length) loadTemplateIntoForm(orderedTemplates()[0]);
    else startBlankReport();
    setBanner("ok", "Template deleted.", false);
    render();
  } else if (res) {
    setBanner("error", String(res.message || "Could not delete template."));
  }
}

async function saveCredentials(): Promise<void> {
  const user = (document.getElementById("cred-user") as HTMLInputElement | null)?.value.trim() || "";
  const pass = (document.getElementById("cred-pass") as HTMLInputElement | null)?.value || "";
  if (!user || !pass) {
    setBanner("error", "Enter both username and password.");
    return;
  }
  state.savingCreds = true;
  render();
  try {
    const res = await callServer("globalwits_app_save_credentials", { username: user, password: pass, sign_in_now: true });
    if (res?.ok) {
      if (res.sign_in) state.signIn = res.sign_in as SignInInfo;
      state.settingsOpen = false;
      setBanner("ok", "Credentials saved. Signing in...", false);
      if (res.job) await watchJob(res.job as JobInfo);
    } else if (res) {
      setBanner("error", String(res.message || "Could not save credentials."), false);
    }
  } finally {
    state.savingCreds = false;
    render();
  }
}

async function clearCredentials(): Promise<void> {
  const res = await callServer("globalwits_app_clear_credentials");
  if (res?.ok) {
    if (res.sign_in) state.signIn = res.sign_in as SignInInfo;
    setBanner("ok", "Saved credentials removed.");
  }
}

async function openPreview(reportPath: string): Promise<void> {
  state.activeTab = "reports";
  state.previewLoading = true;
  state.previewFilter = "";
  render();
  try {
    const data = await callServer("globalwits_app_preview_report", { report_path: reportPath });
    if (data?.ok) {
      const sheets = (data.sheets || {}) as WorkbookPreview["sheets"];
      state.preview = { path: reportPath, sheets };
      state.previewSheet = Object.keys(sheets)[0] || "";
    } else if (data) {
      setBanner("error", String(data.message || "Could not preview workbook."), false);
    }
  } finally {
    state.previewLoading = false;
    render();
  }
}

async function openFile(path: string, reveal: boolean): Promise<void> {
  await callServer("globalwits_app_open_file", { path, reveal });
}

async function deleteReport(path: string): Promise<void> {
  const res = await callServer("globalwits_app_delete_report", { report_path: path });
  if (res?.ok) {
    state.confirmDeleteReport = "";
    if (state.preview?.path === path) state.preview = null;
    if (state.emailReportPath === path) state.emailReportPath = "";
    setBanner("ok", `Deleted ${baseName(path)}.`, false);
    await refreshReports();
  } else if (res) {
    setBanner("error", String(res.message || "Could not delete report."));
  }
}

async function sendReportEmail(): Promise<void> {
  if (!state.emailReportPath) return;
  if (!state.emailReportTo.trim()) {
    setBanner("error", "Enter at least one recipient email.");
    return;
  }
  state.sendingEmail = true;
  render();
  try {
    const res = await callServer("globalwits_app_email_report", {
      report_path: state.emailReportPath,
      to: state.emailReportTo,
      cc: state.emailReportCc,
      note: state.emailReportNote,
    });
    if (res?.ok) {
      state.emailReportPath = "";
      state.emailReportTo = "";
      state.emailReportCc = "";
      state.emailReportNote = "";
      setBanner("ok", String(res.message || "Email sent."), false);
    } else if (res) {
      setBanner("error", String(res.message || "Failed to send email."), false);
    }
  } finally {
    state.sendingEmail = false;
    render();
  }
}

async function saveSchedule(): Promise<void> {
  const sf = state.scheduleForm;
  if (!sf.name.trim() || !sf.template_name) {
    setBanner("error", "Enter a schedule name and pick a template.");
    return;
  }
  state.savingSchedule = true;
  render();
  try {
    const res = await callServer("globalwits_app_save_schedule", {
      schedule_id: sf.id,
      name: sf.name.trim(),
      template_name: sf.template_name,
      frequency: sf.frequency,
      weekday: sf.weekday,
      day_of_month: sf.day_of_month,
      month_of_year: sf.month_of_year,
      time_hhmm: sf.time_hhmm,
      date_window: sf.date_window,
      recipients: splitList(sf.recipients, /[,;\n]+/),
      cc: splitList(sf.cc, /[,;\n]+/),
      split_recipients: parseSplitText(sf.split_recipients),
      enabled: sf.enabled,
    });
    if (res?.ok) {
      state.scheduleFormOpen = false;
      setBanner("ok", "Schedule saved.", false);
      await refreshSchedules();
    } else if (res) {
      setBanner("error", String(res.message || "Could not save schedule."), false);
    }
  } finally {
    state.savingSchedule = false;
    render();
  }
}

async function toggleSchedule(id: string, enabled: boolean): Promise<void> {
  const s = state.schedules.find((x) => x.id === id);
  if (!s) return;
  const res = await callServer("globalwits_app_save_schedule", {
    schedule_id: s.id,
    name: s.name,
    template_name: s.template_name,
    frequency: s.frequency,
    weekday: s.weekday,
    day_of_month: s.day,
    month_of_year: s.month,
    time_hhmm: s.time,
    date_window: s.date_window,
    recipients: s.recipients,
    cc: s.cc,
    split_recipients: s.split_recipients,
    enabled,
  });
  if (res?.ok) await refreshSchedules();
}

async function deleteSchedule(id: string): Promise<void> {
  const res = await callServer("globalwits_app_delete_schedule", { schedule_id: id });
  if (res?.ok) {
    setBanner("ok", "Schedule deleted.", false);
    await refreshSchedules();
  }
}

async function runScheduleNow(id: string): Promise<void> {
  const res = await callServer("globalwits_app_run_schedule_now", { schedule_id: id });
  if (res?.ok && res.job) {
    await watchJob(res.job as JobInfo);
  } else if (res) {
    setBanner("error", String(res.message || "Could not run schedule."));
  }
}

async function saveContact(): Promise<void> {
  const cf = state.contactForm;
  if (!cf.name.trim() || !cf.emails.trim()) {
    setBanner("error", "Enter a group name and at least one email address.");
    return;
  }
  state.savingContact = true;
  render();
  try {
    const res = await callServer("globalwits_app_save_contact", {
      contact_id: cf.id,
      name: cf.name.trim(),
      emails: splitList(cf.emails, /[,;\n]+/),
      notes: cf.notes.trim(),
    });
    if (res?.ok) {
      state.contactFormOpen = false;
      setBanner("ok", "Contact group saved.", false);
      await refreshContacts();
    } else if (res) {
      setBanner("error", String(res.message || "Could not save contact group."), false);
    }
  } finally {
    state.savingContact = false;
    render();
  }
}

async function deleteContact(id: string): Promise<void> {
  const res = await callServer("globalwits_app_delete_contact", { contact_id: id });
  if (res?.ok) {
    setBanner("ok", "Contact group deleted.", false);
    await refreshContacts();
  }
}

async function askAgentForBrief(reportPath: string): Promise<void> {
  if (!state.canMessage) return;
  await app.sendMessage({
    role: "user",
    content: [{ type: "text", text: `Write the AI brief for the GlobalWits report at ${reportPath} and save it back into the workbook.` }],
  });
}

async function sendSummaryToChat(): Promise<void> {
  if (!state.canMessage || !state.lastSummaries.length) return;
  const text = state.lastSummaries
    .map((s) => `${s.title} (${s.date_range}): ${s.total_shipments} shipments, ${fmtUsd(s.total_value_usd)}, ${fmtTonnes(s.total_weight_kg)}`)
    .join("\n");
  await app.sendMessage({
    role: "user",
    content: [{ type: "text", text: `Analyze these GlobalWits report results:\n${text}` }],
  });
}

function orderedTemplates(): ReportTemplate[] {
  const rank = new Map(APP_TIMBER_ORDER.map((n, i) => [n, i]));
  return [...state.templates].sort((a, b) => {
    const ra = rank.has(a.name) ? rank.get(a.name)! : 999;
    const rb = rank.has(b.name) ? rank.get(b.name)! : 999;
    return ra !== rb ? ra - rb : a.title.localeCompare(b.title);
  });
}

function setBanner(kind: Banner["kind"], text: string, rerender = true): void {
  state.banner = { kind, text };
  if (rerender) render();
}

function patch(id: string, html: string): void {
  const el = document.getElementById(id);
  if (el) el.innerHTML = html;
}

// ---------------------------------------------------------------------------
// Renderers
// ---------------------------------------------------------------------------

function renderPresetPills(target: "form-to" | "form-cc" | "sched-to" | "sched-cc" | "email-to" | "email-cc"): string {
  if (!state.contacts.length) return "";
  return `
    <div class="preset-bar">
      <span class="preset-label">Address book:</span>
      ${state.contacts
        .map(
          (c) =>
            `<button type="button" class="mini-chip clickable" data-action="insert-contact" data-target="${target}" data-value="${esc(c.id)}" title="${esc(c.emails.join(", "))}">+ ${esc(c.name)}</button>`
        )
        .join("")}
    </div>`;
}

function renderBanner(): string {
  if (!state.banner) return "";
  return `
    <div class="banner ${state.banner.kind}">
      <div>${esc(state.banner.text)}</div>
      <button class="icon-btn" data-action="dismiss-banner" aria-label="Dismiss">×</button>
    </div>`;
}

function renderJobPanel(): string {
  const j = state.job;
  if (!j) {
    patch("job-panel", "");
    return "";
  }
  const active = isJobActive(j);
  const log = j.log || [];
  const html = `
    <div class="job-panel ${j.status}">
      <div class="job-head">
        <div>
          ${active ? '<span class="spinner"></span> ' : ""}
          <strong>${esc(j.label)}</strong>
          <span class="muted"> · ${esc(j.progress || j.status)} · <span class="mono">${fmtDuration(jobElapsedSec(j))}</span></span>
        </div>
        <div class="btn-group">
          ${log.length ? `<button class="btn xs" data-action="toggle-log">${state.jobLogOpen ? "Hide log" : `Log (${log.length})`}</button>` : ""}
          ${active ? `<button class="btn xs danger" data-action="cancel-job">Cancel</button>` : `<button class="btn xs" data-action="dismiss-job">Dismiss</button>`}
        </div>
      </div>
      ${j.error ? `<div class="hint danger-text">${esc(j.error)}</div>` : ""}
      ${
        state.jobLogOpen && log.length
          ? `<div class="job-log">${log.map((l) => `<div>${esc(l.at.slice(11, 19))}  ${esc(l.msg)}</div>`).join("")}</div>`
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
    slices > 1 ? (f.split_output_mode === "single_workbook" ? "1 workbook (tab set per country)" : `${slices} workbooks`) : "1 workbook";
  const toCount = splitList(f.recipients, /[,;\n]+/).length;
  const splitCount = Object.keys(parseSplitText(f.split_recipients)).length;
  const deliveryNote = splitCount
    ? ` · Email split (${splitCount} routes)`
    : toCount
      ? ` · Email to ${toCount} recipient(s)`
      : "";

  const html = problem
    ? `<div class="run-summary invalid">${esc(problem)}</div>`
    : `<div class="run-summary">
        <div><strong>${slices}</strong> ${slices === 1 ? "query" : "queries"} → ${esc(files)} <span class="muted">· Complete fetch (no row cap, monthly cache active)${esc(deliveryNote)}</span></div>
        <div class="muted mono">${esc(hs.length ? `HS ${hs.join(", ")}` : "Any HS")} · ${esc(origin)} → ${esc(dest)} · ${esc(period)}</div>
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
    html = `<div class="muted">Combined query across all selected countries.</div>`;
  } else if (list.length === 0) {
    html = `<div class="muted">Select a ${f.split_by === "origin_country" ? "origin" : "purchasing"} group or countries above.</div>`;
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

function renderHsPicker(): string {
  if (!state.hsPickerOpen) return "";
  const q = state.hsPickerSearch.trim().toLowerCase();
  const cats = state.hsCategories.filter(
    (c) => !q || c.label.toLowerCase().includes(q) || c.category.toLowerCase().includes(q) || c.codes.some((code) => code.includes(q))
  );
  return `
    <div class="inline-drawer">
      <div class="drawer-head">
        <strong style="font-size:12px">Chapter 44 Timber HS Catalog</strong>
        <button type="button" class="btn xs" data-action="toggle-hs-picker">Close</button>
      </div>
      <input id="hs-picker-search" class="search" type="search" data-filter="hs-picker" placeholder="Filter by product or code (e.g. 4407, logs, veneer)..." value="${esc(state.hsPickerSearch)}" />
      <div class="hs-picker-list">
        ${
          cats
            .map(
              (c) => `
          <div class="hs-cat-row">
            <div>
              <div style="font-weight:600;font-size:12px">${esc(c.label)} <span class="muted mono">(${c.code_count})</span></div>
              <div class="mini-chips" style="margin-top:4px">
                ${c.codes
                  .map(
                    (code) =>
                      `<button type="button" class="mini-chip clickable" data-action="add-hs" data-value="${esc(code)}">+ ${esc(code)}</button>`
                  )
                  .join("")}
              </div>
            </div>
            <button type="button" class="btn xs" data-action="add-hs" data-value="${esc(c.codes.join(", "))}">Add all</button>
          </div>`
            )
            .join("") || '<div class="muted">No matching HS categories.</div>'
        }
      </div>
    </div>`;
}

function renderSettings(): string {
  const si = state.signIn;
  const status = !si?.source
    ? "Automatic sign-in is off. Save your GlobalWits login below."
    : si.source === "env"
      ? `Using credentials from .env (${esc(si.username || "")}).`
      : `Saved login: <strong>${esc(si.username || "")}</strong> (OS credential store).`;
  return `
    <section class="card settings-card">
      <div class="card-head">
        <h2 class="section-title">Sign-in Settings</h2>
        <button class="icon-btn" data-action="toggle-settings" aria-label="Close">×</button>
      </div>
      <p class="muted" style="margin:0 0 10px">${status}</p>
      ${
        si?.source === "env"
          ? ""
          : `<form class="form-grid" autocomplete="off" onsubmit="return false">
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

  const origGroupMembers = groupByName(f.origin_group)?.countries.map(titleCase).join(", ") || "";
  const destGroupMembers = groupByName(f.destination_group)?.countries.map(titleCase).join(", ") || "";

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
          <h2 class="section-title">Latest Output (${state.lastSummaries.length})</h2>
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
          <button class="btn xs" data-action="new-report">+ New</button>
        </div>
        <div class="template-list">
          <button class="template-card new-card ${state.selectedTemplateName ? "" : "selected"}" data-action="new-report">
            <div class="t-title">+ Blank report</div>
            <div class="t-meta">Custom ad-hoc query</div>
          </button>
          ${templateCards || '<div class="muted">No saved templates yet.</div>'}
        </div>
      </aside>

      <div class="studio-main">
        <section class="card">
          <div class="field">
            <label for="f-title">Report Title</label>
            <input id="f-title" class="title-input" type="text" data-field="title" value="${esc(f.title)}" />
          </div>

          <h3 class="group-title">
            <span>Products &amp; Partners</span>
            <button type="button" class="btn xs" data-action="toggle-hs-picker">${state.hsPickerOpen ? "Hide HS Catalog" : "Browse HS Catalog"}</button>
          </h3>
          <div class="form-grid">
            <div class="field span-2">
              <label for="f-hs">HS Codes</label>
              <input id="f-hs" class="mono" type="text" data-field="hs_codes" placeholder="e.g. 4407, 440791, 440792" value="${esc(f.hs_codes)}" />
              <div class="mini-chips" id="hs-hint">${renderHsHint()}</div>
              ${renderHsPicker()}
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

          <h3 class="group-title"><span>Route</span></h3>
          <div class="form-grid">
            <div class="field">
              <label for="f-orig-group">Origin Group</label>
              <select id="f-orig-group" data-field="origin_group">${groupOpts(f.origin_group)}</select>
              ${origGroupMembers ? `<div class="hint">${esc(origGroupMembers)}</div>` : ""}
            </div>
            <div class="field">
              <label for="f-orig-list">Extra Origin Countries</label>
              <input id="f-orig-list" type="text" data-field="origin_countries" placeholder="e.g. GERMANY, AUSTRIA" value="${esc(f.origin_countries)}" />
            </div>
            <div class="field">
              <label for="f-dest-group">Purchasing Group</label>
              <select id="f-dest-group" data-field="destination_group">${groupOpts(f.destination_group)}</select>
              ${destGroupMembers ? `<div class="hint">${esc(destGroupMembers)}</div>` : ""}
            </div>
            <div class="field">
              <label for="f-dest-list">Extra Purchasing Countries</label>
              <input id="f-dest-list" type="text" data-field="destination_countries" placeholder="e.g. INDONESIA, VIETNAM" value="${esc(f.destination_countries)}" />
            </div>
          </div>

          <h3 class="group-title"><span>Period &amp; Split</span></h3>
          <div class="form-grid">
            <div class="field">
              <label for="f-window">Date Range</label>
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
              <label for="f-split-by">Split By</label>
              <select id="f-split-by" data-field="split_by">
                <option value="none" ${f.split_by === "none" ? "selected" : ""}>No split</option>
                <option value="destination_country" ${f.split_by === "destination_country" ? "selected" : ""}>Purchasing country</option>
                <option value="origin_country" ${f.split_by === "origin_country" ? "selected" : ""}>Origin country</option>
              </select>
            </div>
            ${
              f.split_by !== "none"
                ? `<div class="field">
                    <label for="f-split-mode">Output Files</label>
                    <select id="f-split-mode" data-field="split_output_mode">
                      <option value="separate_files" ${f.split_output_mode === "separate_files" ? "selected" : ""}>One .xlsx per country</option>
                      <option value="single_workbook" ${f.split_output_mode === "single_workbook" ? "selected" : ""}>One .xlsx, tabs per country</option>
                    </select>
                  </div>`
                : ""
            }
            <div class="field span-all">
              <label>Run Scope</label>
              <div id="scope-chips">${renderScope()}</div>
            </div>
          </div>

          <h3 class="group-title"><span>Workbook Sheets</span></h3>
          <div class="toggle-row">
            <label class="toggle-chip ai-chip">
              <input type="checkbox" data-field="ai_insights" ${f.ai_insights ? "checked" : ""} />
              <span>AI Insights</span>
            </label>
            ${viewChips}
          </div>

          <h3 class="group-title">
            <span>Email Delivery (Optional)</span>
            ${state.email && !state.email.configured ? `<span class="warn-text" style="text-transform:none;letter-spacing:0">SMTP not configured</span>` : ""}
          </h3>
          <div class="form-grid">
            <div class="field">
              <label for="f-recipients">Send To</label>
              <input id="f-recipients" class="mono" type="text" data-field="recipients" placeholder="buyer@company.com, sales@company.com" value="${esc(f.recipients)}" />
              ${renderPresetPills("form-to")}
            </div>
            <div class="field">
              <label for="f-cc">CC</label>
              <input id="f-cc" class="mono" type="text" data-field="cc" placeholder="manager@company.com" value="${esc(f.cc)}" />
              ${renderPresetPills("form-cc")}
            </div>
            ${
              f.split_by !== "none"
                ? `<div class="field span-2">
                    <label for="f-split-rec">Per-Country Recipients (overrides Send To per slice)</label>
                    <textarea id="f-split-rec" data-field="split_recipients" placeholder="ID: salesid@company.com&#10;MY: salesmy@company.com">${esc(f.split_recipients)}</textarea>
                  </div>`
                : ""
            }
          </div>

          <details class="advanced">
            <summary>Options</summary>
            <div class="form-grid">
              <div class="field">
                <label for="f-topn">Top N in Rankings</label>
                <input id="f-topn" class="mono" type="number" min="3" max="100" data-field="top_n" value="${esc(f.top_n)}" />
              </div>
            </div>
            <div class="check-list">
              <label><input type="checkbox" data-field="classify_species" ${f.classify_species ? "checked" : ""} /> Classify timber species with AI (cached)</label>
              <label><input type="checkbox" data-field="show_browser" ${f.show_browser ? "checked" : ""} /> Show Chromium window (allows manual GTIS6.0 unlock)</label>
            </div>
          </details>

          <div id="run-summary">${renderRunSummary()}</div>

          <div class="actions">
            <button class="btn primary" id="btn-run" data-action="run" ${running || validateForm() ? "disabled" : ""}>
              ${running ? "Running..." : "Generate Report"}
            </button>
            <button class="btn" data-action="save" ${state.saving ? "disabled" : ""}>${
              state.saving ? "Saving..." : state.selectedTemplateName ? "Save Template" : "Save as Template"
            }</button>
            ${
              state.selectedTemplateName && state.templates.some((t) => t.name === state.selectedTemplateName)
                ? state.confirmDeleteTemplate
                  ? `<span class="confirm-row push-right">Delete template? <button class="btn sm danger" data-action="delete-template-confirm">Delete</button><button class="btn sm" data-action="cancel-delete-template">Keep</button></span>`
                  : `<button class="btn ghost danger-text push-right" data-action="delete-template">Delete Template</button>`
                : ""
            }
          </div>
        </section>
        ${results}
      </div>
    </div>`;
}

function renderSummary(s: ReportSummary): string {
  const brief = s.ai_brief || [];
  const found = s.insights || [];
  const list = brief.length ? brief : found;
  return `
    <div class="summary">
      <div class="summary-head">
        <div>
          <strong>${esc(s.title)}</strong>
          <div class="muted mono">${esc(s.date_range)}</div>
        </div>
        <div class="btn-group">
          <button class="btn sm primary" data-action="open" data-value="${esc(s.output_path)}">Open Excel</button>
          <button class="btn sm" data-action="preview" data-value="${esc(s.output_path)}">Preview</button>
          <button class="btn sm" data-action="open-email-report" data-value="${esc(s.output_path)}">Email</button>
          <button class="btn sm" data-action="reveal" data-value="${esc(s.output_path)}">Folder</button>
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
      ${
        list.length
          ? `<div class="insights">
              <div class="insights-head">
                <span class="ai-badge">${brief.length ? "AI Brief" : "Key Findings"}</span>
                ${
                  !brief.length && s.ai_status === "pending_agent" && state.canMessage
                    ? `<button class="btn xs" data-action="agent-brief" data-value="${esc(s.output_path)}">Write AI brief</button>`
                    : ""
                }
              </div>
              <ul>${list.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>
            </div>`
          : ""
      }
    </div>`;
}

function renderReportRows(): string {
  const q = state.reportsFilter.trim().toLowerCase();
  const rows = state.reports.filter((r) => !q || r.name.toLowerCase().includes(q));
  const html = rows.length
    ? rows
        .map((r) => {
          const confirming = state.confirmDeleteReport === r.path;
          return `
      <tr class="${state.preview?.path === r.path ? "current" : ""}">
        <td class="wrap"><strong>${esc(r.name)}</strong></td>
        <td class="num">${fmtBytes(r.size_bytes)}</td>
        <td class="mono">${esc(fmtLocalTime(r.modified_utc))}</td>
        <td class="row-actions">
          <button class="btn xs" data-action="open" data-value="${esc(r.path)}">Open</button>
          <button class="btn xs" data-action="preview" data-value="${esc(r.path)}">Preview</button>
          <button class="btn xs" data-action="open-email-report" data-value="${esc(r.path)}">Email</button>
          <button class="btn xs" data-action="reveal" data-value="${esc(r.path)}">Folder</button>
          ${
            confirming
              ? `<button class="btn xs danger" data-action="delete-report-confirm" data-value="${esc(r.path)}">Confirm</button><button class="btn xs" data-action="cancel-delete-report">Cancel</button>`
              : `<button class="btn xs ghost danger-text" data-action="delete-report" data-value="${esc(r.path)}">Delete</button>`
          }
        </td>
      </tr>`;
        })
        .join("")
    : `<tr><td colspan="4" class="muted">${state.reports.length ? "No matching reports." : "No reports generated yet."}</td></tr>`;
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
  if (count) count.textContent = q ? `${rows.length} matching` : `${fmtNum(total)} rows`;
  return html;
}

function renderReportsTab(): string {
  const emailDrawer = state.emailReportPath
    ? `
      <div class="email-drawer">
        <div class="drawer-head">
          <strong>Email Report: ${esc(baseName(state.emailReportPath))}</strong>
          <button class="btn xs" data-action="close-email-report">Close</button>
        </div>
        <div class="form-grid">
          <div class="field">
            <label for="em-to">Send To</label>
            <input id="em-to" class="mono" type="text" data-email-field="to" placeholder="name@company.com" value="${esc(state.emailReportTo)}" />
            ${renderPresetPills("email-to")}
          </div>
          <div class="field">
            <label for="em-cc">CC (Optional)</label>
            <input id="em-cc" class="mono" type="text" data-email-field="cc" placeholder="manager@company.com" value="${esc(state.emailReportCc)}" />
            ${renderPresetPills("email-cc")}
          </div>
          <div class="field span-2">
            <label for="em-note">Note (Optional)</label>
            <input id="em-note" type="text" data-email-field="note" placeholder="Optional message included in the email body" value="${esc(state.emailReportNote)}" />
          </div>
        </div>
        <div class="actions">
          <button class="btn primary sm" data-action="send-email-report" ${state.sendingEmail ? "disabled" : ""}>${state.sendingEmail ? "Sending..." : "Send Email"}</button>
          <button class="btn sm" data-action="close-email-report">Cancel</button>
        </div>
      </div>`
    : "";

  let previewHtml = "";
  if (state.previewLoading) {
    previewHtml = `<section class="card"><div class="muted"><span class="spinner"></span> Loading workbook...</div></section>`;
  } else if (state.preview) {
    const sheetNames = Object.keys(state.preview.sheets);
    const sheet = state.preview.sheets[state.previewSheet];
    previewHtml = `
      <section class="card">
        <div class="card-head">
          <h2 class="section-title">${esc(baseName(state.preview.path))}</h2>
          <div class="btn-group">
            <span class="muted mono" id="preview-count"></span>
            <button class="btn sm primary" data-action="open" data-value="${esc(state.preview.path)}">Open Excel</button>
          </div>
        </div>
        <div class="chips sheet-tabs">
          ${sheetNames
            .map((s) => `<button class="chip ${s === state.previewSheet ? "active" : ""}" data-action="preview-sheet" data-value="${esc(s)}">${esc(s)}</button>`)
            .join("")}
        </div>
        <input id="preview-filter" class="search" type="search" data-filter="preview" placeholder="Filter rows..." value="${esc(state.previewFilter)}" />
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
        <h2 class="section-title">Generated Reports (${state.reports.length})</h2>
        <button class="btn sm" data-action="refresh-reports">Refresh</button>
      </div>
      <input class="search" type="search" data-filter="reports" placeholder="Filter by filename..." value="${esc(state.reportsFilter)}" />
      <div class="table-wrap">
        <table>
          <thead><tr><th>Workbook</th><th class="num">Size</th><th>Modified</th><th></th></tr></thead>
          <tbody id="reports-body">${renderReportRows()}</tbody>
        </table>
      </div>
      ${emailDrawer}
    </section>
    ${previewHtml}`;
}

function renderSchedulesTab(): string {
  const sf = state.scheduleForm;
  const tmplOpts = orderedTemplates()
    .map((t) => `<option value="${esc(t.name)}" ${sf.template_name === t.name ? "selected" : ""}>${esc(t.title)}</option>`)
    .join("");

  const formHtml = state.scheduleFormOpen
    ? `
      <section class="card">
        <div class="card-head">
          <h2 class="section-title">${sf.id ? "Edit Schedule" : "New Schedule"}</h2>
          <button class="icon-btn" data-action="close-schedule-form" aria-label="Close">×</button>
        </div>
        <div class="form-grid">
          <div class="field">
            <label for="sf-name">Schedule Name</label>
            <input id="sf-name" type="text" data-sched-field="name" placeholder="Monthly EU Sawn Timber to SEA" value="${esc(sf.name)}" />
          </div>
          <div class="field">
            <label for="sf-tmpl">Report Template</label>
            <select id="sf-tmpl" data-sched-field="template_name">${tmplOpts}</select>
          </div>
          <div class="field">
            <label for="sf-freq">Frequency</label>
            <select id="sf-freq" data-sched-field="frequency">
              ${FREQUENCIES.map((fr) => `<option value="${fr}" ${sf.frequency === fr ? "selected" : ""}>${titleCase(fr)}</option>`).join("")}
            </select>
          </div>
          <div class="field">
            <label for="sf-time">Run Time</label>
            <input id="sf-time" class="mono" type="time" data-sched-field="time_hhmm" value="${esc(sf.time_hhmm)}" />
          </div>
          ${
            sf.frequency === "weekly"
              ? `<div class="field"><label for="sf-wd">Weekday</label><select id="sf-wd" data-sched-field="weekday">${WEEKDAYS.map((w, i) => `<option value="${i}" ${sf.weekday === i ? "selected" : ""}>${w}</option>`).join("")}</select></div>`
              : ""
          }
          ${
            sf.frequency === "yearly"
              ? `<div class="field"><label for="sf-mo">Month</label><select id="sf-mo" data-sched-field="month_of_year">${MONTHS.map((m, i) => `<option value="${i + 1}" ${sf.month_of_year === i + 1 ? "selected" : ""}>${m}</option>`).join("")}</select></div>`
              : ""
          }
          ${
            ["monthly", "quarterly", "yearly"].includes(sf.frequency)
              ? `<div class="field"><label for="sf-dom">Day of Month</label><input id="sf-dom" class="mono" type="number" min="1" max="28" data-sched-field="day_of_month" value="${sf.day_of_month}" /></div>`
              : ""
          }
          <div class="field">
            <label for="sf-win">Period Covered</label>
            <select id="sf-win" data-sched-field="date_window">
              <option value="auto" ${sf.date_window === "auto" ? "selected" : ""}>Auto (matches frequency)</option>
              ${DATE_WINDOWS.filter((w) => w.id !== "custom")
                .map((w) => `<option value="${w.id}" ${sf.date_window === w.id ? "selected" : ""}>${w.label}</option>`)
                .join("")}
            </select>
          </div>
          <div class="field">
            <label for="sf-to">Send To</label>
            <input id="sf-to" class="mono" type="text" data-sched-field="recipients" placeholder="sales@company.com" value="${esc(sf.recipients)}" />
            ${renderPresetPills("sched-to")}
          </div>
          <div class="field">
            <label for="sf-cc">CC</label>
            <input id="sf-cc" class="mono" type="text" data-sched-field="cc" placeholder="manager@company.com" value="${esc(sf.cc)}" />
            ${renderPresetPills("sched-cc")}
          </div>
          <div class="field span-2">
            <label for="sf-split">Per-Country Recipients (Optional)</label>
            <textarea id="sf-split" data-sched-field="split_recipients" placeholder="ID: salesid@company.com&#10;MY: salesmy@company.com">${esc(sf.split_recipients)}</textarea>
          </div>
        </div>
        <div class="check-list">
          <label><input type="checkbox" data-sched-field="enabled" ${sf.enabled ? "checked" : ""} /> Active</label>
        </div>
        <div class="actions">
          <button class="btn primary" data-action="save-schedule" ${state.savingSchedule ? "disabled" : ""}>${state.savingSchedule ? "Saving..." : "Save Schedule"}</button>
          <button class="btn" data-action="close-schedule-form">Cancel</button>
        </div>
      </section>`
    : "";

  const cards = state.schedules.length
    ? `<div class="item-grid">${state.schedules
        .map(
          (s) => `
        <div class="item-card ${s.enabled ? "" : "paused"}">
          <div class="item-head">
            <div>
              <strong>${esc(s.name)}</strong>
              <div class="muted">${esc(s.description)}</div>
            </div>
            <span class="pill ${s.enabled ? "ok" : "muted-pill"}">${s.enabled ? "Active" : "Paused"}</span>
          </div>
          <div class="muted mono">Template: ${esc(s.template_name)}</div>
          ${s.recipients.length ? `<div class="muted mono">To: ${esc(s.recipients.join(", "))}</div>` : ""}
          ${s.cc.length ? `<div class="muted mono">CC: ${esc(s.cc.join(", "))}</div>` : ""}
          ${Object.keys(s.split_recipients || {}).length ? `<div class="muted mono">Split: ${esc(Object.keys(s.split_recipients).join(", "))}</div>` : ""}
          ${s.next_run_at ? `<div class="hint mono">Next: ${esc(fmtLocalTime(s.next_run_at))}</div>` : ""}
          ${s.last_status === "failed" && s.last_message ? `<div class="hint danger-text">${esc(s.last_message)}</div>` : ""}
          <div class="btn-group" style="margin-top:6px">
            <button class="btn xs primary" data-action="run-schedule" data-value="${esc(s.id)}">Run now</button>
            <button class="btn xs" data-action="edit-schedule" data-value="${esc(s.id)}">Edit</button>
            <button class="btn xs" data-action="toggle-schedule" data-value="${esc(s.id)}">${s.enabled ? "Pause" : "Resume"}</button>
            <button class="btn xs ghost danger-text" data-action="delete-schedule" data-value="${esc(s.id)}">Delete</button>
          </div>
        </div>`
        )
        .join("")}</div>`
    : `<div class="muted">No scheduled reports configured yet.</div>`;

  return `
    ${formHtml}
    <section class="card">
      <div class="card-head">
        <h2 class="section-title">Scheduled Reports (${state.schedules.length})</h2>
        <button class="btn sm primary" data-action="new-schedule">+ New Schedule</button>
      </div>
      ${cards}
    </section>`;
}

function renderContactsTab(): string {
  const cf = state.contactForm;
  const formHtml = state.contactFormOpen
    ? `
      <section class="card">
        <div class="card-head">
          <h2 class="section-title">${cf.id ? "Edit Recipient Group" : "New Recipient Group"}</h2>
          <button class="icon-btn" data-action="close-contact-form" aria-label="Close">×</button>
        </div>
        <div class="form-grid">
          <div class="field">
            <label for="cf-name">Group Name</label>
            <input id="cf-name" type="text" data-contact-field="name" placeholder="e.g. SEA Sales Team, Management CC" value="${esc(cf.name)}" />
          </div>
          <div class="field">
            <label for="cf-notes">Notes (Optional)</label>
            <input id="cf-notes" type="text" data-contact-field="notes" placeholder="e.g. Receives monthly sawn timber reports" value="${esc(cf.notes)}" />
          </div>
          <div class="field span-2">
            <label for="cf-emails">Email Addresses (comma or newline separated)</label>
            <textarea id="cf-emails" data-contact-field="emails" placeholder="alice@company.com, bob@company.com">${esc(cf.emails)}</textarea>
          </div>
        </div>
        <div class="actions">
          <button class="btn primary" data-action="save-contact" ${state.savingContact ? "disabled" : ""}>${state.savingContact ? "Saving..." : "Save Group"}</button>
          <button class="btn" data-action="close-contact-form">Cancel</button>
        </div>
      </section>`
    : "";

  const cards = state.contacts.length
    ? `<div class="item-grid">${state.contacts
        .map(
          (c) => `
        <div class="item-card">
          <div class="item-head">
            <strong>${esc(c.name)}</strong>
            <span class="pill muted-pill mono">${c.emails.length}</span>
          </div>
          <div class="muted mono" style="word-break:break-word">${esc(c.emails.join(", "))}</div>
          ${c.notes ? `<div class="hint">${esc(c.notes)}</div>` : ""}
          <div class="btn-group" style="margin-top:6px">
            <button class="btn xs" data-action="edit-contact" data-value="${esc(c.id)}">Edit</button>
            <button class="btn xs ghost danger-text" data-action="delete-contact" data-value="${esc(c.id)}">Delete</button>
          </div>
        </div>`
        )
        .join("")}</div>`
    : `<div class="muted">No saved recipient groups. Create groups here to insert them with one click into To / CC fields.</div>`;

  return `
    ${formHtml}
    <section class="card">
      <div class="card-head">
        <h2 class="section-title">Address Book (${state.contacts.length})</h2>
        <button class="btn sm primary" data-action="new-contact">+ New Group</button>
      </div>
      ${cards}
    </section>`;
}

function render(): void {
  const root = document.getElementById("root");
  if (!root) return;

  const loggingIn = state.job?.kind === "login" && isJobActive(state.job);
  const authPill = !state.auth
    ? `<span class="pill info"><span class="pill-dot"></span>Checking session</span>`
    : state.auth.authenticated
      ? `<span class="pill ok" title="${esc(state.auth.message)}"><span class="pill-dot"></span>GTIS6.0 Connected</span>`
      : `<span class="pill warn" title="${esc(state.auth.message)}"><span class="pill-dot"></span>Signed Out</span>`;
  const authButton =
    state.auth && !state.auth.authenticated
      ? `<button class="btn sm primary" data-action="sign-in" ${loggingIn ? "disabled" : ""}>${loggingIn ? "Signing in..." : "Sign In"}</button>`
      : "";

  const tab =
    state.activeTab === "studio"
      ? renderStudioTab()
      : state.activeTab === "reports"
        ? renderReportsTab()
        : state.activeTab === "schedules"
          ? renderSchedulesTab()
          : renderContactsTab();

  const focused = document.activeElement as HTMLInputElement | null;
  const focusId = focused?.id;
  const caret = focused && "selectionStart" in focused ? focused.selectionStart : null;

  root.innerHTML = `
    <div class="app-shell">
      <header class="topbar">
        <div class="brand">
          <div class="brand-mark" aria-hidden="true">GW</div>
          <div>
            <h1>GlobalWits Trade Intelligence</h1>
            <div class="brand-sub">APP TIMBER · GTIS6.0 REPORTING CONSOLE</div>
          </div>
        </div>
        <div class="status-row">
          ${authPill}
          ${authButton}
          <button class="btn sm" data-action="toggle-settings" aria-expanded="${state.settingsOpen}">Sign-in Settings</button>
        </div>
      </header>

      ${state.settingsOpen ? renderSettings() : ""}
      <div id="banner-slot">${renderBanner()}</div>
      <div id="job-panel"></div>

      <nav class="tabs" role="tablist">
        <button class="tab-btn ${state.activeTab === "studio" ? "active" : ""}" data-action="tab" data-value="studio" role="tab">Report Studio</button>
        <button class="tab-btn ${state.activeTab === "reports" ? "active" : ""}" data-action="tab" data-value="reports" role="tab">Reports <span class="count">${state.reports.length}</span></button>
        <button class="tab-btn ${state.activeTab === "schedules" ? "active" : ""}" data-action="tab" data-value="schedules" role="tab">Schedules <span class="count">${state.schedules.length}</span></button>
        <button class="tab-btn ${state.activeTab === "contacts" ? "active" : ""}" data-action="tab" data-value="contacts" role="tab">Address Book <span class="count">${state.contacts.length}</span></button>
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
          // number/date/time inputs
        }
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Events
// ---------------------------------------------------------------------------

function handleAction(action: string, value: string, el: HTMLElement): void {
  switch (action) {
    case "tab":
      state.activeTab = value as AppState["activeTab"];
      render();
      break;
    case "select-template": {
      const tmpl = state.templates.find((t) => t.name === value);
      if (tmpl) loadTemplateIntoForm(tmpl);
      render();
      break;
    }
    case "new-report":
      startBlankReport();
      render();
      break;
    case "toggle-hs-picker":
      state.hsPickerOpen = !state.hsPickerOpen;
      render();
      break;
    case "add-hs": {
      const existing = splitList(state.form.hs_codes, /[,\s]+/);
      const toAdd = splitList(value, /[,\s]+/);
      const merged = Array.from(new Set([...existing, ...toAdd]));
      state.form.hs_codes = merged.join(", ");
      render();
      break;
    }
    case "insert-contact": {
      const group = state.contacts.find((c) => c.id === value);
      if (!group) break;
      const target = el.dataset.target;
      if (target === "form-to") state.form.recipients = appendEmails(state.form.recipients, group.emails);
      else if (target === "form-cc") state.form.cc = appendEmails(state.form.cc, group.emails);
      else if (target === "sched-to") state.scheduleForm.recipients = appendEmails(state.scheduleForm.recipients, group.emails);
      else if (target === "sched-cc") state.scheduleForm.cc = appendEmails(state.scheduleForm.cc, group.emails);
      else if (target === "email-to") state.emailReportTo = appendEmails(state.emailReportTo, group.emails);
      else if (target === "email-cc") state.emailReportCc = appendEmails(state.emailReportCc, group.emails);
      render();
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
    case "save":
      void saveTemplate();
      break;
    case "delete-template":
      state.confirmDeleteTemplate = true;
      render();
      break;
    case "cancel-delete-template":
      state.confirmDeleteTemplate = false;
      render();
      break;
    case "delete-template-confirm":
      void deleteSelectedTemplate();
      break;
    case "sign-in":
      void startLogin();
      break;
    case "cancel-job":
      void cancelJob();
      break;
    case "toggle-log":
      state.jobLogOpen = !state.jobLogOpen;
      renderJobPanel();
      break;
    case "dismiss-job":
      state.job = null;
      renderJobPanel();
      break;
    case "toggle-settings":
      state.settingsOpen = !state.settingsOpen;
      render();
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
    case "open":
      void openFile(value, false);
      break;
    case "reveal":
      void openFile(value, true);
      break;
    case "preview":
      void openPreview(value);
      break;
    case "preview-sheet":
      state.previewSheet = value;
      render();
      break;
    case "refresh-reports":
      void refreshReports();
      break;
    case "delete-report":
      state.confirmDeleteReport = value;
      renderReportRows();
      break;
    case "cancel-delete-report":
      state.confirmDeleteReport = "";
      renderReportRows();
      break;
    case "delete-report-confirm":
      void deleteReport(value);
      break;
    case "open-email-report":
      state.activeTab = "reports";
      state.emailReportPath = value;
      state.emailReportTo = state.form.recipients;
      state.emailReportCc = state.form.cc;
      state.emailReportNote = "";
      render();
      break;
    case "close-email-report":
      state.emailReportPath = "";
      render();
      break;
    case "send-email-report":
      void sendReportEmail();
      break;
    case "new-schedule": {
      const firstTmpl = orderedTemplates()[0];
      state.scheduleForm = {
        id: null,
        name: "",
        template_name: firstTmpl?.name || "",
        frequency: "monthly",
        weekday: 0,
        day_of_month: 1,
        month_of_year: 1,
        time_hhmm: "07:00",
        date_window: "auto",
        recipients: (firstTmpl?.recipients || []).join(", "),
        cc: (firstTmpl?.cc || []).join(", "),
        split_recipients: splitToText(firstTmpl?.split_recipients),
        enabled: true,
      };
      state.scheduleFormOpen = true;
      render();
      break;
    }
    case "edit-schedule": {
      const s = state.schedules.find((x) => x.id === value);
      if (!s) break;
      state.scheduleForm = {
        id: s.id,
        name: s.name,
        template_name: s.template_name,
        frequency: s.frequency,
        weekday: s.weekday,
        day_of_month: s.day,
        month_of_year: s.month,
        time_hhmm: s.time,
        date_window: s.date_window,
        recipients: s.recipients.join(", "),
        cc: s.cc.join(", "),
        split_recipients: splitToText(s.split_recipients),
        enabled: s.enabled,
      };
      state.scheduleFormOpen = true;
      render();
      break;
    }
    case "close-schedule-form":
      state.scheduleFormOpen = false;
      render();
      break;
    case "save-schedule":
      void saveSchedule();
      break;
    case "toggle-schedule": {
      const s = state.schedules.find((x) => x.id === value);
      if (s) void toggleSchedule(s.id, !s.enabled);
      break;
    }
    case "delete-schedule":
      void deleteSchedule(value);
      break;
    case "run-schedule":
      void runScheduleNow(value);
      break;
    case "new-contact":
      state.contactForm = { id: null, name: "", emails: "", notes: "" };
      state.contactFormOpen = true;
      render();
      break;
    case "edit-contact": {
      const c = state.contacts.find((x) => x.id === value);
      if (!c) break;
      state.contactForm = { id: c.id, name: c.name, emails: c.emails.join(", "), notes: c.notes };
      state.contactFormOpen = true;
      render();
      break;
    }
    case "close-contact-form":
      state.contactFormOpen = false;
      render();
      break;
    case "save-contact":
      void saveContact();
      break;
    case "delete-contact":
      void deleteContact(value);
      break;
    case "agent-brief":
      void askAgentForBrief(value);
      break;
    case "chat":
      void sendSummaryToChat();
      break;
  }
}

const STRUCTURAL_FIELDS = new Set(["date_window", "split_by", "origin_group", "destination_group"]);

function handleFieldChange(el: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement, committed: boolean): void {
  const key = el.dataset.field as keyof FormState;
  const form = state.form as unknown as Record<string, unknown>;
  if (el instanceof HTMLInputElement && el.type === "checkbox") {
    form[key] = el.checked;
  } else if (key === "top_n") {
    form[key] = Number(el.value) || 25;
  } else {
    form[key] = el.value;
  }

  if (key === "origin_countries" || key === "destination_countries" || STRUCTURAL_FIELDS.has(key)) normalizeScope();
  if (committed && STRUCTURAL_FIELDS.has(key)) {
    render();
    return;
  }
  const isText = (el instanceof HTMLInputElement && el.type !== "checkbox") || el instanceof HTMLTextAreaElement;
  if (committed && isText) return;
  if (key === "hs_codes") renderHsHint();
  renderScope();
  renderRunSummary();
}

function bindRootEvents(root: HTMLElement): void {
  root.addEventListener("click", (e) => {
    const target = (e.target as HTMLElement).closest<HTMLElement>("[data-action]");
    if (!target || (target as HTMLButtonElement).disabled) return;
    handleAction(target.dataset.action!, target.dataset.value || "", target);
  });

  root.addEventListener("input", (e) => {
    const el = e.target as HTMLInputElement | HTMLTextAreaElement;
    if (el.dataset.field && el.type !== "checkbox" && el.tagName !== "SELECT") {
      handleFieldChange(el, false);
    } else if (el.dataset.schedField && el.type !== "checkbox" && el.tagName !== "SELECT") {
      (state.scheduleForm as unknown as Record<string, unknown>)[el.dataset.schedField] = el.value;
    } else if (el.dataset.contactField) {
      (state.contactForm as unknown as Record<string, unknown>)[el.dataset.contactField] = el.value;
    } else if (el.dataset.emailField) {
      if (el.dataset.emailField === "to") state.emailReportTo = el.value;
      else if (el.dataset.emailField === "cc") state.emailReportCc = el.value;
      else if (el.dataset.emailField === "note") state.emailReportNote = el.value;
    } else if (el.dataset.filter === "reports") {
      state.reportsFilter = el.value;
      renderReportRows();
    } else if (el.dataset.filter === "preview") {
      state.previewFilter = el.value;
      renderPreviewRows();
    } else if (el.dataset.filter === "hs-picker") {
      state.hsPickerSearch = el.value;
      render();
    }
  });

  root.addEventListener("change", (e) => {
    const el = e.target as HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;
    if (el.dataset.field) {
      handleFieldChange(el, true);
    } else if (el.dataset.schedField) {
      const k = el.dataset.schedField;
      const sf = state.scheduleForm as unknown as Record<string, unknown>;
      if (el instanceof HTMLInputElement && el.type === "checkbox") sf[k] = el.checked;
      else if (k === "weekday" || k === "day_of_month" || k === "month_of_year") sf[k] = Number(el.value) || 0;
      else sf[k] = el.value;
      if (k === "frequency" || k === "template_name") render();
    } else if (el instanceof HTMLInputElement && el.dataset.view) {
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
// Standalone preview seed (for browser dev / preview outside MCP host)
// ---------------------------------------------------------------------------

function seedStandaloneDemo(): void {
  state.auth = {
    authenticated: true,
    storage_state_exists: true,
    portal_url: "https://g4.globalwits.cn/tradesearch/index",
    message: "Standalone browser preview mode.",
  };
  state.email = { configured: true, sender: "re•••@apptimber.com" };
  state.templates = [
    {
      name: "logs_to_sea",
      title: "Logs to SEA",
      description: "Rough timber logs into Southeast Asia",
      date_window: "last_6_months",
      hs_codes: ["4403"],
      origin_group: "logs_origins",
      destination_group: "sea",
      split_by: "destination_country",
      split_output_mode: "separate_files",
      recipients: ["sea-sales@apptimber.com"],
      cc: ["management@apptimber.com"],
      split_recipients: { ID: ["salesid@apptimber.com"], MY: ["salesmy@apptimber.com"] },
    },
    {
      name: "eu_sawn_timber_to_sea",
      title: "EU Sawn Timber to SEA",
      description: "",
      date_window: "last_6_months",
      hs_codes: ["4407"],
      origin_group: "eu_timber",
      destination_group: "sea",
      split_by: "destination_country",
      split_output_mode: "separate_files",
      recipients: ["sawn@apptimber.com"],
      cc: ["management@apptimber.com"],
    },
  ];
  state.countryGroups = [
    { name: "sea", label: "Southeast Asia", count: 4, countries: ["INDONESIA", "MALAYSIA", "THAILAND", "VIETNAM"] },
    { name: "eu_timber", label: "Europe Timber", count: 4, countries: ["AUSTRIA", "BELGIUM", "GERMANY", "FRANCE"] },
    { name: "logs_origins", label: "Global Logs Origins", count: 4, countries: ["AUSTRIA", "BRAZIL", "GERMANY", "UNITED STATES"] },
  ];
  state.hsCategories = [
    { category: "logs", label: "Rough Logs", code_count: 5, codes: ["440321", "440325", "440342", "440391", "440399"] },
    { category: "sawn_timber", label: "Sawn Timber & Lumber", code_count: 6, codes: ["440711", "440723", "440791", "440792", "440795", "440799"] },
    { category: "veneer", label: "Veneer Sheets", code_count: 4, codes: ["440810", "440831", "440839", "440890"] },
  ];
  state.contacts = [
    { id: "c1", name: "SEA Sales", emails: ["salesid@apptimber.com", "salesmy@apptimber.com"], notes: "Regional sales leads" },
    { id: "c2", name: "Management CC", emails: ["director@apptimber.com"], notes: "Executive CC list" },
  ];
  state.schedules = [
    {
      id: "s1",
      name: "Monthly Logs to SEA",
      template_name: "logs_to_sea",
      frequency: "monthly",
      weekday: 0,
      day: 3,
      month: 1,
      time: "07:00",
      date_window: "auto",
      recipients: ["sea-sales@apptimber.com"],
      cc: ["director@apptimber.com"],
      split_recipients: { ID: ["salesid@apptimber.com"] },
      enabled: true,
      description: "Monthly on day 3 at 07:00",
      next_run_at: "2027-01-03T07:00:00",
      last_run_at: null,
      last_status: null,
      last_message: null,
    },
  ];
  state.reports = [
    { name: "logs_to_sea_ID_20261215.xlsx", path: "reports/2026-12-15/logs_to_sea_ID_20261215.xlsx", size_bytes: 184320, modified_utc: "2026-12-15T01:00:00Z" },
  ];
  state.signIn = { auto_login: true, source: "credential_store", username: "tr•••1" };
  loadTemplateIntoForm(state.templates[0]);
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

async function boot(): Promise<void> {
  const root = document.getElementById("root");
  if (root) bindRootEvents(root);

  app.ontoolresult = (result) => {
    hydrateFromPayload(parseToolResult(result));
    render();
  };
  app.onhostcontextchanged = (ctx) => {
    if (ctx.theme) applyDocumentTheme(ctx.theme);
    if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  };

  render();

  if (window.parent && window.parent !== window) {
    try {
      await app.connect();
      state.connected = true;
      const ctx = app.getHostContext();
      if (ctx?.theme) applyDocumentTheme(ctx.theme);
      if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
      const caps = app.getHostCapabilities();
      state.canMessage = Boolean(caps?.message);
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
