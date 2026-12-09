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
        set("subject", `${b.dataset.role} at ${b.dataset.co}`); set("hi", `Hey ${b.dataset.hi}`);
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

  /* ---------------------------------------------------------------- try without signing up */
  const tryRoot = $("[data-try]");
  if (tryRoot) {
    const form = $("[data-try-form]", tryRoot);
    const btn = $("[data-try-btn]", tryRoot);
    const err = $("[data-try-err]", tryRoot);
    const empty = $("[data-try-empty]", tryRoot);
    const loadBox = $("[data-try-loading]", tryRoot);
    const statusEl = $("[data-try-status]", tryRoot);
    const resBox = $("[data-try-res]", tryRoot);
    const jobsList = $("[data-try-jobs]", tryRoot);
    const toEl = $("[data-try-to]", tryRoot);
    const subjEl = $("[data-try-subject]", tryRoot);
    const bodyEl = $("[data-try-body]", tryRoot);
    const sendLink = $("[data-try-send]", tryRoot);
    const fileIn = $("[data-try-file]", tryRoot);
    const fileLabel = $("[data-try-file-label]", tryRoot);
    const dropZone = $("[data-try-drop]", tryRoot);

    const MAX_PDF_BYTES = 2 * 1024 * 1024;
    const runCache = new Map(); // key -> { matches, email, emails }
    let currentData = null;
    let loadTimers = [];

    const setFileUI = (file) => {
      if (!fileLabel) return;
      if (file) {
        fileLabel.textContent = file.name;
        if (dropZone) dropZone.classList.add("has-file");
      } else {
        fileLabel.textContent = "Upload your resume PDF";
        if (dropZone) dropZone.classList.remove("has-file");
      }
    };

    if (fileIn) {
      fileIn.addEventListener("change", () => {
        err.hidden = true;
        setFileUI(fileIn.files && fileIn.files[0]);
      });
    }
    if (dropZone && fileIn) {
      ["dragenter", "dragover"].forEach((ev) => dropZone.addEventListener(ev, (e) => {
        e.preventDefault();
        dropZone.classList.add("is-drag");
      }));
      ["dragleave", "drop"].forEach((ev) => dropZone.addEventListener(ev, (e) => {
        e.preventDefault();
        dropZone.classList.remove("is-drag");
      }));
      dropZone.addEventListener("drop", (e) => {
        const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
        if (!f) return;
        const dt = new DataTransfer();
        dt.items.add(f);
        fileIn.files = dt.files;
        err.hidden = true;
        setFileUI(f);
      });
    }

    const clearLoadTimers = () => {
      loadTimers.forEach((id) => clearTimeout(id));
      loadTimers = [];
    };

    const setLoading = (on) => {
      clearLoadTimers();
      btn.disabled = on;
      if (on) {
        btn.textContent = "Matching your resume…";
        empty.hidden = true;
        resBox.hidden = true;
        if (loadBox) loadBox.hidden = false;
        if (statusEl) {
          statusEl.textContent = "Reading your resume PDF…";
          loadTimers.push(setTimeout(() => { statusEl.textContent = "Matching against live hiring posts…"; }, 800));
          loadTimers.push(setTimeout(() => { statusEl.textContent = "Drafting your sample email…"; }, 1900));
        }
      } else {
        btn.textContent = "Find matches & preview email";
        if (loadBox) loadBox.hidden = true;
      }
    };

    const renderEmail = (em) => {
      if (!em) return;
      toEl.textContent = em.to_masked ? `${em.poster} <${em.to_masked}>` : em.poster;
      subjEl.textContent = em.subject;
      bodyEl.textContent = em.body;
      sendLink.href = em.login_url;
      $$(".try-job", jobsList).forEach((b) => {
        b.classList.toggle("on", b.dataset.jobId === em.job_id);
        b.setAttribute("aria-pressed", String(b.dataset.jobId === em.job_id));
      });
    };

    const renderResult = (data, selectedId = "") => {
      currentData = data;
      const emails = data.emails || { [data.email.job_id]: data.email };
      const active = emails[selectedId] || data.email;
      jobsList.textContent = "";
      data.matches.forEach((m) => {
        const li = document.createElement("li");
        const b = document.createElement("button");
        b.type = "button";
        b.dataset.jobId = m.id;
        b.className = "try-job" + (m.id === active.job_id ? " on" : "");
        b.setAttribute("aria-pressed", String(m.id === active.job_id));
        const left = document.createElement("div");
        const st = document.createElement("strong"); st.textContent = m.title;
        const sp = document.createElement("span");
        const bits = [m.company, m.location, m.age];
        if (m.badge) bits.push(m.badge);
        sp.textContent = bits.join(" · ");
        left.append(st, sp);
        const tag = document.createElement("em");
        tag.textContent = m.has_email ? "Direct email" : m.source;
        b.append(left, tag);
        // Instant 0ms client-side switch from cached emails — zero extra network or AI calls.
        b.addEventListener("click", () => {
          const cachedEm = emails[m.id];
          if (cachedEm) renderEmail(cachedEm);
        });
        li.append(b);
        jobsList.append(li);
      });
      renderEmail(active);
      empty.hidden = true;
      if (loadBox) loadBox.hidden = true;
      resBox.hidden = false;
    };

    const runTry = async () => {
      err.hidden = true;
      const file = fileIn && fileIn.files && fileIn.files[0];
      if (!file) {
        err.textContent = "Upload your resume PDF first.";
        err.hidden = false;
        return;
      }
      if (!file.name.toLowerCase().endsWith(".pdf") && file.type && file.type !== "application/pdf") {
        err.textContent = "Please choose a PDF file.";
        err.hidden = false;
        return;
      }
      if (file.size > MAX_PDF_BYTES) {
        err.textContent = "Resume PDF must be under 2 MB.";
        err.hidden = false;
        return;
      }

      const nameVal = (form.elements.name ? form.elements.name.value : "").trim().toLowerCase();
      const marketVal = form.elements.market ? form.elements.market.value : "india";
      const cacheKey = `${file.name}|${file.size}|${file.lastModified}|${marketVal}|${nameVal}`;
      if (runCache.has(cacheKey)) {
        renderResult(runCache.get(cacheKey));
        return;
      }

      setLoading(true);
      try {
        const fd = new FormData(form);
        const r = await fetch("/try", { method: "POST", body: fd });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) {
          err.textContent = data.error || "Something went wrong. Try again in a moment.";
          err.hidden = false;
          if (currentData) resBox.hidden = false;
          else empty.hidden = false;
          return;
        }
        runCache.set(cacheKey, data);
        renderResult(data);
      } catch {
        err.textContent = "Could not reach the server. Check your connection and try again.";
        err.hidden = false;
        if (currentData) resBox.hidden = false;
        else empty.hidden = false;
      } finally {
        setLoading(false);
      }
    };
    form.addEventListener("submit", (e) => { e.preventDefault(); runTry(); });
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
