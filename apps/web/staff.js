// PatientAI staff console. Plain JS, no build step.
// All data comes from the token-protected staff API; everything is rendered with
// textContent only (no HTML parsing), so stored text cannot inject markup.
"use strict";

const TOKEN_KEY = "patientai.staffToken";
const POLL_MS = 5000;
const SLA_S = 30;
const REVIEW_POLL_MS = 15000;
const TABS = [
  { id: "pages", label: "Emergency pages", perm: "pages:read" },
  { id: "reviews", label: "Needs review", perm: "reviews:manage" },
  { id: "sessions", label: "Sessions", perm: "sessions:read" },
  { id: "patients", label: "Patient rights", perm: "patients:rights" },
  { id: "staff", label: "Staff", perm: "staff:read" },
  { id: "sms", label: "SMS outbox", perm: "sms:read" },
  { id: "audit", label: "Audit log", perm: "audit:read" },
];

const $ = (id) => document.getElementById(id);
const state = { me: null, tab: null, pages: [], pagesKey: "", ackChoice: {}, pollTimer: null, tickTimer: null,
                reviews: [], reviewsKey: "", reviewNotes: {}, reviewTimer: null };

// ------------------------------------------------------------------ helpers
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k === "value") node.value = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k in node && typeof v !== "string") node[k] = v;
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

function fmtTime(iso) {
  if (!iso) return "–";
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString(undefined, { dateStyle: "short", timeStyle: "medium" });
}

function secondsSince(iso) { return Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000)); }

function fmtDuration(s) {
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  return m < 60 ? `${m}m ${s % 60}s` : `${Math.floor(m / 60)}h ${m % 60}m`;
}

function bandChip(band) {
  return band ? el("span", { class: `chip band-${band}`, text: band }) : el("span", { class: "muted", text: "–" });
}

let flashTimer;
function flash(msg, bad = false) {
  const f = $("flash");
  f.textContent = msg;
  f.classList.toggle("bad", bad);
  f.hidden = false;
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => { f.hidden = true; }, 6000);
}

const can = (perm) => !!state.me && state.me.permissions.includes(perm);

// ------------------------------------------------------------------ API
class ApiError extends Error {
  constructor(status, detail) { super(detail); this.status = status; }
}

async function api(path, { method = "GET", body } = {}) {
  const token = sessionStorage.getItem(TOKEN_KEY);
  const headers = { "X-Staff-Key": token || "" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body),
                                  cache: "no-store", credentials: "omit" });
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (res.ok) return data;
  const detail = (data && typeof data.detail === "string") ? data.detail : res.statusText;
  if (res.status === 401 && state.me) { signOut("Your session ended or the token was revoked. Sign in again."); }
  throw new ApiError(res.status, detail);
}

function explain(err) {
  if (!(err instanceof ApiError)) return "Could not reach the server.";
  if (err.status === 403) return `Not allowed for your role: ${err.detail}`;
  if (err.status === 429) return "Too many requests. Wait a minute and try again.";
  return err.detail || `Error ${err.status}`;
}

// ------------------------------------------------------------------ sign in / out
async function signIn(token) {
  sessionStorage.setItem(TOKEN_KEY, token);
  try {
    state.me = await api("/admin/me");
  } catch (err) {
    sessionStorage.removeItem(TOKEN_KEY);
    state.me = null;
    throw err;
  }
  showApp();
}

function signOut(message = "") {
  sessionStorage.removeItem(TOKEN_KEY);
  state.me = null;
  clearInterval(state.pollTimer);
  clearInterval(state.tickTimer);
  clearInterval(state.reviewTimer);
  state.pages = []; state.pagesKey = ""; state.ackChoice = {};
  state.reviews = []; state.reviewsKey = ""; state.reviewNotes = {};
  $("flash").hidden = true;
  $("patient-result").replaceChildren();
  $("trace").replaceChildren(el("p", { class: "muted", text: "Select a session to see its decision trace." }));
  document.title = "PatientAI Staff";
  $("app").hidden = true;
  $("who").hidden = true;
  $("login").hidden = false;
  $("token").value = "";
  $("login-error").textContent = message;
  $("token").focus();
}

