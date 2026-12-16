"use strict";
/* Boot, tab routing, ticking, and re-sync. Loaded last. */

const VIEWS = ["fast", "overview", "calendar", "weight", "activity", "why"];

function route() {
  const view = VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "fast";
  for (const v of VIEWS) $(`view-${v}`).hidden = v !== view;
  for (const a of $("tabs").children) a.classList.toggle("on", a.dataset.view === view);
  if (view === "weight") Weight.render();   // chart needs a visible container to measure
  if (view === "overview") Overview.reload().catch(() => {});   // fresh numbers each visit
}

async function loadAll() {
  await Promise.all([Fast.load(), Weight.load(), Activity.load(), Why.load(), Overview.load()]);
  await Cal.reload();          // renders calendar; needs fasts/weights/exercises
  Fast.render();
  Weight.render();
  Activity.render();
  Why.render();
  Overview.render();
}

async function onFastChange() {
  await Fast.load();
  Fast.render();
  Cal.render();
}

// Tick exactly on each second boundary so the seconds don't drift or stutter.
function tick() {
  if (App.fast.active && !$("view-fast").hidden) Fast.render();
  setTimeout(tick, 1000 - (now().getTime() % 1000) + 5);
}

(async function boot() {
  App.config = await api("GET", "/api/config");
  Fast.bind(onFastChange);
  Cal.bind();
  Weight.bind();
  Activity.bind();
  Why.bind();
  Report.bind();
  Overview.bind();
  addEventListener("hashchange", route);
  route();

  await loadAll();
  route();
  Fast.enableRingAnimation();
  tick();

  // Re-sync when returning to the app (e.g. you ended the fast on another device).
  document.addEventListener("visibilitychange", () => { if (!document.hidden) loadAll(); });
  setInterval(() => Fast.load().then(Fast.render), 60e3);
})();
