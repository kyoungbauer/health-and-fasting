"use strict";
/* The Why: personal statements, photos and goals. */

const Why = (() => {
  let items = [];
  let viewing = null;

  async function load() {
    items = await api("GET", "/api/why");
  }

  const reload = async () => { await load(); render(); };

  /** Downscale in the browser: keeps uploads small and turns iPhone HEIC into JPEG. */
  async function downscale(file, max = 1600) {
    const url = URL.createObjectURL(file);
    try {
      const img = await new Promise((resolve, reject) => {
        const i = new Image();
        i.onload = () => resolve(i);
        i.onerror = () => reject(new Error("That image couldn't be read. Try a JPEG or PNG."));
        i.src = url;
      });
      const scale = Math.min(1, max / Math.max(img.naturalWidth, img.naturalHeight));
      const c = document.createElement("canvas");
      c.width = Math.round(img.naturalWidth * scale);
      c.height = Math.round(img.naturalHeight * scale);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      return await new Promise((resolve) => c.toBlob(resolve, "image/jpeg", 0.85));
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  function goalWhen(g) {
    if (g.done) return "Achieved";
    if (!g.target_date) return "";
    const d = fromDayKey(g.target_date);
    const left = Math.round((d - startOfDay(now())) / DAY);
    const date = d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
    if (left > 0) return `by ${date} · ${left} day${left === 1 ? "" : "s"} left`;
    if (left === 0) return `by ${date} · today`;
    return `by ${date} · ${-left} day${left === -1 ? "" : "s"} past`;
  }

  function render() {
    const statements = items.filter((i) => i.kind === "statement");
    const photos = items.filter((i) => i.kind === "photo");
    const goals = items.filter((i) => i.kind === "goal").sort((a, b) =>
      a.done - b.done || (a.target_date || "9999").localeCompare(b.target_date || "9999"));

    $("why-empty").hidden = items.length > 0;

    const st = $("why-statements");
    st.innerHTML = "";
    for (const s of statements) {
      const el = document.createElement("blockquote");
      el.className = "statement";
      el.innerHTML = `<p>${esc(s.title)}</p>${s.body ? `<footer>${esc(s.body)}</footer>` : ""}`;
      el.onclick = () => editStatement(s);
      st.append(el);
    }

    const ph = $("why-photos");
    ph.innerHTML = "";
    for (const p of photos) {
      const el = document.createElement("button");
      el.className = "photo";
      el.innerHTML = `<img src="/uploads/${encodeURIComponent(p.image)}" alt="${esc(p.title || "")}" loading="lazy">` +
        (p.title ? `<span>${esc(p.title)}</span>` : "");
      el.onclick = () => openPhoto(p);
      ph.append(el);
    }

    $("why-goals-card").hidden = !goals.length;
    const ul = $("why-goals");
    ul.innerHTML = "";
    for (const g of goals) {
      const li = document.createElement("li");
      li.className = "goal" + (g.done ? " done" : "");
      li.innerHTML = `
        <button class="check" aria-label="${g.done ? "Mark not done" : "Mark achieved"}" aria-pressed="${!!g.done}">${g.done ? "✓" : ""}</button>
        <span class="t">${esc(g.title)}</span>
        <span class="s">${esc([g.body, goalWhen(g)].filter(Boolean).join(" · "))}</span>`;
      li.querySelector(".check").onclick = async (e) => {
        e.stopPropagation();
        await api("PATCH", `/api/why/${g.id}`, { done: !g.done });
        await reload();
      };
      li.onclick = () => editGoal(g);
      ul.append(li);
    }
  }

  // ------------------------------------------------------------------ forms
  const del = (item) => async () => { await api("DELETE", `/api/why/${item.id}`); await reload(); };

  function editStatement(s = null) {
    formDialog({
      title: s ? "Edit statement" : "Add a statement",
      okLabel: s ? "Save" : "Add",
      fields: [
        { name: "title", label: "Why I'm doing this", type: "textarea", rows: 4, required: true, value: s?.title ?? "" },
        { name: "body", label: "Attribution or detail", value: s?.body ?? "", hint: "e.g. \"For the kids\" or a date." },
      ],
      onSubmit: async (v) => {
        if (s) await api("PATCH", `/api/why/${s.id}`, v);
        else await api("POST", "/api/why", { kind: "statement", ...v });
        await reload();
      },
      onDelete: s ? del(s) : null,
    });
  }

  function editGoal(g = null) {
    formDialog({
      title: g ? "Edit goal" : "Add a goal",
      okLabel: g ? "Save" : "Add",
      fields: [
        { name: "title", label: "Goal", required: true, value: g?.title ?? "", hint: "e.g. \"Reach 175 lb\" or \"Hike Pikes Peak with my son\"" },
        { name: "body", label: "Detail", value: g?.body ?? "" },
        { name: "target_date", label: "Target date", type: "date", value: g?.target_date ?? "" },
        { name: "done", label: "Achieved", type: "checkbox", value: !!g?.done },
      ],
      onSubmit: async (v) => {
        if (g) await api("PATCH", `/api/why/${g.id}`, v);
        else await api("POST", "/api/why", { kind: "goal", ...v });
        await reload();
      },
      onDelete: g ? del(g) : null,
    });
  }

  function addPhoto() {
    formDialog({
      title: "Add a photo",
      okLabel: "Upload",
      fields: [
        { name: "image", label: "Photo", type: "file", accept: "image/*", required: true },
        { name: "title", label: "Caption", value: "" },
      ],
      onSubmit: async (v) => {
        if (!v.image) throw new Error("Choose a photo.");
        const fd = new FormData();
        fd.append("image", await downscale(v.image), "photo.jpg");
        if (v.title) fd.append("title", v.title);
        await upload("/api/why", fd);
        await reload();
      },
    });
  }

  function openPhoto(p) {
    viewing = p;
    $("photo-img").src = `/uploads/${encodeURIComponent(p.image)}`;
    $("photo-img").alt = p.title || "";
    $("photo-cap").textContent = p.title || "";
    $("photo-cap").hidden = !p.title;
    $("photo-dlg").showModal();
  }

  function bind() {
    $("btn-why-statement").onclick = () => editStatement();
    $("btn-why-photo").onclick = addPhoto;
    $("btn-why-goal").onclick = () => editGoal();
    $("photo-close").onclick = () => $("photo-dlg").close();
    $("photo-dlg").onclick = (e) => { if (e.target === $("photo-dlg")) $("photo-dlg").close(); };
    $("photo-delete").onclick = async () => {
      if (!confirm("Delete this photo permanently?")) return;
      await del(viewing)();
      $("photo-dlg").close();
    };
    $("photo-edit").onclick = () => {
      const p = viewing;
      $("photo-dlg").close();
      formDialog({
        title: "Edit caption",
        fields: [{ name: "title", label: "Caption", value: p.title ?? "" }],
        onSubmit: async (v) => { await api("PATCH", `/api/why/${p.id}`, v); await reload(); },
      });
    };
  }

  return { load, render, bind };
})();
