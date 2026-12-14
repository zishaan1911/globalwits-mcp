"use strict";

const WINDOW_LABELS = {
  auto: "The period just finished (matches how often it runs)",
  template: "Whatever the report template says",
  last_7_days: "Last 7 days",
  last_30_days: "Last 30 days",
  last_90_days: "Last 90 days",
  last_6_months: "Last 6 months",
  last_12_months: "Last 12 months",
  ytd: "Year to date",
  previous_month: "Previous calendar month",
  previous_quarter: "Previous calendar quarter",
  previous_year: "Previous calendar year",
  previous_6_months: "Previous 6 whole months",
  previous_12_months: "Previous 12 whole months",
};

const splitText = (m) => Object.entries(m || {}).map(([k, v]) => `${k}: ${v.join(", ")}`).join("\n");
function parseSplit(text) {
  const out = {};
  for (const line of text.split(/\n+/)) {
    const i = line.indexOf(":");
    if (i < 1) continue;
    const addrs = line.slice(i + 1).split(/[,;\s]+/).filter(Boolean);
    if (addrs.length) out[line.slice(0, i).trim().toUpperCase()] = addrs;
  }
  return out;
}
const FREQ_LABELS = { daily: "Daily", weekly: "Weekly", monthly: "Monthly", quarterly: "Quarterly", yearly: "Yearly" };
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

let state = null;
let editingId = null;
let frequency = "monthly";
const $ = (id) => document.getElementById(id);

// ---------------------------------------------------------------------------------------------
// API

async function api(path, { method = "GET", body } = {}) {
  const opts = { method, headers: { "X-GlobalWits": "1" }, credentials: "same-origin" };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  let data = {};
  try { data = await res.json(); } catch { /* non-JSON error page */ }
  if (res.status === 401 && path !== "/api/login") {
    showLogin();
    throw new Error("Please log in.");
  }
  if (!res.ok || data.ok === false) throw new Error(data.message || `Request failed (${res.status})`);
  return data;
}

// ---------------------------------------------------------------------------------------------
// helpers

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c !== null && c !== undefined) node.append(c);
  return node;
}

function options(select, items, selected) {
  select.replaceChildren(...items.map(([value, label]) => el("option", { value, selected: value === selected }, label)));
}

function fmtDate(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function fmtSize(bytes) {
  return bytes > 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

let bannerTimer = null;
function banner(text, kind = "ok") {
  const b = $("banner");
  b.textContent = text;
  b.className = `banner ${kind}`;
  b.hidden = false;
  clearTimeout(bannerTimer);
  bannerTimer = setTimeout(() => { b.hidden = true; }, kind === "ok" ? 5000 : 12000);
}

function fileLink(path) {
  const name = path.split("/").pop();
  return el("a", { href: `/files/${path.split("/").map(encodeURIComponent).join("/")}`, download: name }, name);
}

// ---------------------------------------------------------------------------------------------
// login

function showLogin() {
  $("app").hidden = true;
  $("login").hidden = false;
  $("password").focus();
}

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("login-error").textContent = "";
  const btn = e.submitter;
  btn.disabled = true;
  try {
    await api("/api/login", { method: "POST", body: { password: $("password").value } });
    $("password").value = "";
    await start();
  } catch (err) {
    $("login-error").textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

$("logout").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST" }).catch(() => {});
  showLogin();
});

// ---------------------------------------------------------------------------------------------
// tabs

document.querySelectorAll(".tab").forEach((t) =>
  t.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === t));
    document.querySelectorAll(".tab-panel").forEach((p) => { p.hidden = p.id !== `tab-${t.dataset.tab}`; });
    refresh();
  }),
);

// ---------------------------------------------------------------------------------------------
// rendering

function templateOptions(select, selected) {
  options(select, state.templates.map((t) => [t.name, t.title]), selected);
}