function showApp() {
  $("login").hidden = true;
  $("app").hidden = false;
  $("who").hidden = false;
  $("who-name").textContent = state.me.name;
  $("who-role").textContent = state.me.role + (state.me.contact_id ? ` · ${state.me.contact_id}` : "");

  const nav = $("tabs");
  nav.replaceChildren();
  const visible = TABS.filter((t) => can(t.perm));
  for (const t of visible) {
    nav.append(el("button", { type: "button", role: "tab", id: `tab-${t.id}`, "aria-controls": `panel-${t.id}`,
                              onclick: () => selectTab(t.id) },
                  t.label, t.id === "pages" ? el("span", { class: "count", id: "open-count", hidden: true })
                    : t.id === "reviews" ? el("span", { class: "count", id: "review-count", hidden: true }) : null));
  }
  if (!visible.length) { flash("Your role has no staff views.", true); return; }
  selectTab(visible[0].id);
  if (can("pages:read")) {
    refreshPages();
    state.pollTimer = setInterval(refreshPages, POLL_MS);
    state.tickTimer = setInterval(tickElapsed, 1000);
  }
  if (can("reviews:manage")) {
    refreshReviews();
    state.reviewTimer = setInterval(refreshReviews, REVIEW_POLL_MS);
  }
}

function selectTab(id) {
  state.tab = id;
  for (const t of TABS) {
    const tab = $(`tab-${t.id}`);
    if (tab) tab.setAttribute("aria-selected", String(t.id === id));
    $(`panel-${t.id}`).hidden = t.id !== id;
  }
  const loaders = { sessions: loadSessions, staff: loadStaff, sms: loadSms, audit: loadAudit };
  if (loaders[id]) loaders[id]();
  if (id === "patients") $("patient-id").focus();
}

// ------------------------------------------------------------------ pages
async function refreshPages() {
  try {
    const pages = await api("/pages");
    pages.sort((a, b) => (a.status === "open") - (b.status === "open") || a.created_at.localeCompare(b.created_at));
    pages.reverse();   // open first, newest first
    const key = JSON.stringify(pages);
    $("pages-updated").textContent = `Updated ${new Date().toLocaleTimeString()}`;
    if (key === state.pagesKey) return;
    state.pagesKey = key;
    state.pages = pages;
    renderPages();
  } catch (err) {
    if (state.me) $("pages-updated").textContent = explain(err);
  }
}

function renderPages() {
  const open = state.pages.filter((p) => p.status === "open").length;
  const badge = $("open-count");
  if (badge) { badge.textContent = String(open); badge.hidden = open === 0; }
  document.title = open ? `(${open}) PatientAI Staff` : "PatientAI Staff";

  const showAll = $("pages-all").checked;
  const list = state.pages.filter((p) => showAll || p.status !== "acknowledged");
  const box = $("pages-list");
  box.replaceChildren();
  if (!list.length) {
    box.append(el("div", { class: "card empty", text: showAll ? "No pages yet." : "No open pages. Emergencies appear here within seconds." }));
    return;
  }
  for (const p of list) box.append(pageCard(p));
  tickElapsed();
}

function parseSbar(summary) {
  const rows = [];
  for (const part of String(summary || "").split(" | ")) {
    const m = part.match(/^([A-Za-z]+)[:=]\s?(.*)$/);
    rows.push(m ? [m[1], m[2]] : ["", part]);
  }
  return rows;
}

function contactName(p, id) {
  const c = (p.chain || []).find((x) => x.contact_id === id);
  return c ? `${c.name} (${id})` : id;
}

function pageCard(p) {
  const statusText = { open: "OPEN", acknowledged: "Acknowledged", unacknowledged: "Nobody acknowledged" }[p.status] || p.status;
  const paged = new Set((p.attempts || []).map((a) => a.contact_id));

  const sbar = el("dl", { class: "sbar" });
  for (const [k, v] of parseSbar(p.summary)) sbar.append(el("dt", { text: k }), el("dd", { text: v }));

  const card = el("article", { class: `card page ${p.status}`, "aria-label": `Page ${p.page_id}` },
    el("div", { class: "page-head" },
      el("strong", { text: statusText }),
      el("span", { class: "chip", text: p.priority }),
      el("span", { class: "muted", text: `${p.page_id} · ${fmtTime(p.created_at)}` }),
      p.status === "open"
        ? el("span", { class: "elapsed", "data-since": p.created_at })
        : null),
    el("div", { text: p.reason }),
    sbar,
    p.patient_phone ? el("div", {}, el("strong", { text: "Call back: " }), el("a", { href: `tel:${p.patient_phone}`, text: p.patient_phone })) : null,
    el("div", { class: "people" }, el("span", { class: "muted", text: "Chain:" }),
      (p.chain || []).map((c) => el("span", { class: `chip${paged.has(c.contact_id) ? " paged" : ""}`,
                                             title: paged.has(c.contact_id) ? "Paged" : "Not paged yet",
                                             text: `${c.name} (${c.role})` }))),
    p.attempts && p.attempts.length
      ? el("div", { class: "muted small", text: "Paged: " + p.attempts.map((a) => `${a.name} by ${a.method} at ${new Date(a.sent_at).toLocaleTimeString()}`).join(", ") })
      : null,
    p.status === "acknowledged"
      ? el("div", { class: "small", text: `Acknowledged by ${contactName(p, p.acknowledged_by)} at ${fmtTime(p.acknowledged_at)}` })
      : null,
    p.status !== "acknowledged" && can("pages:ack") ? ackControls(p) : null);
  return card;
}

