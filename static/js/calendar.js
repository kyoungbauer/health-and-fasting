"use strict";
/*
 * Calendar view.
 *  - Daily fasts (< extended threshold) fill the day they ended.
 *  - Extended fasts draw a continuous band across every day they cover; the active
 *    one is solid up to today and dashed out to its goal.
 *  - Event (yellow) and activity (blue) dots; tap a day for its details.
 *  - Fast history with bars proportional to duration, filterable daily/extended.
 */

const Cal = (() => {
  let month = startOfMonth(new Date());
  let selected = dayKey(new Date());
  let gridEvents = [];
  let histFilter = "all";
  let histShown = 0;

  /** First and last date shown: whole weeks, spilling into adjacent months. */
  function gridRange() {
    const start = new Date(month.getFullYear(), month.getMonth(), 1 - month.getDay());
    const last = new Date(month.getFullYear(), month.getMonth() + 1, 0);
    const end = new Date(last.getFullYear(), last.getMonth(), last.getDate() + (6 - last.getDay()));
    return { start, end, weeks: Math.round((end - start) / DAY + 1) / 7 };
  }

  async function loadMonth() {
    const { start, end } = gridRange();
    const data = await api("GET", `/api/events?start=${dayKey(start)}&end=${dayKey(end)}`);
    gridEvents = data.events;
    App.feedError = data.feed_error;
  }

  async function loadUpcoming() {
    const today = startOfDay(now());
    const end = new Date(today.getTime() + 30 * DAY);
    const data = await api("GET", `/api/events?start=${dayKey(today)}&end=${dayKey(end)}`);
    App.upcoming = data.events.filter((e) =>
      e.all_day ? e.start >= dayKey(today) : new Date(e.start) >= now());
    App.feedError = data.feed_error;
  }

  function groupBy(items, keyFn) {
    const m = new Map();
    for (const it of items) {
      const k = keyFn(it);
      if (!m.has(k)) m.set(k, []);
      m.get(k).push(it);
    }
    return m;
  }

  const allFasts = () => (App.fast.active ? [App.fast.active, ...App.fast.history] : App.fast.history);

  /** Does fast f appear on local day k? Daily: the day it ended. Extended: every day it covers. */
  function fastOnDay(f, k) {
    if (isExtended(f) || !f.end_utc) return dayKey(fastStart(f)) <= k && k <= dayKey(fastEnd(f));
    return dayKey(fastEnd(f)) === k;
  }

  // ---------------------------------------------------------------- the grid
  function render() {
    const { start: gStart, weeks } = gridRange();
    const idx = (d) => Math.round((startOfDay(d) - gStart) / DAY);
    const lastIdx = weeks * 7 - 1;

    const daily = groupBy(App.fast.history.filter((f) => !isExtended(f)), (f) => dayKey(fastEnd(f)));
    const events = groupBy(gridEvents, eventDayKey);
    const exercise = groupBy(App.exercises, (x) => dayKey(new Date(x.ts)));

    // Extended fasts as grid-index ranges: solid [s, e], dashed (to goal) [e+1, g].
    const spans = [];
    for (const f of allFasts()) {
      if (!isExtended(f)) continue;
      const s = idx(fastStart(f)), e = idx(fastEnd(f));
      const g = f.end_utc ? e : Math.max(e, idx(new Date(fastStart(f).getTime() + f.goal_hours * HOUR)));
      if (g < 0 || s > lastIdx) continue;
      spans.push({ f, s, e, g });
    }
    spans.sort((a, b) => a.s - b.s);

    $("cal-title").textContent = month.toLocaleDateString(undefined, { month: "long", year: "numeric" });
    const cal = $("cal");
    cal.innerHTML = "";

    const dow = document.createElement("div");
    dow.className = "week dow-row";
    const sunday = new Date(2024, 0, 7);
    for (let i = 0; i < 7; i++) {
      dow.insertAdjacentHTML("beforeend",
        `<div class="dow">${new Date(sunday.getTime() + i * DAY).toLocaleDateString(undefined, { weekday: "narrow" })}</div>`);
    }
    cal.append(dow);

    const todayKey = dayKey(now());
    for (let w = 0; w < weeks; w++) {
      const row = document.createElement("div");
      row.className = "week";

      for (let c = 0; c < 7; c++) {
        const d = new Date(gStart.getFullYear(), gStart.getMonth(), gStart.getDate() + w * 7 + c);
        const k = dayKey(d);
        const fs = daily.get(k) || [];
        const el = document.createElement("button");
        el.className = "day" + (d.getMonth() !== month.getMonth() ? " out" : "") + (fs.length ? " has" : "") +
          (k === todayKey ? " today" : "") + (k === selected ? " sel" : "");
        el.style.gridColumn = c + 1;
        el.innerHTML = `${d.getDate()}<span class="marks">${events.has(k) ? '<i class="dot ev"></i>' : ""}${exercise.has(k) ? '<i class="dot ex"></i>' : ""}</span>`;
        if (fs.length) {
          const met = fs.some(fastMet);
          const hours = Math.max(...fs.map(fastMs)) / HOUR;
          const pct = Math.round(45 + Math.min(1, hours / 24) * 40);
          el.style.background = `color-mix(in srgb, ${met ? "var(--done)" : "var(--accent)"} ${pct}%, var(--bg))`;
          el.title = `${fs.map(fastHours).join(", ")} fasted${met ? " · goal met" : ""}`;
        }
        el.onclick = () => { selected = k; render(); };
        row.append(el);
      }

      // Bands for extended fasts touching this week, packed into lanes.
      const lanes = [];
      for (const sp of spans) {
        const a = Math.max(sp.s, w * 7), b = Math.min(sp.g, w * 7 + 6);
        if (a > b) continue;
        let lane = lanes.findIndex((end) => end < a);
        if (lane < 0) { lane = lanes.length; lanes.push(b); } else lanes[lane] = b;
        addBand(row, sp, w, lane, a, Math.min(sp.e, b), "solid");
        if (sp.g > sp.e) {
          const fa = Math.max(sp.e + 1, w * 7);
          if (fa <= b) addBand(row, sp, w, lane, fa, b, "future");
        }
      }
      cal.append(row);
    }

    renderDay(events, exercise);
    renderUpcoming();
    renderHistory();
  }

  function addBand(row, sp, w, lane, a, b, kind) {
    if (a > b) return;
    const { f } = sp;
    const el = document.createElement("button");
    const active = !f.end_utc;
    const met = fastMet(f);
    el.className = `band ${kind}` + (kind === "solid" ? (met ? " met" : "") : "") +
      (a > sp.s ? " cont-l" : "") + (b < sp.g ? " cont-r" : "");
    el.style.gridColumn = `${a - w * 7 + 1} / ${b - w * 7 + 2}`;
    el.style.gridRow = lane + 2;
    // Labels stay short: a band segment may be only one day wide on a phone.
    el.textContent = kind === "future"
      ? `→ ${+f.goal_hours}h`
      : `${active ? Math.floor(fastMs(f) / HOUR) : Math.round(fastMs(f) / HOUR)}h${!active && met ? " ✓" : ""}`;
    el.title = `${active ? "Fasting" : "Extended fast"}: ${when(fastStart(f))} → ${active ? "now" : when(fastEnd(f))} · ${fastHours(f)} (goal ${+f.goal_hours}h)`;
    el.onclick = () => (active ? (location.hash = "#fast") : Fast.openDialog("edit-done", f));
    row.append(el);
  }

  // ---------------------------------------------------------------- day panel
  function eventRow(ev, { withDay }) {
    return {
      kind: "event",
      title: ev.title,
      sub: (withDay ? eventWhen(ev) : (ev.all_day ? "All day" : timeFmt.format(new Date(ev.start)))) +
        (ev.source === "google" ? " · Google" : ""),
      onClick: ev.source === "local" ? async () => {
        if (!confirm(`Delete event "${ev.title}"?`)) return;
        await api("DELETE", `/api/events/${ev.id}`);
        await reload();
      } : null,
    };
  }

  function fastRow(f) {
    const ext = isExtended(f), active = !f.end_utc;
    const span = ext
      ? `${when(fastStart(f))} → ${active ? "now" : when(fastEnd(f))}`
      : `${when(fastStart(f))} → ${timeFmt.format(fastEnd(f))}`;
    return {
      kind: "fast",
      title: (active ? "Fasting now" : ext ? "Extended fast" : "Fast") + (f.note ? ` · ${f.note}` : ""),
      sub: span,
      value: fastHours(f) + (!active && fastMet(f) ? " ✓" : ""),
      valueSub: `goal ${+f.goal_hours}h`,
      met: !active && fastMet(f),
      onClick: active ? () => (location.hash = "#fast") : () => Fast.openDialog("edit-done", f),
    };
  }

  function renderDay(events, exercise) {
    const d = fromDayKey(selected);
    $("day-title").textContent = dayLabel(d) === dateFmt.format(d) ? dateFmt.format(d) : `${dayLabel(d)} · ${shortDateFmt.format(d)}`;
    const rows = [];
    for (const ev of events.get(selected) || []) rows.push(eventRow(ev, { withDay: false }));
    for (const f of allFasts().filter((f) => fastOnDay(f, selected))) rows.push(fastRow(f));
    for (const w of App.weights.filter((w) => dayKey(new Date(w.ts)) === selected)) {
      rows.push({ kind: "weight", title: "Weigh-in", sub: timeFmt.format(new Date(w.ts)),
        value: `${num(w.weight)} ${App.config.weight_unit}`, onClick: () => Weight.edit(w) });
    }
    for (const x of exercise.get(selected) || []) rows.push(Activity.row(x));
    renderRows($("day-list"), rows, { empty: "Nothing logged on this day." });
  }

  function renderUpcoming() {
    renderRows($("upcoming"), App.upcoming.map((ev) => eventRow(ev, { withDay: true })), {
      limit: 6,
      empty: App.config.calendar_feed ? "No upcoming events." : "No upcoming events. Add one, or connect Google Calendar.",
    });
    $("feed-note").textContent = App.feedError ? "Google feed unavailable" : App.config.calendar_feed ? "Synced with Google" : "";
    $("feed-note").title = App.feedError || "";
  }

  // ------------------------------------------------------------ fast history
  /** Completed fasts with a bar scaled to the longest fast on record. */
  function renderHistory(reset = true) {
    const all = App.fast.history;
    const list = all.filter((f) => histFilter === "all" || (histFilter === "extended") === isExtended(f));
    const max = Math.max(24 * HOUR, ...all.map(fastMs));
    if (reset) histShown = wide() ? 10 : 5;

    const ul = $("fast-list");
    ul.innerHTML = "";
    if (!list.length) {
      ul.innerHTML = `<li class="empty">No ${histFilter === "all" ? "" : histFilter + " "}fasts yet.</li>`;
    }
    for (const f of list.slice(0, histShown)) {
      const ext = isExtended(f), met = fastMet(f);
      const s = fastStart(f), e = fastEnd(f);
      const title = ext && dayKey(s) !== dayKey(e)
        ? `${shortDateFmt.format(s)} – ${shortDateFmt.format(e)}`
        : dateFmt.format(e);
      const li = document.createElement("li");
      li.className = "tap fast-row";
      li.innerHTML = `
        <span class="t">${esc(title)}${f.note ? ` <span class="muted">· ${esc(f.note)}</span>` : ""}</span>
        <span class="v ${met ? "met" : ""}">${esc(fastHours(f))}${met ? " ✓" : ""}</span>
        <span class="s"><span class="tag ${ext ? "ext" : ""}">${ext ? "Extended" : "Daily"}</span> goal ${+f.goal_hours}h</span>
        <span class="bar"><i class="${met ? "met" : ""}" style="width:${(fastMs(f) / max * 100).toFixed(1)}%"></i>
          <b style="left:${(f.goal_hours * HOUR / max * 100).toFixed(1)}%"></b></span>`;
      li.onclick = () => Fast.openDialog("edit-done", f);
      ul.append(li);
    }
    $("fast-more").hidden = list.length <= histShown;

    const ext = all.filter(isExtended);
    $("fast-summary").textContent = all.length
      ? `${all.length - ext.length} daily · ${ext.length} extended · longest ${hm(Math.max(...all.map(fastMs)))}`
      : "";
  }

  // ------------------------------------------------------------------- forms
  function addEvent() {
    const base = fromDayKey(selected) < startOfDay(now()) ? startOfDay(now()) : fromDayKey(selected);
    formDialog({
      title: "Add event",
      okLabel: "Add",
      fields: [
        { name: "title", label: "Title", required: true },
        { name: "date", label: "Date", type: "date", value: dayKey(base), required: true },
        { name: "time", label: "Time", type: "time", hint: "Leave empty for an all-day event." },
      ],
      onSubmit: async (v) => {
        const allDay = !v.time;
        await api("POST", "/api/events", {
          title: v.title,
          all_day: allDay,
          start: allDay ? v.date : new Date(`${v.date}T${v.time}`).toISOString(),
        });
        await reload();
      },
    });
  }

  async function reload() {
    await Promise.all([loadMonth(), loadUpcoming()]);
    render();
  }

  function bind() {
    const go = async (delta) => { month = new Date(month.getFullYear(), month.getMonth() + delta, 1); await loadMonth(); render(); };
    $("cal-prev").onclick = () => go(-1);
    $("cal-next").onclick = () => go(1);
    $("btn-add-event").onclick = addEvent;
    $("fast-filter").onclick = (e) => {
      if (!e.target.dataset.f) return;
      histFilter = e.target.dataset.f;
      for (const b of $("fast-filter").children) b.classList.toggle("on", b === e.target);
      renderHistory();
    };
    $("fast-more").onclick = () => { histShown += wide() ? 10 : 5; renderHistory(false); };
  }

  return { bind, render, reload, loadUpcoming };
})();
