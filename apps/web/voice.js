// Script for /voice-web. Served as a file so the page can forbid inline scripts (CSP).
"use strict";
const T = {
  ar: {
    subtitle: "مساعد صوتي للمستشفى · نسخة تجريبية", new: "محادثة جديدة",
    notice: "نسخة تجريبية ببيانات وهمية، مش جهاز طبي ومش بتشخّص. في الطوارئ اتصل بـ ١٢٣.",
    chatTitle: "المحادثة", emptyTitle: "اتكلم مع المساعد",
    emptyBody: "دوس على الزرار وخليك دايس وانت بتتكلم، وسيبه لما تخلص. أو اكتب رسالتك تحت.",
    send: "إرسال", placeholder: "أو اكتب هنا…",
    micIdle: "دوس واتكلم", micRec: "بسجّل… سيب الزرار لما تخلص", micBusy: "بفكّر…",
    thinking: "المساعد بيفكّر…", transcribing: "🎙️ بحوّل كلامك لنص…",
    notHeard: "(مسمعتش كلام واضح)", heard: "اتسمع", confidence: "الوضوح",
    progress: "مراحل المحادثة", triage: "مستوى الخطورة", appointment: "الميعاد", page: "استدعاء الطبيب",
    inbox: "رسائل SMS (تجريبي)", inboxNote: "الرسايل مش بتتبعت فعلا في النسخة التجريبية، بتظهر هنا.",
    lastTurn: "آخر رد", timingNote: "على معالج الجهاز، من غير كارت شاشة.",
    sec: "ث", stt: "تحويل الكلام لنص", agents: "الوكلاء", tts: "تحويل النص لكلام",
    steps: ["التعرّف عليك", "الموافقة", "تقييم الأعراض", "الحجز / المتابعة"],
    bands: { none: "لسه", green: "رعاية ذاتية", yellow: "روتيني", orange: "عاجل النهارده", red: "طوارئ" },
    hints: { phone: "قول أو اكتب رقم موبايلك (01…)، أو قول «مش عايز» عشان نكمل من غير ملف.",
             otp: "اكتب الكود اللي من ٦ أرقام اللي وصلك في رسالة.", consent: "قول «أيوه» أو «لأ».",
             slot: "قول رقم الميعاد (١ أو ٢ أو ٣)، أو «لأ».",
             reminder: "عايز رسالة تذكير قبل الميعاد؟ قول «أيوه» أو «لأ».", triage: "احكي أكتر عن الأعراض." },
    ended: "المحادثة خلصت. ابدأ محادثة جديدة لو محتاج حاجة تانية.",
    micDenied: "مش قادر أوصل للميكروفون. اسمح بيه من المتصفح، أو اكتب رسالتك.",
    micUnsupported: "المتصفح ده مش بيدعم التسجيل. اكتب رسالتك.",
    error: "حصلت مشكلة. جرّب تاني أو اكتب رسالتك.", expired: "المحادثة دي انتهت على السيرفر، بدأنا واحدة جديدة.",
    when: "الوقت", doctor: "الطبيب", where: "المكان", ref: "رقم الحجز", status: "الحالة", clinician: "الطبيب",
    pageStatus: { open: "بنستنى رد", acknowledged: "الطبيب استلم", resolved: "اتحلت" },
  },
  en: {
    subtitle: "Hospital voice assistant · demo", new: "New conversation",
    notice: "Demo on synthetic data. Not a medical device and does not diagnose. In an emergency in Egypt, call 123.",
    chatTitle: "Conversation", emptyTitle: "Talk to the assistant",
    emptyBody: "Press and hold the button while you speak, then let go. Or type below.",
    send: "Send", placeholder: "Or type here…",
    micIdle: "Hold to talk", micRec: "Recording… let go when you finish", micBusy: "Thinking…",
    thinking: "The assistant is thinking…", transcribing: "🎙️ Transcribing…",
    notHeard: "(no clear speech)", heard: "heard", confidence: "clarity",
    progress: "Conversation steps", triage: "Urgency", appointment: "Appointment", page: "Doctor paged",
    inbox: "SMS (demo)", inboxNote: "In the demo, messages are not really sent; they appear here.",
    lastTurn: "Last reply", timingNote: "On a CPU, no GPU.",
    sec: "s", stt: "Speech to text", agents: "Agents", tts: "Text to speech",
    steps: ["Identify", "Consent", "Assess symptoms", "Book / follow up"],
    bands: { none: "Not yet", green: "Self-care", yellow: "Routine", orange: "Urgent today", red: "Emergency" },
    hints: { phone: "Say or type your mobile number (01…), or say \"no\" to continue without a file.",
             otp: "Type the 6-digit code we sent by SMS.", consent: "Say \"yes\" or \"no\".",
             slot: "Say the number of the appointment (1, 2 or 3), or \"no\".",
             reminder: "Want a text reminder before the appointment? Say \"yes\" or \"no\".", triage: "Tell me more about your symptoms." },
    ended: "This conversation has ended. Start a new one if you need anything else.",
    micDenied: "I can't reach the microphone. Allow it in the browser, or type your message.",
    micUnsupported: "This browser can't record audio. Please type.",
    error: "Something went wrong. Try again or type your message.", expired: "That conversation expired on the server; started a new one.",
    when: "When", doctor: "Doctor", where: "Where", ref: "Reference", status: "Status", clinician: "Clinician",
    pageStatus: { open: "waiting for a reply", acknowledged: "acknowledged", resolved: "resolved" },
  },
};
const STEP_OF = { intake: 0, identify: 0, consent: 1, history: 2, triage: 2, self_care: 3, schedule: 3,
                  escalate: 3, confirm: 3, reminder: 3, followup: 3, end: 4, refuse: 4 };