function ackControls(p) {
  const chain = p.chain || [];
  const box = el("div", { class: "ack" });
  if (state.me.role === "admin") {
    const sel = el("select", { "aria-label": "Acknowledge on behalf of",
                               onchange: (e) => { state.ackChoice[p.page_id] = e.target.value; } },
      chain.map((c) => el("option", { value: c.contact_id, text: `${c.name} (${c.role})` })));
    if (state.ackChoice[p.page_id]) sel.value = state.ackChoice[p.page_id];
    box.append(sel, el("button", { class: "danger", type: "button", text: "Acknowledge",
                                   onclick: (e) => acknowledge(p, sel.value, e.target) }));
    return box;
  }
  const mine = chain.some((c) => c.contact_id === state.me.contact_id);
  box.append(el("button", { class: "danger", type: "button", disabled: !mine, text: "I'm on it: acknowledge",
                            onclick: (e) => acknowledge(p, null, e.target) }));
  if (!mine) box.append(el("span", { class: "muted small",
    text: state.me.contact_id ? "You are not on this page's escalation chain." : "Your account has no roster id." }));
  return box;
}

async function acknowledge(p, contactId, button) {
  button.disabled = true;
  try {
    const res = await api(`/pages/${encodeURIComponent(p.page_id)}/ack`, { method: "POST",
                                                                         body: contactId ? { contact_id: contactId } : {} });
    flash(`Page ${p.page_id} acknowledged by ${contactName(res, res.acknowledged_by)}.`);
    delete state.ackChoice[p.page_id];
  } catch (err) {
    flash(explain(err), true);
    button.disabled = false;
  }
  refreshPages();
}

function tickElapsed() {
  for (const node of document.querySelectorAll(".elapsed[data-since]")) {
    const s = secondsSince(node.dataset.since);
    node.textContent = `${fmtDuration(s)} waiting (target ${SLA_S}s)`;
    node.classList.toggle("late", s > SLA_S);
  }
}

// ------------------------------------------------------------------ clinician review queue
const OUTCOMES = { agree: "Agree with the plan", called_patient: "Called the patient", changed_plan: "Changed the plan" };

async function refreshReviews() {
  try {
    const status = $("reviews-done").checked ? "done" : "pending";
    const [rows, pending] = await Promise.all([
      api(`/admin/reviews?status=${status}`),
      status === "pending" ? null : api("/admin/reviews?status=pending"),
    ]);
    const open = (pending || rows).length;
    const badge = $("review-count");
    if (badge) { badge.textContent = String(open); badge.hidden = open === 0; }
    $("reviews-updated").textContent = `Updated ${new Date().toLocaleTimeString()}`;
    const key = status + JSON.stringify(rows.map((r) => [r.session_id, r.minutes_waiting, r.late, r.review]));
    if (key === state.reviewsKey) return;
    state.reviewsKey = key;
    state.reviews = rows;
    renderReviews();
  } catch (err) {
    if (state.me) $("reviews-updated").textContent = explain(err);
  }
}

function symptomLine(s) {
  const bits = [s.name.replaceAll("_", " ")];
  if (s.severity !== null && s.severity !== undefined) bits.push(`severity ${s.severity}/10`);
  if (s.duration_hours !== null && s.duration_hours !== undefined) bits.push(fmtHours(s.duration_hours));
  return bits.join(" · ");
}

function fmtHours(h) {
  return h < 48 ? `${Math.round(h)} h` : `${Math.round(h / 24)} days`;
}

function renderReviews() {
  const box = $("reviews-list");
  box.replaceChildren();
  if (!state.reviews.length) {
    box.append(el("div", { class: "card empty", text: $("reviews-done").checked
      ? "No reviews recorded yet." : "Nothing waiting. Orange and unclear triage results appear here." }));
    return;
  }
  for (const r of state.reviews) box.append(reviewCard(r));
}

