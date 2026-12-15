"use strict";
/* Weight view: latest weigh-in, change over time, trend chart, history. */

const Weight = (() => {
  let rangeDays = 90;
  let shown = 0;

  async function load() {
    App.weights = await api("GET", "/api/weights?limit=5000");   // newest first
  }

  const unit = () => App.config.weight_unit;
  const signed = (d) => `${d > 0 ? "+" : d < 0 ? "−" : "±"}${num(Math.abs(d))}`;

  /** The newest weigh-in at least `n` days older than `ref`. */
  function before(ref, n) {
    const cutoff = new Date(ref.ts).getTime() - n * DAY;
    return App.weights.find((w) => new Date(w.ts).getTime() <= cutoff);
  }

  function render(resetList = true) {
    const w = App.weights;
    const latest = w[0];
    $("w-latest").innerHTML = latest ? `${num(latest.weight)}<small>${esc(unit())}</small>` : "—";
    if (latest) {
      const parts = [];
      for (const n of [7, 30]) {
        const prev = before(latest, n);
        if (prev) parts.push(`${signed(latest.weight - prev.weight)} ${unit()} in ${n} days`);
      }
      $("w-change").textContent = parts.join(" · ") || `Logged ${whenInline(new Date(latest.ts))}`;
    } else {
      $("w-change").textContent = "No weigh-ins yet";
    }
    renderChart();

    if (resetList) shown = wide() ? 10 : 5;
    const rows = w.map((x, i) => {
      const prev = w[i + 1];
      return {
        kind: "weight",
        title: dateFmt.format(new Date(x.ts)) + (x.note ? ` · ${x.note}` : ""),
        sub: timeFmt.format(new Date(x.ts)),
        value: `${num(x.weight)} ${unit()}`,
        valueSub: prev ? signed(x.weight - prev.weight) : "",
        onClick: () => edit(x),
      };
    });
    $("w-more").hidden = !renderRows($("w-list"), rows, { limit: shown, empty: "No weigh-ins yet." });
  }

  // ------------------------------------------------------------------ chart
  function niceTicks(min, max, count = 4) {
    const span = max - min || 1;
    const step0 = span / count;
    const mag = 10 ** Math.floor(Math.log10(step0));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= step0);
    const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step;
    const ticks = [];
    for (let v = lo; v <= hi + step / 2; v += step) ticks.push(+v.toFixed(6));
    return ticks;
  }

  /** Least-squares line through the points: value = a + b * t. Returns null with < 3 points. */
  function linearFit(pts) {
    if (pts.length < 3) return null;
    const n = pts.length;
    const mt = pts.reduce((s, p) => s + p.t, 0) / n;
    const mv = pts.reduce((s, p) => s + p.v, 0) / n;
    let sxy = 0, sxx = 0;
    for (const p of pts) { sxy += (p.t - mt) * (p.v - mv); sxx += (p.t - mt) ** 2; }
    if (!sxx) return null;
    const b = sxy / sxx;
    return { at: (t) => mv + b * (t - mt), perWeek: b * 7 * DAY };
  }

  function renderChart() {
    const box = $("w-chart");
    const cutoff = now().getTime() - rangeDays * DAY;
    const pts = App.weights
      .filter((w) => new Date(w.ts).getTime() >= cutoff)
      .map((w) => ({ t: new Date(w.ts).getTime(), v: w.weight }))
      .reverse();
    const fit = linearFit(pts);
    $("w-key").innerHTML = fit
      ? `<span><i class="key-line"></i>Weigh-ins</span><span><i class="key-trend"></i>Trend ${signed(fit.perWeek)} ${esc(unit())}/wk</span>`
      : "";
    if (pts.length < 2) {
      box.innerHTML = `<div class="empty">${pts.length ? "Log another weigh-in to see a trend." : "No weigh-ins in this range."}</div>`;
      return;
    }

    const W = box.clientWidth || 600, H = 200;
    const m = { l: 40, r: 12, t: 14, b: 22 };
    const t0 = pts[0].t, t1 = pts[pts.length - 1].t;
    const vals = pts.map((p) => p.v).concat(fit ? [fit.at(t0), fit.at(t1)] : []);
    const ticks = niceTicks(Math.min(...vals), Math.max(...vals));
    const y0 = ticks[0], y1 = ticks[ticks.length - 1];
    const x = (t) => m.l + ((t - t0) / (t1 - t0 || 1)) * (W - m.l - m.r);
    const y = (v) => m.t + (1 - (v - y0) / (y1 - y0 || 1)) * (H - m.t - m.b);

    const grid = ticks.map((v) =>
      `<line x1="${m.l}" x2="${W - m.r}" y1="${y(v)}" y2="${y(v)}"/>`).join("");
    const yLabels = ticks.map((v) =>
      `<text x="${m.l - 8}" y="${y(v) + 4}" text-anchor="end">${num(v)}</text>`).join("");
    const xLabels =
      `<text x="${m.l}" y="${H - 4}">${shortDateFmt.format(t0)}</text>` +
      `<text x="${W - m.r}" y="${H - 4}" text-anchor="end">${shortDateFmt.format(t1)}</text>`;
    const path = pts.map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join("");
    const markers = pts.length <= 40
      ? pts.map((p) => `<circle class="pt" r="4" cx="${x(p.t)}" cy="${y(p.v)}"/>`).join("") : "";

    box.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Weight over the last ${rangeDays} days">
        <g class="grid">${grid}</g>
        <g class="axis">${yLabels}${xLabels}</g>
        ${fit ? `<line class="trend" x1="${x(t0)}" y1="${y(fit.at(t0))}" x2="${x(t1)}" y2="${y(fit.at(t1))}"/>` : ""}
        <path class="line" d="${path}"/>
        ${markers}
        <line class="xhair" y1="${m.t}" y2="${H - m.b}" visibility="hidden"/>
        <circle class="pt hover" r="5" visibility="hidden"/>
        <rect x="${m.l}" y="0" width="${W - m.l - m.r}" height="${H}" fill="transparent"/>
      </svg>
      <div class="tip" hidden></div>`;

    // Hover / touch: crosshair + tooltip on the nearest weigh-in.
    const svg = box.querySelector("svg");
    const xh = svg.querySelector(".xhair"), dot = svg.querySelector(".hover"), tip = box.querySelector(".tip");
    const show = (ev) => {
      const rect = svg.getBoundingClientRect();
      const px = ((ev.clientX - rect.left) / rect.width) * W;
      let best = pts[0];
      for (const p of pts) if (Math.abs(x(p.t) - px) < Math.abs(x(best.t) - px)) best = p;
      const cx = x(best.t), cy = y(best.v);
      xh.setAttribute("x1", cx); xh.setAttribute("x2", cx); xh.setAttribute("visibility", "visible");
      dot.setAttribute("cx", cx); dot.setAttribute("cy", cy); dot.setAttribute("visibility", "visible");
      tip.hidden = false;
      tip.textContent = `${num(best.v)} ${unit()} · ${shortDateFmt.format(best.t)}` +
        (fit ? ` · trend ${num(fit.at(best.t))}` : "");
      const left = (cx / W) * rect.width;
      tip.style.left = `${Math.min(Math.max(left, 60), rect.width - 60)}px`;
      tip.style.top = `${Math.max(0, (cy / H) * rect.height - 36)}px`;
    };
    const hide = () => { xh.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); tip.hidden = true; };
    svg.addEventListener("pointermove", show);
    svg.addEventListener("pointerdown", show);
    svg.addEventListener("pointerleave", hide);
  }

  // ------------------------------------------------------------------ forms
  function edit(w = null) {
    formDialog({
      title: w ? "Edit weigh-in" : "Log weigh-in",
      okLabel: w ? "Save" : "Log",
      fields: [
        { name: "weight", label: `Weight (${unit()})`, type: "number", step: "0.1", required: true,
          value: w ? w.weight : App.weights[0]?.weight ?? "" },
        { name: "ts", label: "When", type: "datetime-local", required: true, value: toLocalInput(w ? new Date(w.ts) : now()) },
        { name: "note", label: "Note", value: w?.note || "" },
      ],
      onSubmit: async (v) => {
        const body = { weight: parseFloat(v.weight), ts: fromLocalInput(v.ts), note: v.note };
        if (w) await api("PATCH", `/api/weights/${w.id}`, body);
        else await api("POST", "/api/weights", body);
        await load(); render(); Cal.render();
      },
      onDelete: w ? async () => { await api("DELETE", `/api/weights/${w.id}`); await load(); render(); Cal.render(); } : null,
    });
  }

  function bind() {
    $("btn-add-weight").onclick = () => edit();
    $("w-more").onclick = () => { shown += wide() ? 10 : 5; render(false); };
    $("w-range").onclick = (e) => {
      if (!e.target.dataset.days) return;
      rangeDays = +e.target.dataset.days;
      for (const b of $("w-range").children) b.classList.toggle("on", b === e.target);
      renderChart();
    };
    let t;
    addEventListener("resize", () => { clearTimeout(t); t = setTimeout(renderChart, 150); });
  }

  return { load, render, bind, edit };
})();
