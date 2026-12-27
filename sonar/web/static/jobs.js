/* Job lists: filters apply as soon as they change, and on a wide screen a job opens beside the
   list instead of on its own page. Without this file every link and the Search button still work. */
(() => {
  const form = document.querySelector("[data-find]");
  if (form) {
    // Leave empty choices out of the address, so it stays short and the stored page is used.
    const tidy = () => form.querySelectorAll("select, input[type=search]").forEach((el) => { if (!el.value) el.disabled = true; });
    form.addEventListener("submit", tidy);
    addEventListener("pageshow", () => form.querySelectorAll(":disabled").forEach((el) => { el.disabled = false; }));
    form.querySelectorAll("[data-auto]").forEach((el) => el.addEventListener("change", () => {
      if (el.hasAttribute("data-market")) { // a city belongs to one market
        const city = form.querySelector("select[name=city]");
        if (city) city.value = "";
      }
      form.classList.add("is-busy");
      form.requestSubmit();
    }));
  }

  // Remote jobs: "I live in" opens that country's list, and a visitor on another list is offered their own.
  const where = document.querySelector("[data-where]");
  if (where) {
    where.addEventListener("change", () => { location.href = where.value; });
    const hint = document.querySelector("[data-where-hint]");
    fetch("/cdn-cgi/trace").then((r) => (r.ok ? r.text() : "")).then((t) => {
      const cc = (t.match(/^loc=([A-Z]{2})$/m) || [])[1];
      const mine = cc && [...where.options].find((o) => o.dataset.cc === cc);
      if (!mine || mine.selected || !+mine.dataset.n) return;
      const a = document.createElement("a");
      a.href = mine.value;
      a.textContent = `See ${(+mine.dataset.n).toLocaleString("en-US")} jobs you can apply to`;
      hint.append(`In ${mine.dataset.name}? `, a);
      hint.hidden = false;
    }).catch(() => {});
  }

  const split = document.querySelector("[data-split]");
  const pane = document.querySelector("[data-pane]");
  const wide = matchMedia("(min-width: 1080px)");
  if (!split || !pane) return;
  const seen = new Map();
  let now = 0;

  const show = async (row, chosen) => {
    const link = row.querySelector(".row-title");
    const turn = ++now;
    split.querySelectorAll(".row.is-open").forEach((r) => { r.classList.remove("is-open"); r.querySelector(".row-title").removeAttribute("aria-current"); });
    row.classList.add("is-open");
    link.setAttribute("aria-current", "true");
    pane.hidden = false;
    pane.classList.add("is-loading-job");
    try {
      let doc = seen.get(link.href);
      if (!doc || (chosen && !doc.chosen)) { // a job someone picks is a visit; the one opened for them isn't
        const r = await fetch(link.href + (chosen ? "" : "?peek=1"), { headers: { Accept: "text/html" } });
        if (!r.ok) throw new Error(r.status);
        const page = new DOMParser().parseFromString(await r.text(), "text/html");
        doc = { chosen, parts: [".jd-hero", ".jd-apply", ".jd-body"].map((s) => page.querySelector(s)).filter(Boolean) };
        if (!doc.parts.length) throw new Error("empty");
        seen.set(link.href, doc);
      }
      if (turn !== now) return; // another job was picked while this one loaded
      const box = document.createElement("div");
      box.className = "pane-in";
      doc.parts.forEach((p) => box.append(document.importNode(p, true)));
      const title = box.querySelector(".jd-title");
      if (title) { const a = document.createElement("a"); a.href = link.href; a.append(...title.childNodes); title.append(a); }
      pane.replaceChildren(box);
      pane.scrollTop = 0;
      if (chosen && window.posthog && posthog.capture) box.querySelectorAll("[data-ph-view]").forEach((el) =>
        posthog.capture(el.dataset.phView, { surface: "job_list_pane", plan: el.dataset.phPlan || "" }));
    } catch {
      if (turn === now && chosen) location.href = link.href;
      else if (turn === now) { pane.hidden = true; split.classList.remove("has-pane"); }
    } finally {
      if (turn === now) pane.classList.remove("is-loading-job");
    }
  };

  const rows = [...split.querySelectorAll('.row[id^="job-"]')];
  split.addEventListener("click", (e) => {
    if (!wide.matches || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const row = e.target.closest('.row[id^="job-"]');
    if (!row || e.target.closest("form, button, a:not(.row-title)")) return;
    e.preventDefault();
    show(row, true);
  });
  const start = () => {
    split.classList.toggle("has-pane", wide.matches);
    if (wide.matches && rows[0] && !split.querySelector(".is-open")) show(rows[0], false);
  };
  start();
  wide.addEventListener("change", start);
})();