function reviewCard(r) {
  const facts = el("dl", { class: "sbar" });
  const add = (k, v) => { if (v !== null && v !== undefined && v !== "") facts.append(el("dt", { text: k }), el("dd", { text: v })); };
  add("Symptoms", (r.symptoms || []).map(symptomLine).join("; ") || "not clear from the conversation");
  add("Age", r.age);
  add("Pregnant", r.pregnant ? "yes" : null);
  add("Conditions", (r.conditions || []).join(", "));
  add("Why", r.why);
  add("Clinic", r.specialty ? r.specialty.replaceAll("_", " ") : null);
  add("Appointment", r.appointment ? `${r.appointment.appointment_id} · ${fmtTime(r.appointment.start)}` : "none booked");
  add("Patient", r.patient_id || "not identified");

  const card = el("article", { class: `card page review${r.late ? " late" : ""}`, "aria-label": `Review ${r.session_id}` },
    el("div", { class: "page-head" },
      bandChip(r.band),
      el("strong", { text: r.next_action.replaceAll("_", " ") }),
      el("span", { class: "muted", text: `${r.channel} · ${fmtTime(r.flagged_at)}` }),
      r.review ? null : el("span", { class: `elapsed${r.late ? " late" : ""}`,
                                     text: `${fmtDuration(r.minutes_waiting * 60)} waiting (target ${r.target_minutes} min)` })),
    facts,
    r.patient_phone ? el("div", {}, el("strong", { text: "Call: " }), el("a", { href: `tel:${r.patient_phone}`, text: r.patient_phone }),
                         r.phone_verified ? null : el("span", { class: "muted small", text: " (not verified)" })) : null);

  if (r.review) {
    card.append(el("div", { class: "small", text:
      `${OUTCOMES[r.review.outcome] || r.review.outcome} · ${r.review.by} · ${fmtTime(r.review.at)}` +
      (r.review.note ? ` · "${r.review.note}"` : "") }));
    return card;
  }
  const note = el("textarea", { rows: 2, maxlength: 500, placeholder: "Note (optional, max 500 characters)",
                                "aria-label": "Review note", value: state.reviewNotes[r.session_id] || "",
                                oninput: (e) => { state.reviewNotes[r.session_id] = e.target.value; } });
  const buttons = el("div", { class: "ack" }, Object.entries(OUTCOMES).map(([value, label]) =>
    el("button", { type: "button", class: value === "agree" ? "primary" : "ghost", text: label,
                   onclick: (e) => closeReview(r, value, note.value, e.target) })));
  card.append(note, buttons);
  return card;
}

async function closeReview(r, outcome, note, button) {
  for (const b of button.parentElement.querySelectorAll("button")) b.disabled = true;
  try {
    await api(`/admin/reviews/${encodeURIComponent(r.session_id)}`, { method: "POST", body: { outcome, note } });
    delete state.reviewNotes[r.session_id];
    flash(`Review recorded: ${OUTCOMES[outcome]}.`);
  } catch (err) {
    flash(explain(err), true);
    for (const b of button.parentElement.querySelectorAll("button")) b.disabled = false;
  }
  state.reviewsKey = "";
  refreshReviews();
}

// ------------------------------------------------------------------ sessions
async function loadSessions() {
  const tbody = $("sessions-table").tBodies[0];
  try {
    const active = $("sessions-active").checked;
    const rows = await api(`/admin/sessions${active ? "?active=true" : ""}`);
    rows.sort((a, b) => String(b.started_at).localeCompare(String(a.started_at)));
    tbody.replaceChildren();
    if (!rows.length) tbody.append(el("tr", {}, el("td", { colspan: 6, class: "muted", text: "No sessions." })));
    for (const s of rows) {
      const tr = el("tr", { tabindex: 0, "data-id": s.session_id,
                            onclick: () => showTrace(s.session_id, tr),
                            onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); showTrace(s.session_id, tr); } } },
        el("td", { text: fmtTime(s.started_at) }),
        el("td", { text: s.channel }),
        el("td", { text: s.patient_id || "–" }),
        el("td", { text: s.end_session ? `ended (${s.end_reason || "done"})` : s.current_step }),
        el("td", {}, bandChip(s.band)),
        el("td", { text: s.turns }));
      tbody.append(tr);
    }
  } catch (err) {
    tbody.replaceChildren(el("tr", {}, el("td", { colspan: 6, class: "error", text: explain(err) })));
  }
}