const MAX_SECONDS = 30;
const $ = (id) => document.getElementById(id);
const ui = { lang: "ar", sessionId: null, busy: false, ended: false, awaiting: null,
             rec: null, stream: null, chunks: [], startedAt: 0, toggle: false, timer: null, player: null,
             meter: null };
const t = (k) => T[ui.lang][k];

function applyLang() {
  document.documentElement.lang = ui.lang === "ar" ? "ar" : "en";
  document.documentElement.dir = ui.lang === "ar" ? "rtl" : "ltr";
  document.querySelectorAll("[data-t]").forEach((el) => { el.textContent = t(el.dataset.t); });
  document.querySelectorAll(".seg button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.lang === ui.lang)));
  $("text").placeholder = t("placeholder");
  $("text").setAttribute("aria-label", t("placeholder"));
  setMicState(ui.rec ? "rec" : ui.busy ? "busy" : "idle");
  renderSteps(null); renderBand(null); updateHint();
}

function setMicState(s) {
  const mic = $("mic");
  mic.classList.toggle("recording", s === "rec");
  mic.disabled = s === "busy" || ui.ended;
  mic.setAttribute("aria-pressed", String(s === "rec"));
  $("mic-label").textContent = s === "rec" ? t("micRec") : s === "busy" ? t("micBusy") : t("micIdle");
  $("status").textContent = s === "rec" ? t("micRec") : s === "busy" ? t("thinking") : ui.ended ? "" : t("micIdle");
  $("send").disabled = s === "busy" || ui.ended;
}

function updateHint() {
  $("hint").textContent = ui.ended ? t("ended") : (ui.awaiting && t("hints")[ui.awaiting]) || "";
}

function addMsg(kind, text, meta, el) {
  $("empty")?.remove();
  el = el || document.createElement("div");
  el.className = `msg ${kind}`;
  el.textContent = text;
  if (meta) { const m = document.createElement("span"); m.className = "meta"; m.textContent = meta; el.append(m); }
  if (!el.isConnected) $("log").append(el);
  $("log").scrollTop = $("log").scrollHeight;
  return el;
}

function renderSteps(current) {
  const idx = current == null ? -1 : (STEP_OF[current] ?? 2);
  $("steps").replaceChildren(...t("steps").map((label, i) => {
    const li = document.createElement("li");
    li.textContent = label;
    if (i < idx || idx === 4) li.className = "done";
    else if (i === idx) li.className = "active";
    return li;
  }));
}

function renderBand(band) {
  const el = $("band");
  el.className = `band ${band || "none"}`;
  el.textContent = t("bands")[band || "none"];
}

function rows(dl, pairs) {
  dl.replaceChildren(...pairs.filter(([, v]) => v).flatMap(([k, v]) => {
    const dt = document.createElement("dt"); dt.textContent = k;
    const dd = document.createElement("dd"); dd.textContent = v;
    return [dt, dd];
  }));
}

function fmtTime(iso) {
  try {
    return new Intl.DateTimeFormat(ui.lang === "ar" ? "ar-EG" : "en-GB",
      { weekday: "long", day: "numeric", month: "short", hour: "numeric", minute: "2-digit", timeZone: "Africa/Cairo" })
      .format(new Date(iso));
  } catch { return iso; }
}

function render(r) {
  ui.awaiting = r.awaiting; ui.ended = r.end_session;
  renderSteps(r.end_session ? "end" : r.current_step);
  renderBand(r.band);
  $("appt-card").classList.toggle("hidden", !r.appointment);
  if (r.appointment) rows($("appt"), [[t("when"), fmtTime(r.appointment.slot_start)],
    [t("doctor"), r.appointment.doctor_name], [t("where"), r.appointment.location], [t("ref"), r.appointment.appointment_id]]);
  $("page-card").classList.toggle("hidden", !r.escalation);
  if (r.escalation) rows($("page"), [[t("ref"), r.escalation.page_id],
    [t("status"), t("pageStatus")[r.escalation.status] || r.escalation.status], [t("clinician"), r.escalation.clinician_name]]);
  if (r.demo_sms && r.demo_sms.length) {
    $("sms-card").classList.remove("hidden");
    r.demo_sms.forEach((m) => { const d = document.createElement("div"); d.className = "sms"; d.textContent = m.body; $("sms").append(d); });
  }
  const tm = r.timings || {};
  const ms = (v) => (v == null ? "" : `${(v / 1000).toFixed(2)} ${t("sec")}`);
  rows($("timings"), [[t("stt"), ms(tm.stt_ms)], [t("agents"), ms(tm.agents_ms)], [t("tts"), ms(tm.tts_ms)],
    [t("confidence"), r.heard && r.heard.confidence != null ? `${Math.round(r.heard.confidence * 100)}%` : ""]]);
  updateHint();
}

function stopPlayback() {
  if (ui.player) { ui.player.pause(); ui.player = null; }
  if ("speechSynthesis" in window) speechSynthesis.cancel();
}

function speak(r) {
  stopPlayback();
  if (r.audio && r.audio.url) {
    ui.player = new Audio(r.audio.url);
    ui.player.play().catch(() => browserVoice(r.replies));
  } else {
    browserVoice(r.replies);
  }
}

function browserVoice(replies) {        // server speech unavailable: the browser reads the reply
  if (!("speechSynthesis" in window) || !replies.length) return;
  const u = new SpeechSynthesisUtterance(replies.join(" "));
  u.lang = ui.lang === "ar" ? "ar-EG" : "en-US";
  speechSynthesis.speak(u);
}

async function send(form, pending) {     // pending: the placeholder bubble of a recording
  ui.busy = true; setMicState("busy");
  if (ui.sessionId) form.append("session_id", ui.sessionId);
  form.append("language", ui.lang === "ar" ? "ar-EG" : "en");
  try {
    const res = await fetch("/voice-web/turn", { method: "POST", body: form });
    const body = await res.json().catch(() => ({}));
    if (res.status === 404) { reset(); addMsg("sys", t("expired")); return; }
    if (!res.ok) { pending?.remove(); addMsg("sys", body.detail || t("error")); return; }
    if (body.heard) addMsg("me", body.heard.text || t("notHeard"),
      body.heard.text && body.heard.confidence != null ? `${t("heard")} · ${Math.round(body.heard.confidence * 100)}%` : "",
      pending);
    ui.sessionId = body.session_id || ui.sessionId;
    body.replies.forEach((r) => addMsg("bot", r));
    render(body);
    speak(body);
  } catch {
    pending?.remove();
    addMsg("sys", t("error"));
  } finally {
    ui.busy = false; setMicState("idle");
  }
}

// ---- recording ---------------------------------------------------------- //
async function startRecording() {
  if (ui.rec || ui.busy || ui.ended) return;
  if (!navigator.mediaDevices || !window.MediaRecorder) { addMsg("sys", t("micUnsupported")); return; }
  stopPlayback();                                   // barge in: stop the assistant talking
  try {
    ui.stream = ui.stream || await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  } catch { addMsg("sys", t("micDenied")); return; }
  const type = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4"].find((m) => MediaRecorder.isTypeSupported(m)) || "";
  ui.chunks = [];
  ui.rec = new MediaRecorder(ui.stream, type ? { mimeType: type } : undefined);
  ui.rec.ondataavailable = (e) => { if (e.data.size) ui.chunks.push(e.data); };
  ui.rec.onstop = () => {
    const blob = new Blob(ui.chunks, { type: ui.rec.mimeType || "audio/webm" });
    ui.rec = null; meterStop(); setMicState("idle");
    if (blob.size < 1200) return;                   // a click, not speech
    const ext = blob.type.includes("mp4") ? "m4a" : blob.type.includes("ogg") ? "ogg" : "webm";
    const fd = new FormData(); fd.append("audio", blob, `speech.${ext}`);
    send(fd, addMsg("me pending", t("transcribing")));
  };
  ui.rec.start();
  ui.startedAt = Date.now();
  ui.timer = setTimeout(stopRecording, MAX_SECONDS * 1000);
  meterStart();
  setMicState("rec");
}

function stopRecording() {
  clearTimeout(ui.timer); ui.toggle = false;
  if (ui.rec && ui.rec.state === "recording") ui.rec.stop();
}

function meterStart() {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const an = ctx.createAnalyser(); an.fftSize = 512;
    ctx.createMediaStreamSource(ui.stream).connect(an);
    const buf = new Uint8Array(an.fftSize);
    const tick = () => {
      if (!ui.rec) return;
      an.getByteTimeDomainData(buf);
      let peak = 0; for (const v of buf) peak = Math.max(peak, Math.abs(v - 128));
      $("mic").style.setProperty("--level", (1 + Math.min(peak / 128, 1) * 0.35).toFixed(3));
      requestAnimationFrame(tick);
    };
    ui.meter = ctx; tick();
  } catch { /* the level ring is decoration only */ }
}

