"use strict";
/* Shared helpers and app-wide state. Loaded first. */

const $ = (id) => document.getElementById(id);
const HOUR = 3600e3, DAY = 24 * HOUR;

const App = {
  config: { weight_unit: "lb", distance_unit: "mi", default_goal_hours: 16, calendar_feed: false },
  fast: { active: null, history: [] },
  weights: [],
  exercises: [],
  upcoming: [],         // events from today forward (for Calendar + meal quick-picks)
  feedError: null,
  skew: 0,              // server clock - device clock (ms)
};

const now = () => new Date(Date.now() + App.skew);
const wide = () => matchMedia("(min-width: 820px)").matches;

// ------------------------------------------------------------------ formatting
const pad = (n) => String(n).padStart(2, "0");

function hms(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(s / 3600)}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}`;
}
function hm(ms, withSeconds = false) {
  const s = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
  let out = h ? `${h}h ${pad(m)}m` : `${m}m`;
  if (withSeconds) out += ` ${pad(s % 60)}s`;
  return out;
}
const days = (ms) => (ms / DAY).toFixed(2);
const num = (v, digits = 1) => (+v).toFixed(digits).replace(/\.0+$/, "");

const timeFmt = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
const dowFmt = new Intl.DateTimeFormat(undefined, { weekday: "short" });
const dateFmt = new Intl.DateTimeFormat(undefined, { weekday: "short", month: "short", day: "numeric" });
const shortDateFmt = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });

function startOfDay(d) { const x = new Date(d); x.setHours(0, 0, 0, 0); return x; }
function startOfMonth(d) { return new Date(d.getFullYear(), d.getMonth(), 1); }
function dayKey(d) { return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; }
function fromDayKey(k) { const [y, m, d] = k.split("-").map(Number); return new Date(y, m - 1, d); }
function toLocalInput(d) { return d ? `${dayKey(d)}T${pad(d.getHours())}:${pad(d.getMinutes())}` : ""; }
function fromLocalInput(v) { return v ? new Date(v).toISOString() : null; }

/** Relative day label: "Today", "Tomorrow", "Sat", "Mon, Dec 7". */
function dayLabel(d) {
  const diff = Math.round((startOfDay(d) - startOfDay(now())) / DAY);
  if (diff === 0) return "Today";
  if (diff === 1) return "Tomorrow";
  if (diff === -1) return "Yesterday";
  if (Math.abs(diff) < 7) return dowFmt.format(d);
  return dateFmt.format(d);
}
/** "Today 2:30 PM", "Sat 2:30 PM", "Mon, Dec 7, 2:30 PM". */
function when(d) {
  const l = dayLabel(d);
  return l.includes(",") ? `${l}, ${timeFmt.format(d)}` : `${l} ${timeFmt.format(d)}`;
}
/** Mid-sentence: "today at 2:30 PM", "Sat at 2:30 PM". */
function whenInline(d) {
  const l = dayLabel(d);
  return `${/^(Today|Tomorrow|Yesterday)$/.test(l) ? l.toLowerCase() : l} at ${timeFmt.format(d)}`;
}

/** An event's local Date and its day key (all-day events are plain dates). */
function eventDate(ev) { return ev.all_day ? fromDayKey(ev.start) : new Date(ev.start); }
function eventDayKey(ev) { return ev.all_day ? ev.start : dayKey(new Date(ev.start)); }
function eventWhen(ev) { return ev.all_day ? `${dayLabel(fromDayKey(ev.start))} · all day` : when(new Date(ev.start)); }

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ----------------------------------------------------------------------- fasts
/** Shared fast classification. Active fasts use "now" as their end. */
const fastStart = (f) => new Date(f.start_utc);
const fastEnd = (f) => (f.end_utc ? new Date(f.end_utc) : now());
const fastMs = (f) => fastEnd(f) - fastStart(f);
const fastMet = (f) => fastMs(f) >= f.goal_hours * HOUR;
const isExtended = (f) => {
  const x = App.config.extended_hours ?? 24;
  return f.goal_hours >= x || fastMs(f) >= x * HOUR;
};
/** "72h", "18h 10m". */
const fastHours = (f) => hm(fastMs(f));

// ------------------------------------------------------------------------- api
async function api(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).error || msg; } catch {}
    throw new Error(msg);
  }
  return res.status === 204 ? null : res.json();
}

/** Multipart upload (for photos). */
async function upload(url, formData) {
  const res = await fetch(url, { method: "POST", body: formData });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).error || msg; } catch {}
    throw new Error(msg);
  }
  return res.json();
}

// ------------------------------------------------------------- list rendering
/**
 * Render rows into a <ul>. Each row: {kind, title, sub, value, valueSub, met, onClick}.
 * `limit` caps visible rows; returns whether more exist.
 */
function renderRows(ul, rows, { limit = Infinity, empty = "Nothing yet." } = {}) {
  ul.innerHTML = "";
  if (!rows.length) {
    ul.innerHTML = `<li class="empty">${esc(empty)}</li>`;
    return false;
  }
  for (const r of rows.slice(0, limit)) {
    const li = document.createElement("li");
    if (r.onClick) { li.className = "tap"; li.onclick = r.onClick; }
    li.innerHTML = `
      <span class="k"><i class="kind ${r.kind || ""}"></i></span>
      <span class="t">${esc(r.title)}</span>
      <span class="v ${r.met ? "met" : ""}">${esc(r.value ?? "")}${r.valueSub ? `<small>${esc(r.valueSub)}</small>` : ""}</span>
      <span class="s">${esc(r.sub ?? "")}</span>`;
    ul.append(li);
  }
  return rows.length > limit;
}

// --------------------------------------------------------------- form dialog
/**
 * Generic modal form. fields: [{name, label, type, value, required, options, step, hint}]
 * onSubmit(values) may throw to show an error; onDelete optional.
 */
function formDialog({ title, fields, onSubmit, onDelete, okLabel = "Save" }) {
  const dlg = $("form-dlg");
  $("form-dlg-title").textContent = title;
  $("form-dlg-ok").textContent = okLabel;
  $("form-dlg-err").textContent = "";
  $("form-dlg-delete").hidden = !onDelete;

  const box = $("form-dlg-fields");
  box.innerHTML = "";
  for (const f of fields) {
    const label = document.createElement("label");
    let input;
    if (f.type === "select") {
      input = document.createElement("select");
      for (const [v, text] of f.options) {
        const o = document.createElement("option");
        o.value = v; o.textContent = text;
        input.append(o);
      }
    } else if (f.type === "textarea") {
      input = document.createElement("textarea");
      input.rows = f.rows || 4;
    } else {
      input = document.createElement("input");
      input.type = f.type || "text";
      if (f.accept) input.accept = f.accept;
      if (f.step) input.step = f.step;
      if (f.type === "number") input.inputMode = "decimal";
    }
    input.name = f.name;
    if (f.type === "checkbox") { input.checked = !!f.value; label.className = "check"; }
    else if (f.value != null && f.type !== "file") input.value = f.value;
    input.required = !!f.required;
    label.append(f.label);
    if (!f.required && f.type !== "checkbox") label.insertAdjacentHTML("beforeend", ` <span class="opt">(optional)</span>`);
    label.append(input);
    if (f.hint) label.insertAdjacentHTML("beforeend", `<small>${esc(f.hint)}</small>`);
    box.append(label);
    if (f.onInput) input.addEventListener("input", () => f.onInput(input, box));
  }

  $("form-dlg-form").onsubmit = async (e) => {
    e.preventDefault();
    const values = {};
    for (const el of box.querySelectorAll("input, select, textarea")) {
      values[el.name] = el.type === "checkbox" ? el.checked : el.type === "file" ? el.files[0] : el.value;
    }
    $("form-dlg-ok").disabled = true;
    try {
      await onSubmit(values);
      dlg.close();
    } catch (err) {
      $("form-dlg-err").textContent = err.message;
    } finally {
      $("form-dlg-ok").disabled = false;
    }
  };
  $("form-dlg-delete").onclick = async () => {
    if (!confirm("Delete this entry permanently?")) return;
    try { await onDelete(); dlg.close(); } catch (err) { $("form-dlg-err").textContent = err.message; }
  };
  $("form-dlg-cancel").onclick = () => dlg.close();
  dlg.showModal();
  const first = box.querySelector("input:not([type=checkbox]):not([type=file]), select, textarea");
  if (first && wide()) first.focus();
}