async function showTrace(id, row) {
  for (const r of $("sessions-table").tBodies[0].rows) r.removeAttribute("aria-selected");
  row.setAttribute("aria-selected", "true");
  const box = $("trace");
  box.replaceChildren(el("p", { class: "muted", text: "Loading…" }));
  try {
    const t = await api(`/admin/sessions/${encodeURIComponent(id)}/trace`);
    const facts = [
      ["Session", t.session_id], ["Channel", t.channel], ["Patient", t.patient_id || "not identified"],
      ["Phone verified", t.phone_verified ? "yes" : "no"], ["Step", t.current_step],
      ["Band", t.band || "–"], ["Appointment", t.appointment_id || "–"], ["Page", t.page_id || "–"],
      ["Ended", t.end_session ? (t.end_reason || "yes") : "no"],
    ];
    const dl = el("dl");
    for (const [k, v] of facts) dl.append(el("dt", { text: k }), el("dd", { text: v }));
    const steps = el("ol");
    for (const line of t.trace || []) steps.append(el("li", { text: line }));
    box.replaceChildren(el("h3", { text: "Decision trace" }), dl,
      (t.trace || []).length ? steps : el("p", { class: "muted", text: "No trace steps." }),
      t.patient_id && can("patients:rights")
        ? el("button", { class: "ghost", type: "button", text: "Open patient rights",
                         onclick: () => { selectTab("patients"); $("patient-id").value = t.patient_id; exportPatient(t.patient_id); } })
        : null);
  } catch (err) {
    box.replaceChildren(el("p", { class: "error", text: explain(err) }));
  }
}

// ------------------------------------------------------------------ patients
async function exportPatient(id) {
  const out = $("patient-result");
  out.replaceChildren(el("p", { class: "muted", text: "Loading…" }));
  try {
    const data = await api(`/admin/patients/${encodeURIComponent(id)}/export`);
    const json = JSON.stringify(data, null, 2);
    const blob = new Blob([json], { type: "application/json" });
    const activeScopes = [...new Set((data.consent || []).filter((c) => !c.revoked_at).map((c) => c.scope))];
    const dl = el("dl", { class: "sbar" });
    for (const [k, v] of [["Patient", data.patient_id], ["Name", data.name], ["Phone", data.phone],
                          ["Episodes", (data.episodes || []).length],
                          ["Active consent", activeScopes.join(", ") || "none"]]) {
      dl.append(el("dt", { text: k }), el("dd", { text: v }));
    }
    out.replaceChildren(
      el("div", { class: "card pad stack" }, dl,
        el("div", { class: "row" },
          el("a", { class: "ghost button-link", href: URL.createObjectURL(blob), download: `${data.patient_id}-export.json`,
                    text: "Download JSON" }),
          el("button", { class: "ghost", type: "button", disabled: !activeScopes.length, text: "Withdraw consent…",
                         onclick: () => withdrawConsent(data.patient_id, activeScopes) }),
          el("button", { class: "danger", type: "button", text: "Erase patient…", onclick: () => erasePatient(data.patient_id) }))),
      el("details", {}, el("summary", { text: "Full export" }), el("pre", { text: json })));
  } catch (err) {
    out.replaceChildren(el("p", { class: "error", text: err.status === 404 ? `No patient ${id}.` : explain(err) }));
  }
}

function confirmDialog(title, body, extra, okText, ready = () => true) {
  return new Promise((resolve) => {
    const dlg = $("confirm");
    $("confirm-title").textContent = title;
    $("confirm-body").textContent = body;
    $("confirm-extra").replaceChildren(...(extra ? [extra] : []));
    const ok = $("confirm-ok");
    ok.textContent = okText;
    const check = () => { ok.disabled = !ready(); };
    $("confirm-extra").oninput = check;
    check();
    dlg.onclose = () => resolve(dlg.returnValue === "ok");
    dlg.returnValue = "";
    dlg.showModal();
  });
}

async function withdrawConsent(id, scopes) {
  const sel = el("select", { "aria-label": "Consent scope" }, scopes.map((s) => el("option", { value: s, text: s })));
  const yes = await confirmDialog("Withdraw consent",
    `Stop using ${id}'s data for the chosen purpose. The patient can give consent again later.`, sel, "Withdraw");
  if (!yes) return;
  try {
    const res = await api(`/admin/patients/${encodeURIComponent(id)}/consent/withdraw`, { method: "POST", body: { scope: sel.value } });
    flash(res.revoked ? `Consent "${res.scope}" withdrawn for ${id}.` : `No active "${res.scope}" consent for ${id}.`);
    exportPatient(id);
  } catch (err) { flash(explain(err), true); }
}

