"use strict";
/* Activity view: walks and workouts. */

const Activity = (() => {
  const KINDS = [["walk", "Walk"], ["run", "Run"], ["bike", "Bike"], ["strength", "Strength"], ["other", "Other"]];
  const kindName = (k) => (KINDS.find(([v]) => v === k) || [k, k])[1];
  let shown = 0;

  async function load() {
    App.exercises = await api("GET", "/api/exercises?limit=5000");   // newest first
  }

  const dist = () => App.config.distance_unit;

  /** List row for an activity, shared with the Calendar day panel. */
  function row(x) {
    const bits = [];
    if (x.duration_min) bits.push(`${num(x.duration_min, 0)} min`);
    if (x.distance) bits.push(`${num(x.distance, 2)} ${dist()}`);
    return {
      kind: "exercise",
      title: kindName(x.kind) + (x.note ? ` · ${x.note}` : ""),
      sub: when(new Date(x.ts)) + (x.source && x.source !== "manual" ? ` · ${x.source}` : ""),
      value: bits[0] || "",
      valueSub: bits[1] || "",
      onClick: () => edit(x),
    };
  }

  function render(resetList = true) {
    // Last 7 days, rolling.
    const since = now().getTime() - 7 * DAY;
    const week = App.exercises.filter((x) => new Date(x.ts).getTime() >= since);
    const mins = week.reduce((a, x) => a + (x.duration_min || 0), 0);
    const miles = week.reduce((a, x) => a + (x.distance || 0), 0);
    $("a-stats").innerHTML = `
      <div><b>${week.length}</b><span>Sessions · 7d</span></div>
      <div><b>${mins >= 60 ? `${Math.floor(mins / 60)}h ${pad(Math.round(mins % 60))}m` : `${Math.round(mins)}m`}</b><span>Time · 7d</span></div>
      <div><b>${num(miles, 1)}</b><span>${esc(dist())} · 7d</span></div>`;

    if (resetList) shown = wide() ? 10 : 5;
    $("a-more").hidden = !renderRows($("a-list"), App.exercises.map(row), { limit: shown, empty: "No activity logged yet." });
  }

  function edit(x = null) {
    const last = App.exercises[0];
    formDialog({
      title: x ? "Edit activity" : "Log activity",
      okLabel: x ? "Save" : "Log",
      fields: [
        { name: "kind", label: "Type", type: "select", options: KINDS, value: x?.kind ?? last?.kind ?? "walk", required: true },
        { name: "ts", label: "Started", type: "datetime-local", required: true, value: toLocalInput(x ? new Date(x.ts) : now()) },
        { name: "duration_min", label: "Duration (minutes)", type: "number", step: "1", value: x?.duration_min ?? "" },
        { name: "distance", label: `Distance (${dist()})`, type: "number", step: "0.01", value: x?.distance ?? "" },
        { name: "note", label: "Note", value: x?.note || "" },
      ],
      onSubmit: async (v) => {
        const body = { kind: v.kind, ts: fromLocalInput(v.ts), duration_min: v.duration_min, distance: v.distance, note: v.note };
        if (x) await api("PATCH", `/api/exercises/${x.id}`, body);
        else await api("POST", "/api/exercises", { ...body, source: "manual" });
        await load(); render(); Cal.render();
      },
      onDelete: x ? async () => { await api("DELETE", `/api/exercises/${x.id}`); await load(); render(); Cal.render(); } : null,
    });
  }

  function bind() {
    $("btn-add-activity").onclick = () => edit();
    $("a-more").onclick = () => { shown += wide() ? 10 : 5; render(false); };
  }

  return { load, render, bind, edit, row };
})();
