/* HiringSonar home: the working fragments. Everything reads correctly without this file;
   it adds filtering, live ages, the email controls, day tabs, the question pane and entrances. */
(() => {
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  /* ages ("14m") and clock times from the real posted_at */
  const ago = (iso) => {
    const m = Math.max(0, Math.round((Date.now() - new Date(iso)) / 60000));
    return m < 60 ? `${m}m` : m < 1440 ? `${Math.floor(m / 60)}h` : `${Math.floor(m / 1440)}d`;
  };
  const tickAges = () => $$(".mp-age[data-posted], .ru-tag [data-posted]").forEach((el) => {
    if (el.dataset.posted) el.textContent = ago(el.dataset.posted);
  });
  $$("[data-clock][data-posted]").forEach((el) => {
    const d = new Date(el.dataset.posted);
    if (!isNaN(d)) el.textContent = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  });
  tickAges();
  setInterval(tickAges, 60000);

  /* ---------------------------------------------------------------- hero: matches panel */
  const panel = $("[data-matches]");
  if (panel) {
    const rows = $$("[data-row]", panel);
    const detail = $("[data-detail]", panel);
    const empty = $("[data-empty]", panel);
    const filter = $("[data-filter]", panel);
    const count = $("[data-count]", panel);
    const total = count ? count.textContent : "";
    let current = rows[0], touched = false, timer = null;

    const show = (li, fade) => {
      if (!li || !detail) return;
      rows.forEach((r) => r.classList.toggle("on", r === li));
      current = li;
      const fill = () => {
        const d = li.dataset;
        const set = (k, v) => { const el = $(`[data-${k}]`, detail); if (el) el.textContent = v; };
        set("poster", d.poster); set("source", d.source); set("text", d.text); set("title", d.title); set("where", d.where);
        set("age", d.posted ? ago(d.posted) : d.age);
        const av = $("[data-av]", detail); if (av) av.textContent = (d.poster || "H").slice(0, 1);
        const url = $("[data-url]", detail); if (url) url.href = d.url;
      };
      if (fade && !reduce) {
        detail.classList.add("fading");
        setTimeout(() => { fill(); detail.classList.remove("fading"); }, 600);
      } else fill();
    };

    rows.forEach((li) => {
      const btn = $(".mp-row", li);
      btn.addEventListener("click", () => { touched = true; show(li, false); });
      btn.addEventListener("mouseenter", () => { touched = true; show(li, false); });
      btn.addEventListener("focus", () => { touched = true; show(li, false); });
    });

    /* the live thing: filter this week's real roles */
    if (filter) filter.addEventListener("input", () => {
      touched = true;
      const q = filter.value.trim().toLowerCase();
      let shown = 0, matches = 0;
      rows.forEach((li) => {
        const hit = !q || li.dataset.search.includes(q);
        if (hit) matches++;
        const visible = q ? hit && shown < 7 : !li.classList.contains("more");
        li.hidden = !visible;
        li.classList.toggle("show", !!q && visible);
        if (visible) shown++;
      });
      if (count) count.textContent = q ? matches : total;
      if (empty) empty.hidden = shown > 0;
      const first = rows.find((li) => !li.hidden);
      if (first) show(first, false);
    });

    /* signature move: the poster's own words crossfade through the freshest posts */
    const cycle = () => {
      if (touched || document.hidden) return;
      const visible = rows.filter((li) => !li.hidden && !li.classList.contains("more")).slice(0, 4);
      if (visible.length < 2) return;
      const next = visible[(visible.indexOf(current) + 1) % visible.length];
      show(next, true);
    };
    if (!reduce) timer = setInterval(cycle, 6500);
    panel.addEventListener("pointerenter", () => { touched = true; });
  }

  /* ---------------------------------------------------------------- one row, three states */
  const liveRow = $("[data-live-row]");
  if (liveRow) {
    $$("[data-send]", liveRow).forEach((b) => b.addEventListener("click", () => {
      const ui = $(".row-ui", liveRow);
      $("[data-acts]", liveRow).hidden = true;
      $("[data-sent]", liveRow).hidden = false;
      ui.classList.remove("is-hover"); ui.classList.add("is-done");
      $(".state-w", liveRow).textContent = "Sent";
    }));
  }

  /* ---------------------------------------------------------------- the email, written live */
  const mail = $("[data-mail]");
  if (mail) {
    const status = $("[data-status]", mail);
    const radios = (group, onPick) => {
      const btns = $$('[role="radio"]', group);
      const pick = (b) => {
        btns.forEach((x) => { x.setAttribute("aria-checked", String(x === b)); x.tabIndex = x === b ? 0 : -1; });
        onPick(b);
      };
      btns.forEach((b, i) => {
        b.tabIndex = b.getAttribute("aria-checked") === "true" ? 0 : -1;
        b.addEventListener("click", () => pick(b));
        b.addEventListener("keydown", (e) => {
          const step = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
          if (!step) return;
          e.preventDefault();
          const n = btns[(i + step + btns.length) % btns.length]; n.focus(); pick(n);
        });
      });
    };
    const modes = $('.seg[aria-label="How it sends"]');
    if (modes) radios(modes, (b) => {
      const check = b.dataset.mode === "check";
      status.textContent = check ? "Waiting for you: read it, edit it, then send" : "Sending now from your Gmail";
      status.classList.toggle("wait", check);
    });
    const roles = $(".seg-roles");
    if (roles) radios(roles, (b) => {
      mail.classList.add("swap");
      setTimeout(() => {
        const set = (k, v) => { const el = $(`[data-${k}]`, mail); if (el) el.textContent = v; };
        set("role", b.dataset.role); set("co", b.dataset.co); set("to", b.dataset.to);
        set("subject", `${b.dataset.role} at ${b.dataset.co}`); set("hi", `Hi ${b.dataset.hi},`);
        mail.classList.remove("swap");
      }, reduce ? 0 : 180);
    });
    const tog = $("[data-follow-toggle]");
    if (tog) tog.addEventListener("change", () => { $("[data-follow]", mail).hidden = !tog.checked; });
  }

  /* ---------------------------------------------------------------- this week, by day */
  const days = $("[data-days]");
  if (days) {
    const tabs = $$('[role="tab"]', days);
    const panels = $$('[role="tabpanel"]', days);
    const select = (t, focus) => {
      tabs.forEach((x) => { const on = x === t; x.setAttribute("aria-selected", String(on)); x.tabIndex = on ? 0 : -1; });
      panels.forEach((p) => { p.hidden = p.id !== t.getAttribute("aria-controls"); });
      if (focus) t.focus();
    };
    tabs.forEach((t, i) => {
      t.addEventListener("click", () => select(t));
      t.addEventListener("keydown", (e) => {
        const step = ["ArrowDown", "ArrowRight"].includes(e.key) ? 1 : ["ArrowUp", "ArrowLeft"].includes(e.key) ? -1 : 0;
        if (step) { e.preventDefault(); select(tabs[(i + step + tabs.length) % tabs.length], true); }
      });
    });
    if (tabs[0]) select(tabs[0]);
  }

  /* ---------------------------------------------------------------- questions: index and one answer */
  const faq = $("[data-faq]");
  if (faq) {
    faq.classList.add("js");
    const qs = $$(".faq-q", faq);
    const pane = $("[data-pane]", faq);
    const wide = window.matchMedia("(min-width: 901px)");
    const pick = (q, fromHover) => {
      if (fromHover && !wide.matches) return;
      if (!wide.matches && q.getAttribute("aria-expanded") === "true" && !fromHover) { q.setAttribute("aria-expanded", "false"); return; }
      qs.forEach((x) => x.setAttribute("aria-expanded", String(x === q)));
      const a = document.getElementById(q.getAttribute("aria-controls"));
      if (pane && a && pane.textContent !== a.textContent) {
        if (reduce) pane.textContent = a.textContent;
        else { pane.classList.add("swap"); setTimeout(() => { pane.textContent = a.textContent; pane.classList.remove("swap"); }, 150); }
      }
    };
    qs.forEach((q) => {
      q.addEventListener("click", () => pick(q, false));
      q.addEventListener("mouseenter", () => pick(q, true));
      q.addEventListener("focus", () => pick(q, true));
    });
  }

  /* ---------------------------------------------------------------- entrances: heading, then text, then fragment */
  if ("IntersectionObserver" in window) {
    document.documentElement.classList.add("anim");
    const groups = new Map();
    $$(".rv").forEach((el) => {
      const sec = el.closest("section") || document.body;
      const list = groups.get(sec) || []; list.push(el); groups.set(sec, list);
      el.style.setProperty("--rd", `${(list.length - 1) * 80}ms`);
    });
    const io = new IntersectionObserver((entries) => entries.forEach((e) => {
      if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); }
    }), { rootMargin: "0px 0px -8% 0px" });
    $$(".rv").forEach((el) => io.observe(el));
  }
})();
