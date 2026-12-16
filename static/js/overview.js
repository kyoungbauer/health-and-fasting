"use strict";
/* Overview: points and key numbers for this week / month / year, each compared
   with the same point in the previous period. The server does the counting. */

const Overview = (() => {
  let period = localStorage.getItem("ovPeriod") || "week";
  let data = null;

  const tz = () => Intl.DateTimeFormat().resolvedOptions().timeZone;
  const since = () => `this point last ${period}`;
  const fmtInt = (n) => Math.round(n).toLocaleString();
  const fmtMin = (m) => (m < 60 ? `${Math.round(m)}m` : `${Math.floor(m / 60)}h ${pad(Math.round(m % 60))}m`);
  const signed = (v, f) => (v > 0 ? "+" : v < 0 ? "−" : "") + f(Math.abs(v));

  async function load() {
    data = await api("GET", `/api/overview?period=${period}&tz=${encodeURIComponent(tz())}`);
  }

  const reload = async () => { await load(); render(); };

  /** "▲ 12h vs 30h at this point last week". `better` is +1 when up is good, −1 when down is good. */
  function delta(cur, prev, fmt, better = 1, prevFmt = fmt) {
    if (cur == null || prev == null) return { text: prev == null ? `Nothing to compare at ${since()}` : " ", cls: "" };
    const d = cur - prev;
    if (Math.abs(d) < 1e-9) return { text: `Same as ${since()}`, cls: "" };
    const good = Math.sign(d) === better;
    return {
      text: `${d > 0 ? "▲" : "▼"} ${fmt(Math.abs(d))} vs ${prevFmt(prev)} at ${since()}`,
      cls: good ? "good" : "",
    };
  }

  function tile(label, value, sub, dl) {
    return `<div class="tile">
      <div class="ov-label">${esc(label)}</div>
      <div class="tile-v">${value}</div>
      <div class="muted small-text">${esc(sub)}</div>
      <div class="ov-delta ${dl.cls}">${esc(dl.text)}</div>
    </div>`;
  }

  function render() {
    if (!data) return;
    const c = data.current, p = data.prior, wu = data.weight_unit, du = data.distance_unit;
    for (const b of $("ov-period").children) b.classList.toggle("on", b.dataset.p === period);

    // Points
    $("ov-points-label").textContent = `Points this ${period}`;
    $("ov-points").textContent = fmtInt(c.points);
    const pd = delta(c.points, p.points, fmtInt);
    $("ov-points-delta").textContent = pd.text;
    $("ov-points-delta").className = "ov-delta " + pd.cls;
    $("ov-split").innerHTML = [
      ["fast", "Fasting", c.points_by.fasting],
      ["weight", "Weigh-ins", c.points_by.weight],
      ["exercise", "Activity", c.points_by.activity],
    ].map(([k, label, v]) => `<span><i class="kind ${k}"></i>${label} <b>${fmtInt(v)}</b></span>`).join("");

    const L = data.lifetime;
    $("ov-level").textContent = `Level ${L.level}`;
    $("ov-level-next").textContent = `${fmtInt(L.level_size - L.level_points)} to Level ${L.level + 1}`;
    $("ov-level-bar").style.width = `${(100 * L.level_points) / L.level_size}%`;
    $("ov-lifetime").textContent = `${fmtInt(L.points)} points all time`;
    $("ov-streak").textContent = data.streak
      ? `${data.streak}-day fasting streak`
      : "No fasting streak yet";

    // Key numbers
    const hrs = (h) => `${num(h)}h`;
    const lbs = (v) => `${num(v)} ${wu}`;
    const weightValue = c.weight_change == null ? "—" : `${signed(c.weight_change, (v) => num(v))} <small>${wu}</small>`;
    const weightSub = c.weight_latest == null
      ? `No weigh-ins this ${period}`
      : `Latest ${num(c.weight_latest)} ${wu} · ${c.weigh_ins} weigh-in${c.weigh_ins === 1 ? "" : "s"}`;
    $("ov-tiles").innerHTML = [
      tile("Fasted", `${num(c.fasted_hours)}<small>h</small>`,
        `${c.fasts} fast${c.fasts === 1 ? "" : "s"} completed · ${c.goals_met} goal${c.goals_met === 1 ? "" : "s"} met`,
        delta(c.fasted_hours, p.fasted_hours, hrs)),
      tile("Weight change", weightValue, weightSub,
        c.weight_change == null ? { text: " ", cls: "" }
          : delta(c.weight_change, p.weight_change, lbs, -1, (v) => `${signed(v, num)} ${wu}`)),
      tile("Activity", c.activity_minutes ? fmtMin(c.activity_minutes) : "0m",
        `${c.activities} activit${c.activities === 1 ? "y" : "ies"}` + (c.distance ? ` · ${num(c.distance)} ${du}` : ""),
        delta(c.activity_minutes, p.activity_minutes, fmtMin)),
    ].join("");

    $("ov-rules").innerHTML = data.rules.map((r) => `<li>${esc(r)}</li>`).join("") +
      `<li>Every ${fmtInt(L.level_size)} points is a new level.</li>`;
  }

  function bind() {
    $("ov-period").onclick = async (e) => {
      const p = e.target.dataset.p;
      if (!p || p === period) return;
      period = p;
      localStorage.setItem("ovPeriod", p);
      await reload();
    };
    $("ov-rules-toggle").onclick = () => {
      const open = $("ov-rules").hidden;
      $("ov-rules").hidden = !open;
      $("ov-rules-toggle").setAttribute("aria-expanded", String(open));
    };
  }

  return { load, render, reload, bind };
})();
