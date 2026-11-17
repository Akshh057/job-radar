/* Homepage behaviour. Everything here enhances server-rendered HTML; with no script the
   page shows the freshest post, the first stage, the first question, all fully readable. */
(() => {
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];

  /* ------------------------------------------------ the counter: live freshness sticker */
  const counter = $(".counter");
  if (counter) {
    let posts = [];
    try { posts = JSON.parse(counter.dataset.hero || "[]"); } catch (e) { posts = []; }
    const el = {
      post: $("[data-post]", counter), poster: $("[data-poster]", counter), meta: $("[data-meta]", counter),
      text: $("[data-text]", counter), title: $("[data-title]", counter), company: $("[data-company]", counter),
      initial: $("[data-initial]", counter), sticker: $("[data-sticker]", counter), age: $("[data-age]", counter),
    };
    const SRC = { linkedin: "LinkedIn", x: "X", hn: "Hacker News" };
    let i = 0, timer = null, current = posts[0];

    const minutes = (iso) => Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 60000));
    const label = (m) => (m < 60 ? `${m}m` : m < 1440 ? `${Math.floor(m / 60)}h` : `${Math.floor(m / 1440)}d`);
    const band = (m) => (m < 60 ? "fresh" : m < 180 ? "early" : m < 1440 ? "today" : "old");

    function tick() {
      if (!current) return;
      const m = minutes(current.posted_at);
      el.age.textContent = label(m);
      el.sticker.className = `tag-sticker ${band(m)}`;
    }

    function show(p) {
      current = p;
      const fill = () => {
        el.post.href = p.url;
        el.poster.textContent = p.poster || p.company || "A hiring manager";
        el.initial.textContent = (p.poster || p.company || "H").slice(0, 1);
        el.meta.textContent = `${SRC[p.source] || "Careers page"} · ${p.location || "India"}`;
        el.text.textContent = p.text || "";
        el.title.textContent = p.title;
        el.company.textContent = p.company ? ` at ${p.company}` : "";
        tick();
      };
      if (reduce) { fill(); return; }
      el.post.classList.add("swap");
      setTimeout(() => { fill(); el.post.classList.remove("swap"); }, 420);
    }

    function cycle() {
      clearInterval(timer);
      if (reduce || posts.length < 2) return;
      timer = setInterval(() => {
        if (document.hidden) return;
        i = (i + 1) % posts.length;
        show(posts[i]);
      }, 5600);
    }

    async function pick(city) {
      $$(".city", counter).forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.city === city)));
      if (!city) { posts = JSON.parse(counter.dataset.hero || "[]"); i = 0; if (posts[0]) show(posts[0]); cycle(); return; }
      try {
        const q = city === "Remote" ? "remote=1" : `city=${encodeURIComponent(city)}`;
        const r = await fetch(`/api/jobs?${q}&market=india&limit=4`);
        const data = await r.json();
        posts = (data.jobs || []).map((j) => ({
          title: j.title, company: j.company, location: j.location, posted_at: j.posted_at, poster: j.poster_name,
          text: j.summary, source: j.source === "hacker_news" ? "hn" : j.source, url: `/jobs/${j.id}`,
        }));
      } catch (e) { posts = []; }
      i = 0;
      if (posts.length) show(posts[0]);
      else show({ title: `No new posts in ${city} this week yet`, company: "", location: city, poster: "HiringSonar",
                  text: "We check every five minutes. Sign up and we'll message you the moment one appears.",
                  posted_at: new Date().toISOString(), source: "", url: "/login?ref=home-empty-city" });
      cycle();
    }

    $$(".city", counter).forEach((b) => b.addEventListener("click", () => pick(b.dataset.city)));
    tick();
    setInterval(tick, 30000);
    cycle();
  }

  /* ------------------------------------------------ showcase: the lit panel */
  const row = $("[data-show-row]");
  if (row) {
    const panels = $$(".panel", row);
    const name = $("[data-show-name]"), text = $("[data-show-text]");
    const light = (p) => {
      panels.forEach((x) => x.classList.toggle("lit", x === p));
      name.textContent = p.dataset.name;
      text.textContent = p.dataset.text;
    };
    light(panels[0]);
    const io = new IntersectionObserver((es) => {
      const best = es.filter((e) => e.isIntersecting).sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];
      if (best && best.intersectionRatio > 0.6) light(best.target);
    }, { root: row, threshold: [0.6, 0.9] });
    panels.forEach((p) => io.observe(p));
    panels.forEach((p) => p.addEventListener("click", () => p.scrollIntoView({ behavior: reduce ? "auto" : "smooth", inline: "center", block: "nearest" })));
    row.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      const at = panels.findIndex((p) => p.classList.contains("lit"));
      const next = panels[Math.min(panels.length - 1, Math.max(0, at + (e.key === "ArrowRight" ? 1 : -1)))];
      next.scrollIntoView({ behavior: reduce ? "auto" : "smooth", inline: "center", block: "nearest" });
      e.preventDefault();
    });
    // drag to scroll with a mouse
    let down = false, sx = 0, sl = 0;
    row.addEventListener("pointerdown", (e) => { if (e.pointerType !== "mouse") return; down = true; sx = e.clientX; sl = row.scrollLeft; row.style.scrollSnapType = "none"; });
    addEventListener("pointerup", () => { if (!down) return; down = false; row.style.scrollSnapType = ""; });
    row.addEventListener("pointermove", (e) => { if (down) row.scrollLeft = sl - (e.clientX - sx); });
  }

  /* ------------------------------------------------ accordion + index cards: one open at a time */
  function single(container, itemSel, btnSel) {
    if (!container) return;
    const items = $$(itemSel, container);
    items.forEach((it) => $(btnSel, it).addEventListener("click", () => {
      items.forEach((x) => {
        const on = x === it;
        x.classList.toggle("open", on);
        $(btnSel, x).setAttribute("aria-expanded", String(on));
      });
    }));
  }
  single($("[data-acc]"), ".stage", ".stage-btn");
  single($("[data-cards]"), ".card-i", ".card-q");

  /* ------------------------------------------------ entrances: heading, then text, then picture */
  const groups = [
    [".show-head h2", ".show-caption", ".show-row"],
    [".how-intro h2", ".how-intro p", ".acc"],
    [".fig-text h2", ".fig-num", ".fig-cap", ".fig-pic"],
    [".sheet h2", ".sheet-note", ".sheet-group", ".sheet-foot"],
    [".plan-trial h3", ".plan-free h3", ".plan-for", ".plan-inc", ".plan-foot"],
    [".faq h2", ".card-i"],
    [".go-note", ".go-word"],
    [".f-top", ".f-contact", ".f-links"],
  ];
  if (!reduce && "IntersectionObserver" in window) {
    const seen = new IntersectionObserver((es) => es.forEach((e) => {
      if (e.isIntersecting) { e.target.classList.add("in"); seen.unobserve(e.target); }
    }), { rootMargin: "0px 0px -8% 0px" });
    groups.forEach((sels) => {
      let n = 0;
      sels.forEach((s) => $$(s).forEach((node) => {
        node.classList.add("rise");
        node.style.setProperty("--d", `${(n++ % 6) * 80}ms`);
        seen.observe(node);
      }));
    });
    // hero arrives on load
    [".counter", ".wordmark", ".hero h1", ".hero-lede", ".hero-row"].forEach((s, k) => {
      const node = $(s); if (!node) return;
      node.classList.add("rise"); node.style.setProperty("--d", `${k * 60}ms`);
      requestAnimationFrame(() => requestAnimationFrame(() => node.classList.add("in")));
    });
  }

  /* ------------------------------------------------ one moving picture: the market drifts with the scroll */
  const drifters = $$(".market-bg, .fig-pic img, .stage-img");
  if (!reduce && drifters.length) {
    drifters.forEach((d) => d.classList.add("drift"));
    let raf = 0;
    const move = () => {
      raf = 0;
      const vh = innerHeight;
      drifters.forEach((d) => {
        const r = d.parentElement.getBoundingClientRect(); // the frame clips the drift
        if (r.bottom < 0 || r.top > vh) return;
        const p = (r.top + r.height / 2 - vh / 2) / vh; // -1 .. 1 across the screen
        d.style.transform = `scale(1.08) translateY(${(p * -24).toFixed(1)}px)`;
      });
    };
    addEventListener("scroll", () => { if (!raf) raf = requestAnimationFrame(move); }, { passive: true });
    move();
  }
})();
