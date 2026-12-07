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
    const resBox = $("[data-try-res]", tryRoot);
    const jobsList = $("[data-try-jobs]", tryRoot);
    const toEl = $("[data-try-to]", tryRoot);
    const subjEl = $("[data-try-subject]", tryRoot);
    const bodyEl = $("[data-try-body]", tryRoot);
    const sendLink = $("[data-try-send]", tryRoot);
    const copyBtn = $("[data-try-copy]", tryRoot);
    const fileIn = $("[data-try-file]", tryRoot);
    const fileLabel = $("[data-try-file-label]", tryRoot);
    if (fileIn && fileLabel) {
      fileIn.addEventListener("change", () => {
        fileLabel.textContent = fileIn.files && fileIn.files[0] ? fileIn.files[0].name : "Or attach resume PDF (optional)";
      });
    }
    const runTry = async (jobId = "") => {
      err.hidden = true;
      btn.disabled = true;
      const oldLabel = btn.textContent;
      btn.textContent = jobId ? "Rewriting email…" : "Finding matches…";
      try {
        const fd = new FormData(form);
        if (jobId) fd.set("job_id", jobId);
        const r = await fetch("/try", { method: "POST", body: fd });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) {
          err.textContent = data.error || "Something went wrong. Try again in a moment.";
          err.hidden = false;
          return;
        }
        jobsList.textContent = "";
        data.matches.forEach((m) => {
          const li = document.createElement("li");
          const b = document.createElement("button");
          b.type = "button";
          b.className = "try-job" + (m.id === data.email.job_id ? " on" : "");
          const left = document.createElement("div");
          const st = document.createElement("strong"); st.textContent = m.title;
          const sp = document.createElement("span");
          sp.textContent = `${m.company} · ${m.location} · ${m.age}`;
          left.append(st, sp);
          const tag = document.createElement("em");
          tag.textContent = m.has_email ? "Direct email" : m.source;
          b.append(left, tag);
          b.addEventListener("click", () => runTry(m.id));
          li.append(b);
          jobsList.append(li);
        });
        toEl.textContent = data.email.to_masked ? `${data.email.poster} <${data.email.to_masked}>` : data.email.poster;
        subjEl.textContent = data.email.subject;
        bodyEl.textContent = data.email.body;
        sendLink.href = data.email.login_url;
        empty.hidden = true;
        resBox.hidden = false;
      } catch {
        err.textContent = "Could not reach the server. Check your connection and try again.";
        err.hidden = false;
      } finally {
        btn.disabled = false;
        btn.textContent = oldLabel;
      }
    };
    form.addEventListener("submit", (e) => { e.preventDefault(); runTry(); });
    if (copyBtn) {
      copyBtn.addEventListener("click", async () => {
        const full = `Subject: ${subjEl.textContent}\n\n${bodyEl.textContent}`;
        try { await navigator.clipboard.writeText(full); } catch {}
        copyBtn.textContent = "Copied";
        setTimeout(() => { copyBtn.textContent = "Copy email"; }, 1800);
      });
    }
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
