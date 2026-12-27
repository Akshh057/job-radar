/* Installable app: register the service worker (pages stay network-first). */
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
}

/* Shared page motion: only the header band (heading, text, filters) arrives in order.
   Everything below shows at once: lists and job pages are read, not watched, and fading
   each row in on scroll made long lists look empty for a moment. */
(() => {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  // Work screens (app, company, interview) stay still; only public pages with a header band get entrances.
  if (!document.querySelector(".ph")) return;
  const head = [...document.querySelectorAll(".ph-body > *, .ph-body .ph-split > *")];
  head.forEach((n, k) => {
    n.classList.add("rise"); n.style.setProperty("--d", `${Math.min(k, 4) * 50}ms`);
    requestAnimationFrame(() => requestAnimationFrame(() => n.classList.add("in")));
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

/* Loading state for every action that waits on the server.
   - Form submits: the button that sent it shows a spinner, and the form can't be sent twice.
     The button isn't `disabled` (that would drop its name/value, e.g. action=send), just marked busy.
   - Slow links: Google sign-in, Connect Gmail, Tailor my resume, or any link with data-loading.
   A page restored with Back, or a submit that never navigates (a download), resets itself. */
(() => {
  const busy = (el) => {
    if (!el) return;
    el.classList.add("is-loading");
    el.setAttribute("aria-busy", "true");
  };
  const reset = () => {
    document.querySelectorAll(".is-loading").forEach((el) => { el.classList.remove("is-loading"); el.removeAttribute("aria-busy"); });
    document.querySelectorAll("form[data-sending]").forEach((f) => delete f.dataset.sending);
  };

  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (e.defaultPrevented || form.hasAttribute("data-no-loading")) return;
    if (form.dataset.sending) { e.preventDefault(); return; } // second click while the first is on its way
    form.dataset.sending = "1";
    busy(e.submitter || form.querySelector("button:not([type=button]), input[type=submit]"));
    setTimeout(reset, 20000);
  });

  const SLOW = 'a[href^="/auth/google"], a[href^="/auth/gmail"], a[href$="/tailor"], a[href="/app/resume"], a[data-loading]';
  document.addEventListener("click", (e) => {
    const a = e.target.closest(SLOW);
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || a.target === "_blank") return;
    if (a.classList.contains("is-loading")) { e.preventDefault(); return; }
    busy(a);
    setTimeout(reset, 20000);
  });

  window.addEventListener("pageshow", (e) => { if (e.persisted) reset(); });
})();

/* Forms with data-confirm="question" ask first. Runs before the loading state above. */
document.addEventListener("submit", (e) => {
  const q = e.target.dataset.confirm;
  if (q && !window.confirm(q)) { e.preventDefault(); e.stopImmediatePropagation(); }
}, true);

/* "Apply & track" for external-link roles: open the application page in a new tab as the tracker saves it. */
document.addEventListener("submit", (e) => {
  const url = e.target.dataset && e.target.dataset.openApply;
  if (!url || e.defaultPrevented || !/^https?:\/\//i.test(url)) return;
  window.open(url, "_blank", "noopener,noreferrer");
});

/* Save / Skip / Undo on a long list: come back to the same place instead of the top. */
(() => {
  const KEY = "hs-keep-scroll";
  document.addEventListener("submit", (e) => {
    if (e.defaultPrevented || !e.target.closest("[data-keep-scroll]")) return;
    try { sessionStorage.setItem(KEY, JSON.stringify({ path: location.pathname, y: window.scrollY })); } catch {}
  });
  try {
    const k = JSON.parse(sessionStorage.getItem(KEY) || "null");
    sessionStorage.removeItem(KEY);
    if (k && k.path === location.pathname) {
      if ("scrollRestoration" in history) history.scrollRestoration = "manual";
      // The message would sit at the top, out of sight: show it at the bottom of the screen instead.
      const f = document.querySelector(".flash");
      if (f) {
        const box = f.parentElement;
        f.classList.add("flash-toast");
        document.body.appendChild(f);
        if (box && !box.children.length) box.remove();
        setTimeout(() => f.classList.add("flash-out"), 5000);
      }
      window.scrollTo(0, k.y);
    }
  } catch {}
})();

/* Referrals page: animate sonar steps + elapsed clock, and poll every 3 s until any search finishes (stop after 3 min). */
(() => {
  const cards = [...document.querySelectorAll("[data-ref-poll]")];
  if (!cards.length) return;
  const initialSearching = cards.length;
  const showRefresh = () => document.querySelectorAll("[data-sonar-refresh]").forEach((el) => { el.hidden = false; });
  cards.forEach((card) => {
    const timerEl = card.querySelector("[data-sonar-timer]");
    const steps = [...card.querySelectorAll("[data-sonar-steps] li")];
    const parsed = card.dataset.started ? Date.parse(card.dataset.started) : NaN;
    const t0 = !Number.isNaN(parsed) && parsed <= Date.now() ? parsed : Date.now();
    const render = () => {
      const secs = Math.max(0, Math.floor((Date.now() - t0) / 1000));
      if (timerEl) timerEl.textContent = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
      if (steps.length) {
        const active = secs < 5 ? 0 : secs < 13 ? 1 : 2;
        steps.forEach((li, i) => {
          li.classList.toggle("is-done", i < active);
          li.classList.toggle("is-active", i === active);
        });
      }
      if (secs >= 35) showRefresh();
    };
    render();
    setInterval(render, 1000);
  });
  let tries = 0;
  const tick = async () => {
    if (++tries > 60) { showRefresh(); return; }
    try {
      const r = await fetch("/app/referrals/searching", { headers: { Accept: "application/json" } });
      if (r.redirected) { location.reload(); return; }
      if (r.ok) {
        const { searching } = await r.json();
        if (searching < initialSearching || searching === 0) { location.reload(); return; }
      }
    } catch {}
    setTimeout(tick, 3000);
  };
  setTimeout(tick, 3000);
})();

/* Application detail page: while queued/sending, poll every 3 s and reload once it settles (stop after 2 min). */
(() => {
  const el = document.querySelector("[data-app-poll]");
  if (!el) return;
  const url = el.getAttribute("data-app-poll");
  let tries = 0;
  const tick = async () => {
    if (++tries > 40) return;
    try {
      const r = await fetch(url, { headers: { Accept: "application/json" } });
      if (r.ok) {
        const st = (await r.json()).status;
        if (st && st !== "queued" && st !== "sending") { location.reload(); return; }
      }
    } catch {}
    setTimeout(tick, 3000);
  };
  setTimeout(tick, 3000);
})();

/* Phone app menu scrolls sideways: show the current page's tab, and drop the edge fade at the end. */
(() => {
  const nav = document.querySelector(".h-nav.is-app");
  if (!nav) return;
  const cur = nav.querySelector('[aria-current="page"]');
  if (cur && nav.scrollWidth > nav.clientWidth) nav.scrollLeft = Math.max(0, cur.offsetLeft - nav.clientWidth / 3);
  const edge = () => nav.classList.toggle("at-end", nav.scrollLeft + nav.clientWidth >= nav.scrollWidth - 4);
  edge();
  nav.addEventListener("scroll", edge, { passive: true });
})();

/* Forms with one choice (application status, pause alerts) save as soon as it changes. */
document.documentElement.classList.add("js");
document.addEventListener("change", (e) => {
  const form = e.target.closest("form[data-autosubmit]");
  if (form) form.requestSubmit();
});

/* <input data-filter="#rows"> hides the table rows whose first cell doesn't contain what is typed. */
document.querySelectorAll("[data-filter]").forEach((box) => {
  const rows = [...document.querySelectorAll(`${box.dataset.filter} > tr`)].map((tr) => [tr, tr.cells[0].textContent.toLowerCase()]);
  const none = document.querySelector("[data-filter-empty]");
  const run = () => {
    const q = box.value.trim().toLowerCase();
    let n = 0;
    rows.forEach(([tr, name]) => { tr.hidden = !name.includes(q); if (!tr.hidden) n += 1; });
    if (none) none.hidden = n > 0;
  };
  box.addEventListener("input", run);
  if (box.value) run();
});

/* Job page on a phone: once the apply box has scrolled away, a bar at the bottom keeps it one tap off. */
(() => {
  const bar = document.querySelector("[data-apply-bar]");
  const box = document.getElementById("apply");
  if (!bar || !box || !("IntersectionObserver" in window)) return;
  const main = box.querySelector("a.btn-apply-hero[target=_blank]"); // a plain link out: the bar can do the same
  const link = bar.querySelector("a");
  if (main) { link.href = main.href; link.target = "_blank"; link.rel = main.rel; link.innerHTML = main.innerHTML; }
  new IntersectionObserver(([e]) => { bar.hidden = e.isIntersecting || e.boundingClientRect.top > 0; }).observe(box);
})();
