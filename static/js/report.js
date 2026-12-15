"use strict";
/* Report dialog: pick a period, then download or email the PDF. */

const Report = (() => {
  let preset = "30";
  const tz = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

  /** Inclusive local date range for the selected preset. */
  function range() {
    const today = startOfDay(now());
    const back = (n) => new Date(today.getFullYear(), today.getMonth(), today.getDate() - n);
    switch (preset) {
      case "7": return [back(6), today];
      case "30": return [back(29), today];
      case "90": return [back(89), today];
      case "month": return [new Date(today.getFullYear(), today.getMonth(), 1), today];
      case "lastmonth": return [new Date(today.getFullYear(), today.getMonth() - 1, 1),
                                new Date(today.getFullYear(), today.getMonth(), 0)];
      default: return [fromDayKey($("rp-start").value || dayKey(back(29))), fromDayKey($("rp-end").value || dayKey(today))];
    }
  }

  function params() {
    const [s, e] = range();
    return { start: dayKey(s), end: dayKey(e), tz: tz() };
  }

  function refresh() {
    for (const b of $("rp-presets").children) b.classList.toggle("on", b.dataset.p === preset);
    $("rp-custom").hidden = preset !== "custom";
    const [s, e] = range();
    $("rp-range").textContent = `${dateFmt.format(s)} – ${dateFmt.format(e)}`;
    $("rp-err").textContent = "";
    $("rp-ok").textContent = "";
  }

  function open() {
    const cfg = App.config;
    const sel = $("rp-to");
    sel.innerHTML = "";
    for (const addr of cfg.report_recipients || []) {
      const o = document.createElement("option");
      o.value = o.textContent = addr;
      sel.append(o);
    }
    $("rp-to-label").hidden = !cfg.email_enabled;
    $("rp-email").hidden = !cfg.email_enabled;
    $("rp-noemail").hidden = !!cfg.email_enabled;
    const today = startOfDay(now());
    $("rp-end").value ||= dayKey(today);
    $("rp-start").value ||= dayKey(new Date(today.getTime() - 29 * DAY));
    refresh();
    $("report-dlg").showModal();
  }

  function bind() {
    $("btn-report").onclick = open;
    $("rp-close").onclick = () => $("report-dlg").close();
    $("rp-presets").onclick = (e) => { if (e.target.dataset.p) { preset = e.target.dataset.p; refresh(); } };
    $("rp-start").oninput = $("rp-end").oninput = refresh;
    $("rp-download").onclick = () => {
      window.open(`/api/report.pdf?${new URLSearchParams(params())}`, "_blank");
    };
    $("report-form").onsubmit = async (e) => {
      e.preventDefault();
      const btn = $("rp-email");
      btn.disabled = true;
      btn.textContent = "Sending…";
      $("rp-err").textContent = "";
      $("rp-ok").textContent = "";
      try {
        const r = await api("POST", "/api/report/email", { ...params(), to: $("rp-to").value });
        $("rp-ok").textContent = `Sent to ${r.sent_to}.`;
      } catch (err) {
        $("rp-err").textContent = err.message;
      } finally {
        btn.disabled = false;
        btn.textContent = "Email PDF";
      }
    };
  }

  return { bind };
})();
