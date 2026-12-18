/* HiringSonar home: live ages and the role filter. The page reads correctly without this file. */
(() => {
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  /* "14m ago" from the real posted_at, kept fresh while the page is open */
  const ago = (iso) => {
    const m = Math.max(1, Math.round((Date.now() - new Date(iso)) / 60000));
    return m < 60 ? `${m}m` : m < 1440 ? `${Math.floor(m / 60)}h` : `${Math.floor(m / 1440)}d`;
  };
  const tick = () => $$("[data-posted]").forEach((el) => {
    if (el.dataset.posted && !isNaN(new Date(el.dataset.posted))) el.textContent = ago(el.dataset.posted);
  });
  tick();
  setInterval(tick, 60000);

  /* All roles / Tech / Sales, ops and finance: show the 10 newest in the group */
  const feed = document.querySelector("[data-feed]");
  if (!feed) return;
  const tabs = $$(".seg button", feed);
  const cards = $$(".card", feed);
  tabs.forEach((b) => b.addEventListener("click", () => {
    const g = b.dataset.g;
    tabs.forEach((t) => { const on = t === b; t.classList.toggle("on", on); t.setAttribute("aria-pressed", on ? "true" : "false"); });
    let n = 0;
    cards.forEach((c) => { const show = (!g || c.dataset.g === g) && n < 10; if (show) n += 1; c.hidden = !show; });
  }));
})();
