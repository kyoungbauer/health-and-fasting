"use strict";
/* Fast view: the big counter, with details tucked behind a toggle. */

const Fast = (() => {
  const RING_C = 2 * Math.PI * 54;
  let dlgMode = null, dlgFast = null;

  async function load() {
    const t0 = Date.now();
    const data = await api("GET", "/api/state");
    const skew = new Date(data.server_now) - (t0 + Date.now()) / 2;
    App.skew = Math.abs(skew) < 2000 ? 0 : skew;   // ignore network jitter
    App.fast = data;
  }

  function render() {
    const f = App.fast.active;
    $("btn-start").hidden = !!f;
    $("btn-end").hidden = !f;
    $("details-toggle").hidden = !f;
    $("details").hidden = !f || localStorage.getItem("detailsOpen") !== "1";
    $("details-toggle").setAttribute("aria-expanded", String(!$("details").hidden));
    const ring = $("ring");

    if (!f) {
      const last = App.fast.history[0];
      $("status").className = "status";
      $("status").textContent = "Not fasting";
      $("clock").textContent = "0:00:00";
      $("days").textContent = last
        ? `Last: ${hm(new Date(last.end_utc) - new Date(last.start_utc))}, ended ${whenInline(new Date(last.end_utc))}`
        : " ";
      ring.style.strokeDashoffset = RING_C;
      ring.classList.remove("met");
      renderMilestones(null);
      return;
    }

    const start = new Date(f.start_utc);
    const goalMs = f.goal_hours * HOUR;
    const goalAt = new Date(start.getTime() + goalMs);
    const elapsed = now() - start;
    const met = elapsed >= goalMs;

    const ext = isExtended(f);
    $("clock").textContent = hms(elapsed);
    $("days").textContent = `${days(elapsed)} days`;
    // Extended fasts count days from the start time (not midnight): "Day 2 of 3" from 24h to 48h.
    const dayN = Math.floor(elapsed / DAY) + 1;
    const goalDays = Math.ceil(f.goal_hours / 24);
    $("status").textContent = ext
      ? (met ? `Day ${dayN} · Goal reached` : `Day ${dayN} of ${goalDays} · Extended fast`)
      : (met ? "Goal reached" : "Fasting");
    $("status").title = ext ? "Days count in 24-hour blocks from when this fast started." : "";
    $("status").className = "status " + (met ? "met" : "on");
    renderMilestones(ext ? f.goal_hours : null, elapsed);
    ring.style.strokeDashoffset = RING_C * (1 - Math.min(1, elapsed / goalMs));
    ring.classList.toggle("met", met);

    if ($("details").hidden) return;   // skip the rest while collapsed

    $("f-start").textContent = when(start);
    $("f-goal").textContent = `${+f.goal_hours}h`;
    $("f-togo").textContent = met ? `Done (+${hm(elapsed - goalMs)})` : hm(goalMs - elapsed, true);
    $("f-goal-at").textContent = when(goalAt);

    const fit = $("fit");
    if (f.planned_meal) {
      const meal = new Date(f.planned_meal);
      const untilMeal = meal - now();
      const atMeal = meal - start;
      $("f-meal").textContent = untilMeal > 0
        ? `${when(meal)} · in ${hm(untilMeal, true)}`
        : `${when(meal)} · ${hm(-untilMeal)} ago`;
      fit.hidden = false;
      if (atMeal >= goalMs) {
        fit.className = "fit ok";
        fit.textContent = `At that meal you'll be at ${hm(atMeal)}, ${hm(atMeal - goalMs)} past your ${+f.goal_hours}h goal.`;
      } else {
        fit.className = "fit short";
        fit.textContent = `At that meal you'll be at ${hm(atMeal)}, ${hm(goalMs - atMeal)} short of your goal. ` +
          `The goal lands ${whenInline(goalAt)}.`;
      }
    } else {
      $("f-meal").textContent = "Not set";
      fit.hidden = true;
    }
  }

  /** Milestone hours for an extended fast: 12h steps up to 72h, then 24h steps; at most 6 dots. */
  function milestoneHours(goal) {
    let step = goal <= 72 ? 12 : 24;
    while (Math.ceil(goal / step) > 6) step += 24;
    const out = [];
    for (let h = 24; h < goal; h += step) out.push(h);
    out.push(+goal);
    return out;
  }

  function renderMilestones(goal, elapsed = 0) {
    const box = $("milestones");
    box.hidden = !goal;
    if (!goal) return;
    const hrs = elapsed / HOUR;
    box.innerHTML = milestoneHours(goal).map((h, i, all) =>
      `<div class="ms ${hrs >= h ? "done" : ""} ${i === all.length - 1 ? "goal" : ""}"><i></i>${h}h</div>`).join("");
  }

  // ---------------------------------------------------------------- dialog
  function setGoal(h) {
    $("in-goal").value = h;
    for (const b of $("goal-chips").children) b.classList.toggle("on", +b.dataset.h === +h);
  }

  /** Quick-pick chips for the planned meal: the next few timed events. */
  function renderMealChips() {
    const box = $("meal-chips");
    box.innerHTML = "";
    const horizon = now().getTime() + 2 * DAY;
    const picks = App.upcoming
      .filter((e) => !e.all_day && new Date(e.start) > now() && new Date(e.start) < horizon)
      .slice(0, 4);
    for (const ev of picks) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = `${ev.title} · ${when(new Date(ev.start))}`;
      b.onclick = () => {
        $("in-meal").value = toLocalInput(new Date(ev.start));
        for (const c of box.children) c.classList.toggle("on", c === b);
      };
      box.append(b);
    }
  }

  function openDialog(mode, f = null) {
    dlgMode = mode; dlgFast = f;
    const done = mode === "edit-done";
    $("dlg-title").textContent = mode === "start" ? "Start fast" : done ? "Edit fast" : "Edit current fast";
    $("dlg-ok").textContent = mode === "start" ? "Start" : "Save";
    $("dlg-delete").hidden = mode === "start";
    $("lbl-end").hidden = !done;
    $("in-end").required = done;
    $("dlg-err").textContent = "";

    const h = App.fast;
    const lastGoal = h.active?.goal_hours ?? h.history[0]?.goal_hours ?? App.config.default_goal_hours;
    $("in-start").value = toLocalInput(f ? new Date(f.start_utc) : now());
    $("in-start").max = toLocalInput(now());
    $("in-end").value = toLocalInput(f?.end_utc ? new Date(f.end_utc) : null);
    $("in-meal").value = toLocalInput(f?.planned_meal ? new Date(f.planned_meal) : null);
    $("in-note").value = f?.note || "";
    setGoal(f ? f.goal_hours : lastGoal);
    renderMealChips();
    $("dlg").showModal();
  }

  function bind(onChange) {
    $("goal-chips").onclick = (e) => { if (e.target.dataset.h) setGoal(e.target.dataset.h); };
    $("in-goal").oninput = (e) => setGoal(e.target.value);
    $("in-meal").oninput = () => { for (const c of $("meal-chips").children) c.classList.remove("on"); };
    $("dlg-cancel").onclick = () => $("dlg").close();

    $("dlg-form").onsubmit = async (e) => {
      e.preventDefault();
      const body = {
        start: fromLocalInput($("in-start").value),
        goal_hours: parseFloat($("in-goal").value),
        planned_meal: fromLocalInput($("in-meal").value),
        note: $("in-note").value.trim() || null,
      };
      if (dlgMode === "edit-done") body.end = fromLocalInput($("in-end").value);
      try {
        if (dlgMode === "start") await api("POST", "/api/fasts", body);
        else await api("PATCH", `/api/fasts/${dlgFast.id}`, body);
        $("dlg").close();
        await onChange();
      } catch (err) {
        $("dlg-err").textContent = err.message;
      }
    };
    $("dlg-delete").onclick = async () => {
      if (!confirm("Delete this fast permanently?")) return;
      await api("DELETE", `/api/fasts/${dlgFast.id}`);
      $("dlg").close();
      await onChange();
    };

    $("btn-start").onclick = () => openDialog("start");
    $("btn-edit").onclick = () => openDialog("edit", App.fast.active);
    $("btn-end").onclick = async () => {
      if (!confirm(`End fast at ${hms(now() - new Date(App.fast.active.start_utc))}?`)) return;
      await api("PATCH", `/api/fasts/${App.fast.active.id}`, { end: "now" });
      await onChange();
    };
    $("details-toggle").onclick = () => {
      localStorage.setItem("detailsOpen", $("details").hidden ? "1" : "0");
      render();
    };
  }

  /** Paint the ring at its real position, then enable the per-second animation. */
  function enableRingAnimation() {
    const ring = $("ring");
    getComputedStyle(ring).strokeDashoffset;
    ring.classList.add("anim");
  }

  return { load, render, bind, openDialog, enableRingAnimation };
})();
