/* Profile form: Indian digit grouping for money boxes, and a searchable skill picker.
   Without script the form still works: plain number and comma-separated skills. */
(() => {
  const indian = (digits) => {
    if (!digits) return "";
    const d = String(Number(digits));
    if (d.length <= 3) return d;
    return d.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ",") + "," + d.slice(-3);
  };
  document.querySelectorAll("input[data-indian]").forEach((box) => {
    box.addEventListener("input", () => {
      // Keep the caret after the same number of digits while commas move around it.
      const before = box.value.slice(0, box.selectionStart).replace(/\D/g, "").length;
      const digits = box.value.replace(/\D/g, "").slice(0, 8);
      box.value = indian(digits);
      let pos = 0, seen = 0;
      while (pos < box.value.length && seen < before) { if (/\d/.test(box.value[pos])) seen++; pos++; }
      box.setSelectionRange(pos, pos);
    });
  });

  // Resume: show the chosen file's name.
  document.querySelectorAll(".file-pick").forEach((pick) => {
    const input = pick.querySelector("input[type=file]"), name = pick.querySelector(".file-name");
    input.addEventListener("change", () => {
      const f = input.files && input.files[0];
      name.textContent = f ? f.name : name.dataset.empty;
      pick.classList.toggle("has-file", !!f);
    });
  });

  // Markets: show city groups for checked markets (or all if none checked), and show ₹ stipend only when India is picked.
  const marketInputs = [...document.querySelectorAll('input[name="markets"]')];
  if (marketInputs.length) {
    const syncMarkets = () => {
      const picked = new Set(marketInputs.filter((i) => i.checked).map((i) => i.value));
      document.querySelectorAll("[data-market-group]").forEach((grp) => {
        grp.hidden = picked.size > 0 && !picked.has(grp.dataset.marketGroup);
      });
      document.querySelectorAll("[data-india-only]").forEach((el) => {
        el.hidden = picked.size > 0 && !picked.has("india");
      });
    };
    marketInputs.forEach((i) => i.addEventListener("change", syncMarkets));
    syncMarkets();
  }

  // "Kind of tech work" only matters when tech jobs are in the mix.
  const fieldInputs = [...document.querySelectorAll('input[name="job_field"]')];
  if (fieldInputs.length) {
    const syncField = () => {
      const picked = (fieldInputs.find((i) => i.checked) || {}).value || "";
      document.querySelectorAll("[data-tech-only]").forEach((el) => { el.hidden = picked === "other"; });
    };
    fieldInputs.forEach((i) => i.addEventListener("change", syncField));
    syncField();
  }

  const field = document.querySelector(".skill-field");
  if (!field) return;
  const MAX = 25, SHOWN = 24;
  const box = field.querySelector("#skills");
  const all = JSON.parse(field.dataset.skills || "[]");
  let picked = box.value.split(",").map((s) => s.trim().toLowerCase()).filter(Boolean);
  picked = [...new Set(picked)].slice(0, MAX);

  box.type = "hidden";
  const label = field.querySelector("label");
  label.setAttribute("for", "skill-search");
  const tags = document.createElement("div");
  tags.className = "sk-picked"; tags.setAttribute("aria-live", "polite");
  const search = document.createElement("input");
  Object.assign(search, { id: "skill-search", type: "search", className: "sk-search", autocomplete: "off",
    placeholder: "Search skills, e.g. excel" });
  search.setAttribute("enterkeyhint", "done");
  const opts = document.createElement("div");
  opts.className = "sk-options"; opts.setAttribute("aria-label", "Skill suggestions");
  label.after(tags, search, opts);

  const x = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>';
  const sync = () => { box.value = picked.join(", "); };
  const add = (s) => {
    s = s.trim().toLowerCase().slice(0, 30);
    if (!s || picked.includes(s) || picked.length >= MAX) return;
    picked.push(s); sync(); search.value = ""; draw(); search.focus();
  };
  const remove = (s) => { picked = picked.filter((p) => p !== s); sync(); draw(); };

  function draw() {
    tags.innerHTML = "";
    picked.forEach((s) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = "sk-tag"; b.setAttribute("aria-label", `Remove ${s}`);
      b.innerHTML = `<span></span>${x}`; b.firstChild.textContent = s;
      b.addEventListener("click", () => remove(s));
      tags.append(b);
    });
    const q = search.value.trim().toLowerCase();
    const free = all.filter((s) => !picked.includes(s));
    let list = q ? free.filter((s) => s.includes(q)).sort((a, b) => (b.startsWith(q) - a.startsWith(q))) : free.slice(0, SHOWN);
    opts.innerHTML = "";
    if (picked.length >= MAX) {
      opts.innerHTML = `<p class="sk-empty">That's ${MAX}, the most we use. Remove one to add another.</p>`;
      return;
    }
    if (q && !all.includes(q) && !picked.includes(q)) {
      const b = document.createElement("button");
      b.type = "button"; b.className = "sk-opt sk-add"; b.textContent = `+ Add "${q}"`;
      b.addEventListener("click", () => add(q));
      opts.append(b);
    }
    list.slice(0, 40).forEach((s) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = "sk-opt"; b.textContent = s;
      b.addEventListener("click", () => add(s));
      opts.append(b);
    });
    if (!opts.children.length) opts.innerHTML = '<p class="sk-empty">No match.</p>';
  }

  search.addEventListener("input", draw);
  search.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== ",") return;
    e.preventDefault(); // Enter here adds a skill, it doesn't submit the form
    const q = search.value.trim().toLowerCase();
    const first = all.find((s) => !picked.includes(s) && s.startsWith(q));
    add(q && (all.includes(q) ? q : first || q));
  });
  sync(); draw();
})();