function render() {
  const runTemplate = $("run-template").value;
  templateOptions($("run-template"), runTemplate || undefined);
  options(
    $("run-window"),
    [["", "Report's default period"], ...state.windows.filter((w) => w !== "auto" && w !== "template").map((w) => [w, WINDOW_LABELS[w] || w])],
    $("run-window").value,
  );

  $("reports").replaceChildren(
    ...(state.reports.length
      ? state.reports.map((r) =>
          el("li", {}, el("div", {}, fileLink(r.path), el("div", { class: "meta" }, `${fmtDate(r.modified)} · ${fmtSize(r.size_bytes)}`))),
        )
      : [el("li", { class: "meta" }, "No reports yet.")]),
  );

  $("email-warning").hidden = state.email.configured;
  $("email-warning").textContent =
    "Email is not set up yet, so schedules can't send. On the server, put GLOBALWITS_SMTP_USER and GLOBALWITS_SMTP_PASSWORD (a Gmail app password) in .env and restart the service.";

  $("schedules").replaceChildren(
    ...(state.schedules.length ? state.schedules.map(scheduleCard) : [el("li", { class: "card meta" }, "No schedules yet.")]),
  );

  $("st-portal").textContent = state.portal.auto_login
    ? `Automatic (${state.portal.username || "saved login"})`
    : "Not set up: save the GlobalWits login in Antigravity's Report Studio, or in .env on the server";
  $("st-email").textContent = state.email.configured ? `Sends from ${state.email.sender}` : "Not set up";
  $("st-time").textContent = `${state.server_time.replace("T", " ")} ${state.timezone}`;

  $("jobs").replaceChildren(
    ...(state.jobs.length
      ? state.jobs.map((j) =>
          el(
            "li",
            {},
            el("div", {}, el("strong", {}, j.label), el("div", { class: "meta" }, `${fmtDate(j.created_at)} · ${j.error || j.progress || ""}`)),
            el("span", { class: `pill ${j.status === "completed" ? "ok" : j.status === "failed" ? "failed" : ""}` }, j.status),
          ),
        )
      : [el("li", { class: "meta" }, "Nothing has run since the service started.")]),
  );
}

function scheduleCard(s) {
  const status = s.last_status
    ? el("span", { class: `pill ${s.last_status}` }, s.last_status === "ok" ? "sent" : s.last_status)
    : null;
  const del = el("button", { class: "danger" }, "Delete");
  del.addEventListener("click", async () => {
    if (del.dataset.armed !== "1") {
      del.dataset.armed = "1";
      del.textContent = "Tap again to delete";
      setTimeout(() => { del.dataset.armed = ""; del.textContent = "Delete"; }, 4000);
      return;
    }
    await act(() => api(`/api/schedules/${s.id}`, { method: "DELETE" }), "Schedule deleted.");
  });
  const template = state.templates.find((t) => t.name === s.template_name);
  return el(
    "li",
    { class: "card" },
    el("h3", {}, s.name, " ", s.enabled ? null : el("span", { class: "pill" }, "paused"), " ", status),
    el("div", { class: "meta" }, `${s.description} · ${template ? template.title : s.template_name + " (missing template)"}`),
    el("div", { class: "meta" }, `Period: ${WINDOW_LABELS[s.date_window] || s.date_window}`),
    s.recipients.length ? el("div", { class: "meta" }, `To: ${s.recipients.join(", ")}`) : null,
    ...Object.entries(s.split_recipients || {}).map(([k, v]) => el("div", { class: "meta" }, `${k} file to: ${v.join(", ")}`)),
    s.cc && s.cc.length ? el("div", { class: "meta" }, `Cc: ${s.cc.join(", ")}`) : null,
    el("div", { class: "meta" }, s.enabled ? `Next: ${fmtDate(s.next_run_at)}` : "Paused"),
    s.last_run_at ? el("div", { class: "meta" }, `Last: ${fmtDate(s.last_run_at)} · ${s.last_message || ""}`) : null,
    s.last_reports && s.last_reports.length && s.last_status === "ok" ? el("div", { class: "meta" }, "Reports are in Recent reports.") : null,
    el(
      "div",
      { class: "row" },
      el("button", { onclick: () => act(() => api(`/api/schedules/${s.id}/run`, { method: "POST" }), "Started. It is emailed when done.") }, "Run & send now"),
      el("button", { onclick: () => openForm(s) }, "Edit"),
      el("button", { onclick: () => act(() => api(`/api/schedules/${s.id}`, { method: "PUT", body: { enabled: !s.enabled } }), s.enabled ? "Paused." : "Resumed.") }, s.enabled ? "Pause" : "Resume"),
      del,
    ),
  );
}

async function act(fn, okText) {
  try {
    await fn();
    banner(okText);
  } catch (err) {
    banner(err.message, "error");
  }
  await refresh();
}

// ---------------------------------------------------------------------------------------------
// schedule form

function setFrequency(f) {
  frequency = f;
  $("s-frequency").querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.f === f));
  $("s-weekday-wrap").hidden = f !== "weekly";
  $("s-day-wrap").hidden = !["monthly", "quarterly", "yearly"].includes(f);
  $("s-month-wrap").hidden = f !== "yearly";
}