function meterStop() {
  $("mic").style.setProperty("--level", "1");
  if (ui.meter) { ui.meter.close(); ui.meter = null; }
}

const mic = $("mic");
mic.addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  if (ui.toggle) { stopRecording(); return; }      // second tap ends a tap-started recording
  mic.setPointerCapture(e.pointerId);
  startRecording();
});
mic.addEventListener("pointerup", () => {
  if (!ui.rec) return;
  if (Date.now() - ui.startedAt < 350) ui.toggle = true;   // a quick tap: keep recording until the next tap
  else stopRecording();
});
mic.addEventListener("pointercancel", stopRecording);
mic.addEventListener("click", (e) => {             // keyboard (Enter/Space) toggles
  if (e.detail !== 0) return;
  if (ui.rec) stopRecording(); else { ui.toggle = true; startRecording(); }
});
mic.addEventListener("contextmenu", (e) => e.preventDefault());

$("type").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = $("text").value.trim();
  if (!text || ui.busy || ui.ended) return;
  stopPlayback();
  addMsg("me", text);
  $("text").value = "";
  const fd = new FormData(); fd.append("text", text);
  send(fd);
});

function reset() {
  stopPlayback(); stopRecording();
  Object.assign(ui, { sessionId: null, ended: false, awaiting: null });
  $("log").replaceChildren();
  const empty = document.createElement("div"); empty.className = "empty"; empty.id = "empty";
  const s = document.createElement("strong"); s.dataset.t = "emptyTitle";
  const p = document.createElement("span"); p.dataset.t = "emptyBody";
  empty.append(s, p); $("log").append(empty);
  ["appt-card", "page-card", "sms-card"].forEach((id) => $(id).classList.add("hidden"));
  $("sms").replaceChildren(); $("timings").replaceChildren();
  applyLang();
}

$("new").addEventListener("click", reset);
document.querySelectorAll(".seg button").forEach((b) => b.addEventListener("click", () => {
  if (b.dataset.lang === ui.lang) return;
  ui.lang = b.dataset.lang;
  reset();                                         // a conversation keeps one language
}));
applyLang();