async function erasePatient(id) {
  const input = el("input", { type: "text", "aria-label": `Type ${id} to confirm`, placeholder: id, autocomplete: "off" });
  const box = el("div", {}, el("label", { text: `Type ${id} to confirm` }), input);
  const yes = await confirmDialog("Erase patient",
    `This permanently deletes ${id}'s profile, history and sessions. The audit log keeps hashes only. This cannot be undone.`,
    box, "Erase permanently", () => input.value.trim() === id);
  if (!yes) return;
  try {
    await api(`/admin/patients/${encodeURIComponent(id)}`, { method: "DELETE" });
    flash(`Patient ${id} erased.`);
    $("patient-result").replaceChildren();
    $("patient-id").value = "";
  } catch (err) { flash(explain(err), true); }
}

// ------------------------------------------------------------------ staff / sms / audit
async function fillTable(tableId, cols, loader, emptyText) {
  const tbody = $(tableId).tBodies[0];
  try {
    const rows = await loader();
    tbody.replaceChildren();
    if (!rows.length) tbody.append(el("tr", {}, el("td", { colspan: cols, class: "muted", text: emptyText })));
    return { tbody, rows };
  } catch (err) {
    tbody.replaceChildren(el("tr", {}, el("td", { colspan: cols, class: "error", text: explain(err) })));
    return { tbody, rows: [] };
  }
}

async function loadStaff() {
  const { tbody, rows } = await fillTable("staff-table", 4, () => api("/admin/staff"),
    "No staff users yet. Only the break-glass key is configured.");
  for (const u of rows) {
    tbody.append(el("tr", {}, el("td", { text: u.name }), el("td", { text: u.role }),
      el("td", { text: u.contact_id || "–" }), el("td", { class: "small", text: u.permissions.join(", ") })));
  }
}

async function loadSms() {
  const { tbody, rows } = await fillTable("sms-table", 3, () => api("/admin/sms/outbox"), "No messages.");
  for (const m of rows.slice().reverse()) {
    tbody.append(el("tr", {}, el("td", { text: fmtTime(m.sent_at) }), el("td", { text: m.to }), el("td", { text: m.body })));
  }
}

async function loadAudit() {
  const status = $("audit-status");
  let verified = null;
  const { tbody, rows } = await fillTable("audit-table", 5, async () => {
    const res = await api("/admin/audit?limit=200");
    verified = res.verified;
    status.textContent = `${res.verified ? "Chain verified" : "CHAIN BROKEN"} · ${res.total} entries`;
    return res.entries;
  }, "No entries.");
  status.className = verified === null ? "chip" : `chip ${verified ? "ok" : "bad"}`;
  if (verified === null) status.textContent = "";
  for (const e of rows) {
    tbody.append(el("tr", {}, el("td", { text: fmtTime(e.ts) }), el("td", { text: e.actor }), el("td", { text: e.action }),
      el("td", { text: [e.agent, e.tool].filter(Boolean).join(" / ") || "–" }),
      el("td", { class: "hash", title: e.entry_hash, text: e.entry_hash.slice(0, 12) })));
  }
}

// ------------------------------------------------------------------ wiring
document.addEventListener("DOMContentLoaded", () => {
  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const token = $("token").value.trim();
    $("login-error").textContent = "";
    try { await signIn(token); }
    catch (err) { $("login-error").textContent = err.status === 401 ? "That token is not valid." : explain(err); }
  });
  $("signout").addEventListener("click", () => signOut());
  $("pages-all").addEventListener("change", renderPages);
  $("reviews-done").addEventListener("change", () => { state.reviewsKey = ""; refreshReviews(); });
  $("sessions-active").addEventListener("change", loadSessions);
  $("sessions-refresh").addEventListener("click", loadSessions);
  $("sms-refresh").addEventListener("click", loadSms);
  $("audit-refresh").addEventListener("click", loadAudit);
  $("patient-form").addEventListener("submit", (e) => { e.preventDefault(); exportPatient($("patient-id").value.trim()); });

  if (sessionStorage.getItem(TOKEN_KEY)) {
    signIn(sessionStorage.getItem(TOKEN_KEY)).catch(() => signOut("Sign in again."));
  } else {
    signOut();
  }
});
