/* Homepage: live "posted Xm ago" labels, and the city filter on the fresh-jobs list. */
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
}

(() => {
  const label = (iso) => {
    const m = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 60000));
    return m < 60 ? `${m}m` : m < 1440 ? `${Math.floor(m / 60)}h` : `${Math.floor(m / 1440)}d`;
  };
  const tick = () => document.querySelectorAll("[data-posted]").forEach((el) => {
    if (el.dataset.posted) el.textContent = `${label(el.dataset.posted)} ago`;
  });
  tick();
  setInterval(tick, 30000);

  const list = document.querySelector("[data-jobs]");
  const empty = document.querySelector("[data-empty]");
  const chips = [...document.querySelectorAll(".chip")];
  if (!list) return;
  chips.forEach((chip) => chip.addEventListener("click", () => {
    const city = chip.dataset.city.toLowerCase();
    chips.forEach((c) => c.setAttribute("aria-pressed", String(c === chip)));
    let shown = 0;
    list.querySelectorAll("li").forEach((li) => {
      const hit = !city || li.dataset.loc.toLowerCase().includes(city);
      li.hidden = !hit;
      if (hit) shown += 1;
    });
    if (empty) {
      empty.hidden = shown > 0;
      empty.querySelector("[data-empty-city]").textContent = chip.textContent;
    }
  }));
})();
