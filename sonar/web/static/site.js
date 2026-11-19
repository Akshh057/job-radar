/* Installable app: register the service worker (pages stay network-first). */
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
}

/* Shared page motion: each page's parts arrive in order (heading, text, then content).
   Content is visible without script; this only adds the entrance. */
(() => {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches || !("IntersectionObserver" in window)) return;
  // Work screens (app, company, interview) stay still; only public pages with a header band get entrances.
  if (!document.querySelector(".ph")) return;
  const seen = new IntersectionObserver((es) => es.forEach((e) => {
    if (e.isIntersecting) { e.target.classList.add("in"); seen.unobserve(e.target); }
  }), { rootMargin: "0px 0px -6% 0px" });
  const head = [...document.querySelectorAll(".ph-body > *, .ph-body .ph-split > *")];
  head.forEach((n, k) => {
    n.classList.add("rise"); n.style.setProperty("--d", `${k * 70}ms`);
    requestAnimationFrame(() => requestAnimationFrame(() => n.classList.add("in")));
  });
  let n = 0, last = null;
  document.querySelectorAll("main h1, main h2, main h3, main .lede, main .card, main .row, main .stat, main details, main .notice, main .table-wrap, main .post-text, main .prose > *, main .tip-list li, main .fc-step, main .fc-uses > div, main .signin-notes > div, main .why .tag, main .tabs, main .pager, main tbody tr, main article, main .bars li, main .links, main .grid-2 > *, main .field, main .stats, main .wrap > p, main .card > p, .f-top, .f-contact, .f-links")
    .forEach((el) => {
      if (el.closest(".rise")) return;
      const parent = el.parentElement;
      n = parent === last ? n + 1 : 0; last = parent;
      el.classList.add("rise"); el.style.setProperty("--d", `${Math.min(n, 8) * 60}ms`);
      seen.observe(el);
    });
})();

/* Copy buttons: <button data-copy="#id"> copies that element's value or text. */
document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-copy]");
  if (!btn) return;
  const src = document.querySelector(btn.dataset.copy);
  if (!src) return;
  const text = "value" in src ? src.value : src.textContent;
  try { await navigator.clipboard.writeText(text.trim()); }
  catch { if ("select" in src) { src.select(); document.execCommand("copy"); } }
  const was = btn.textContent;
  btn.textContent = "Copied";
  setTimeout(() => { btn.textContent = was; }, 1500);
});