function openForm(s = null) {
  editingId = s ? s.id : null;
  $("schedule-form-title").textContent = s ? "Edit schedule" : "New schedule";
  $("schedule-error").textContent = "";
  $("s-name").value = s ? s.name : "";
  templateOptions($("s-template"), s ? s.template_name : undefined);
  $("s-frequency").replaceChildren(
    ...state.frequencies.map((f) => el("button", { type: "button", "data-f": f, onclick: () => setFrequency(f) }, FREQ_LABELS[f] || f)),
  );
  options($("s-weekday"), WEEKDAYS.map((d, i) => [String(i), d]), String(s ? s.weekday : 0));
  options($("s-month"), MONTHS.map((m, i) => [String(i + 1), m]), String(s ? s.month : 1));
  options($("s-day"), Array.from({ length: 28 }, (_, i) => [String(i + 1), String(i + 1)]), String(s ? s.day : 1));
  options($("s-window"), state.windows.map((w) => [w, WINDOW_LABELS[w] || w]), s ? s.date_window : "auto");
  $("s-time").value = s ? s.time : "07:00";
  $("s-recipients").value = s ? s.recipients.join(", ") : "";
  $("s-split").value = s ? splitText(s.split_recipients) : "";
  $("s-cc").value = s && s.cc ? s.cc.join(", ") : "";
  $("s-enabled").checked = s ? s.enabled : true;
  setFrequency(s ? s.frequency : "monthly");
  $("schedule-form").hidden = false;
  $("schedule-form").scrollIntoView({ behavior: "smooth", block: "start" });
  $("s-name").focus();
}

$("new-schedule").addEventListener("click", () => openForm());
$("s-cancel").addEventListener("click", () => { $("schedule-form").hidden = true; });

$("schedule-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = {
    name: $("s-name").value.trim(),
    template_name: $("s-template").value,
    frequency,
    time: $("s-time").value,
    weekday: Number($("s-weekday").value),
    day: Number($("s-day").value),
    month: Number($("s-month").value),
    date_window: $("s-window").value,
    recipients: $("s-recipients").value.split(/[,;\s]+/).filter(Boolean),
    split_recipients: parseSplit($("s-split").value),
    cc: $("s-cc").value.split(/[,;\s]+/).filter(Boolean),
    enabled: $("s-enabled").checked,
  };
  try {
    if (editingId) await api(`/api/schedules/${editingId}`, { method: "PUT", body });
    else await api("/api/schedules", { method: "POST", body });
    $("schedule-form").hidden = true;
    banner("Schedule saved.");
    await refresh();
  } catch (err) {
    $("schedule-error").textContent = err.message;
  }
});

// ---------------------------------------------------------------------------------------------
// run now

$("run-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = e.submitter;
  btn.disabled = true;
  try {
    const { job } = await api("/api/run", {
      method: "POST",
      body: { template_name: $("run-template").value, date_window: $("run-window").value || null, email_to: $("run-email").value },
    });
    await watchJob(job.job_id, $("run-progress"));
  } catch (err) {
    banner(err.message, "error");
  } finally {
    btn.disabled = false;
  }
});

async function watchJob(jobId, box) {
  box.hidden = false;
  box.replaceChildren("Starting...");
  for (;;) {
    let job;
    try {
      job = await api(`/api/jobs/${jobId}`);
    } catch (err) {
      box.replaceChildren(err.message);
      return;
    }
    if (job.status === "completed") {
      const files = (job.result && job.result.files) || [];
      const sent = job.result && job.result.emailed_to;
      box.replaceChildren(
        el("div", {}, sent && sent.length ? `Done, emailed to ${sent.join(", ")}.` : "Done."),
        ...files.map(fileLink),
      );
      refresh();
      return;
    }
    if (job.status === "failed" || job.status === "cancelled") {
      box.replaceChildren(el("div", { class: "error" }, job.error || job.status));
      refresh();
      return;
    }
    box.replaceChildren(job.progress || job.status);
    await new Promise((r) => setTimeout(r, 3000));
  }
}

// ---------------------------------------------------------------------------------------------
// activity buttons

$("portal-sign-in").addEventListener("click", () =>
  act(() => api("/api/portal/sign-in", { method: "POST" }), "Signing in to GlobalWits. Check Recent runs."),
);
$("test-email").addEventListener("click", async () => {
  try {
    const res = await api("/api/test-email", { method: "POST", body: {} });
    banner(res.message);
  } catch (err) {
    banner(err.message, "error");
  }
});

// ---------------------------------------------------------------------------------------------
// startup

async function refresh() {
  try {
    state = await api("/api/state");
    render();
  } catch { /* api() already handled login */ }
}

async function start() {
  const s = await api("/api/session");
  if (!s.logged_in) return showLogin();
  $("login").hidden = true;
  $("app").hidden = false;
  await refresh();
}

setInterval(() => { if (!$("app").hidden && document.visibilityState === "visible") refresh(); }, 30000);
start();
