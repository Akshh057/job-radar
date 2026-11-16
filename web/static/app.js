// HiringSonar web client: a feed of hiring posts grouped by how fresh they are.

const store = {
  read(key, fallback) {
    try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch (e) { return fallback; }
  },
  write(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) {}
  }
};

const state = {
  jobs: [],
  query: "",
  activeMarket: "india", // 'india' | 'global' | 'all' | 'saved' | 'applied'
  activeCity: "",
  activeTag: "",
  remoteOnly: false,
  activePitchJob: null,
  activePitchTone: "portfolio",
  soundEnabled: store.read("hiringsonar_sound", true),
  savedJobIds: new Set(store.read("hiringsonar_saved_ids", [])),
  appliedJobIds: new Set(store.read("hiringsonar_applied_ids", [])),
  openId: null, // the one expanded post
  lastViewKey: null,
  newIds: new Set()
};

const $ = (id) => document.getElementById(id);

const jobsContainer = $("jobs-container");
const jobsCount = $("jobs-count-badge");
const emptyState = $("empty-state");
const emptyTitle = $("empty-title");
const emptyText = $("empty-text");
const errorState = $("error-state");
const searchInput = $("search-input");
const remoteCheckbox = $("remote-only-checkbox");
const streamHeading = $("stream-heading");
const marketTabs = document.querySelectorAll("#market-tabs .tab");
const cityRow = $("city-chips-container");
const cityChips = cityRow.querySelectorAll(".chip");
const tagChips = document.querySelectorAll("#tag-pills .chip");
const toast = $("toast");

const dmModal = $("dm-modal");
const dmPitchText = $("dm-pitch-text");
const dmEmailBtn = $("dm-email-recruiter-btn");
const dmOpenBtn = $("dm-open-linkedin-btn");
const pitchTabs = document.querySelectorAll(".pitch-tab");
const alertModal = $("alert-modal");
const alertForm = $("alert-subscription-form");
const featuredModal = $("featured-modal");
const featuredForm = $("featured-job-form");

const REFRESH_MS = 2 * 60 * 1000;

// ---------- Helpers ----------

function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value).replace(/[&<>'"]/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" }[c]
  ));
}

function icon(name) {
  return `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}

function minutesOld(job) {
  const posted = new Date(job.posted_at || job.created_at);
  if (isNaN(posted)) return Infinity;
  return Math.max(0, Math.floor((Date.now() - posted) / 60000));
}

// The age sticker: a short age ("38m", "2h", "6d") and a band that sets its colour.
function ageLabel(mins) {
  if (!isFinite(mins)) return { short: "?", band: "old", text: "age unknown" };
  if (mins < 1) return { short: "now", band: "fresh", text: "posted just now" };
  if (mins < 60) return { short: `${mins}m`, band: "fresh", text: `posted ${mins} minute${mins === 1 ? "" : "s"} ago` };
  const hours = Math.floor(mins / 60);
  if (hours < 24) {
    return { short: `${hours}h`, band: hours < 3 ? "early" : "today", text: `posted ${hours} hour${hours === 1 ? "" : "s"} ago` };
  }
  const days = Math.floor(hours / 24);
  return { short: `${days}d`, band: "old", text: `posted ${days} day${days === 1 ? "" : "s"} ago` };
}

const BANDS = [
  { id: "pinned", title: "Featured", note: "pinned by the employer" },
  { id: "fresh", title: "Fresh", note: "under 1 hour old" },
  { id: "early", title: "Early", note: "1 to 3 hours old" },
  { id: "today", title: "Today", note: "3 to 24 hours old" },
  { id: "old", title: "Earlier", note: "over a day old" }
];

// Scraped summaries arrive as hashtag runs and "| Poster Name" prefixes. Show the sentence, not the noise.
function cleanSummary(job) {
  let text = (job.summary || "")
    .replace(/#[\p{L}\p{N}_]+/gu, " ")
    .replace(/\|\s*\d+\s+comments?(\s+on LinkedIn)?/gi, " ")
    .replace(/\s*\|\s*/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  const poster = (job.poster_name || "").trim();
  if (poster && text.toLowerCase().startsWith(poster.toLowerCase())) {
    text = text.slice(poster.length).trim();
  }
  return text;
}

function parsePitches(job) {
  if (job.cold_dm_pitch) {
    try {
      const obj = JSON.parse(job.cold_dm_pitch);
      if (obj && typeof obj === "object" && obj.portfolio) return obj;
    } catch (e) {}
  }
  const fname = (job.poster_name || "").split(" ")[0] || "there";
  const stack = (job.tags || []).slice(0, 3).join(", ") || "full stack engineering";
  return {
    portfolio: `Hi ${fname}, saw your post regarding the ${job.title} role at ${job.company}. I specialize in ${stack} and have built production systems solving similar challenges. Would love to share 2 quick examples of my work!`,
    immediate: `Hi ${fname}, reaching out regarding the ${job.title} opening at ${job.company}. I have hands-on experience in ${stack} and am an immediate joiner (0-15 days notice). Would love to connect for 5 mins!`,
    senior: `Hi ${fname}, noticed you're hiring for ${job.title} at ${job.company}. Over the last several years, I've designed and scaled systems with ${stack}, focusing on reliability and velocity. Would love to share architecture highlights!`
  };
}

function mailtoHref(job, body) {
  const subject = `Application: ${job.title} - [Your Name]`;
  return `mailto:${encodeURIComponent(job.direct_email).replace(/%40/g, "@")}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
}

let toastTimer = null;
function showToast(message) {
  toast.textContent = message;
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, 4500);
}

// ---------- Chime (Web Audio, no asset) ----------

function playSonarChime() {
  if (!state.soundEnabled) return;
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const now = ctx.currentTime;
    [[523.25, 0, 0.15, 0.3], [659.25, 0.12, 0.2, 0.5]].forEach(([freq, start, gain, end]) => {
      const osc = ctx.createOscillator();
      const amp = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, now + start);
      amp.gain.setValueAtTime(gain, now + start);
      amp.gain.exponentialRampToValueAtTime(0.001, now + end);
      osc.connect(amp);
      amp.connect(ctx.destination);
      osc.start(now + start);
      osc.stop(now + end);
    });
  } catch (e) {
    console.log("Chime suppressed:", e);
  }
}

function renderSoundToggle() {
  const btn = $("audio-toggle-btn");
  btn.setAttribute("aria-pressed", String(state.soundEnabled));
  $("audio-status").textContent = state.soundEnabled ? "Chime on" : "Chime off";
  $("audio-icon-use").setAttribute("href", state.soundEnabled ? "#i-bell" : "#i-bell-off");
}

// ---------- Saved / applied ----------

function updateCounters() {
  $("saved-counter").textContent = state.savedJobIds.size;
  $("applied-counter").textContent = state.appliedJobIds.size;
  store.write("hiringsonar_saved_ids", [...state.savedJobIds]);
  store.write("hiringsonar_applied_ids", [...state.appliedJobIds]);
}

function toggleInSet(set, jobId) {
  if (set.has(jobId)) set.delete(jobId); else set.add(jobId);
  updateCounters();
  if (state.activeMarket === "saved" || state.activeMarket === "applied") {
    state.jobs = state.jobs.filter((j) => viewFilter(j));
  }
  renderJobs();
}

function viewFilter(job) {
  if (state.activeMarket === "saved") return state.savedJobIds.has(job.id);
  if (state.activeMarket === "applied") return state.appliedJobIds.has(job.id);
  return true;
}

// ---------- Data ----------

async function loadStats() {
  try {
    const res = await fetch("/api/stats");
    if (!res.ok) return;
    const data = await res.json();
    $("stat-jobs").textContent = data.total_jobs || 0;
    $("badge-india-count").textContent = data.india_jobs || 0;
    $("badge-global-count").textContent = data.global_jobs || 0;
  } catch (err) {
    console.error("Failed to load stats:", err);
  }
}

function headingText() {
  switch (state.activeMarket) {
    case "saved": return "Saved posts";
    case "applied": return "Posts you applied to";
    case "global": return "Global Remote openings";
    case "all": return "All openings";
    default: return state.activeCity ? `${state.activeCity === "Remote" ? "Remote India" : state.activeCity} openings` : "India openings";
  }
}

function viewKey() {
  return [state.activeMarket, state.activeCity, state.activeTag, state.remoteOnly, state.query].join("|");
}

async function fetchJobs({ silent = false } = {}) {
  const personal = state.activeMarket === "saved" || state.activeMarket === "applied";
  const params = new URLSearchParams();
  if (state.query) params.set("q", state.query);
  if (state.activeMarket === "india" || state.activeMarket === "global") params.set("market", state.activeMarket);
  if (state.activeCity) params.set("city", state.activeCity);
  if (state.activeTag) params.set("tag", state.activeTag);
  if (state.remoteOnly) params.set("remote", "1");
  if (personal || state.activeMarket === "all") params.set("limit", "200");

  streamHeading.textContent = headingText();
  const key = viewKey();
  if (!silent) {
    jobsCount.textContent = "Loading posts";
    if (state.jobs.length === 0) renderSkeleton();
  }

  try {
    const res = await fetch(`/api/jobs?${params.toString()}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (key !== viewKey()) return; // a newer request owns the view
    const jobs = (data.jobs || []).filter(viewFilter);

    // A post that was not here on the last look at this same view is an arrival.
    state.newIds = new Set();
    if (state.lastViewKey === key) {
      const known = new Set(state.jobs.map((j) => j.id));
      jobs.forEach((j) => { if (!known.has(j.id)) state.newIds.add(j.id); });
      if (jobs.some((j) => state.newIds.has(j.id) && minutesOld(j) < 60)) playSonarChime();
    }
    const unchanged = silent && state.lastViewKey === key && state.newIds.size === 0 && jobs.length === state.jobs.length;
    state.lastViewKey = key;
    state.jobs = jobs;
    if (unchanged) return; // nothing arrived: leave the DOM, and the reader's focus, alone
    errorState.hidden = true;
    renderJobs();
  } catch (err) {
    console.error("Error fetching jobs:", err);
    if (silent && state.jobs.length) return; // keep what is on screen
    state.jobs = [];
    jobsContainer.innerHTML = "";
    emptyState.hidden = true;
    errorState.hidden = false;
    jobsCount.textContent = "Not loaded";
  }
}

// ---------- Render ----------

function renderSkeleton() {
  emptyState.hidden = true;
  errorState.hidden = true;
  const row = (w) => `
    <div class="row"><div class="row-head">
      <div class="sk sk-sticker"></div>
      <div class="sk sk-line" style="width:${w}%"></div>
    </div></div>`;
  jobsContainer.innerHTML = `<div class="band skeleton" aria-hidden="true"><div class="band-list">${[58, 44, 66, 50, 61, 39, 54, 47].map(row).join("")}</div></div>`;
}

function rowHtml(job) {
  const saved = state.savedJobIds.has(job.id);
  const applied = state.appliedJobIds.has(job.id);
  const open = state.openId === job.id;
  const age = ageLabel(minutesOld(job));
  const pinned = !!job.is_featured;

  const sticker = pinned
    ? `<span class="sticker sticker-pinned" title="Featured, ${escapeHtml(age.text)}">PIN</span>`
    : `<span class="sticker sticker-${age.band}" data-sticker title="${escapeHtml(age.text)}">${age.short}</span>`;

  const company = (job.company || "").trim();
  const poster = (job.poster_name || "").trim();
  const posterTitle = (job.poster_title || "").trim();
  const same = (a, b) => a.toLowerCase() === b.toLowerCase();
  const posterType = { founder: "Founder or lead", agency: "Staffing partner" }[job.poster_type] || "Direct team";

  // Collapsed line: only what helps decide whether to look closer.
  const facts = [
    applied && "<b>Applied</b>",
    job.salary_range && `<b>${escapeHtml(job.salary_range)}</b>`,
    job.experience_level && escapeHtml(job.experience_level),
    job.poster_type === "founder" && "Founder post"
  ].filter(Boolean).join(" · ");

  const meta = [
    poster && !same(poster, company) && `<li>Posted by ${escapeHtml(poster)}${posterTitle && !same(posterTitle, company) && !same(posterTitle, poster) ? `, ${escapeHtml(posterTitle)}` : ""}</li>`,
    `<li>${posterType}</li>`,
    `<li>${job.source === "hacker_news" ? "Hacker News" : "LinkedIn"}</li>`,
    `<li>${escapeHtml(age.text)}</li>`
  ].filter(Boolean).join("");

  const summary = cleanSummary(job);
  const tags = (job.tags || []).map((t) => `<li>${escapeHtml(t)}</li>`).join("");
  const pitches = parsePitches(job);
  const emailBtn = job.direct_email
    ? `<a class="btn" href="${escapeHtml(mailtoHref(job, pitches.immediate || pitches.portfolio))}" title="Email ${escapeHtml(job.direct_email)} with a drafted pitch">${icon("mail")} Email</a>`
    : "";
  const id = escapeHtml(job.id);

  return `
    <article class="row${applied ? " is-applied" : ""}${open ? " is-open" : ""}${state.newIds.has(job.id) ? " is-new" : ""}" data-job-id="${id}">
      <div class="row-head">
        ${sticker}
        <button class="row-toggle" type="button" data-action="toggle" aria-expanded="${open}" aria-controls="body-${id}">
          <span class="row-what">
            <span class="row-title">${escapeHtml(job.title)}</span>
            <span class="row-co">${escapeHtml(company || poster)}</span>
          </span>
          <span class="row-loc">${escapeHtml(job.location)}</span>
          <span class="row-facts">${facts}</span>
          <svg class="icon row-chev" aria-hidden="true"><use href="#i-chev"/></svg>
        </button>
        <div class="row-side">
          <a class="btn row-open" href="${escapeHtml(job.post_url)}" target="_blank" rel="noopener noreferrer" title="Open the original post"><span>Open post</span> ${icon("out")}</a>
          <button class="icon-btn row-save" type="button" data-action="save" aria-pressed="${saved}" aria-label="${saved ? "Remove from saved" : "Save post"}" title="${saved ? "Remove from saved" : "Save post"}">${icon("bookmark")}</button>
        </div>
      </div>
      <div class="row-body" id="body-${id}"${open ? "" : " hidden"}>
        <ul class="row-meta">${meta}</ul>
        ${summary ? `<p class="row-summary">${escapeHtml(summary)}</p>` : ""}
        ${tags ? `<ul class="row-tags" aria-label="Tags">${tags}</ul>` : ""}
        <div class="row-actions">
          <button class="btn btn-primary" type="button" data-action="pitch">${icon("pitch")} Write pitch</button>
          ${emailBtn}
          <button class="btn" type="button" data-action="applied" aria-pressed="${applied}">${icon("check")} ${applied ? "Applied (undo)" : "Mark applied"}</button>
        </div>
      </div>
    </article>`;
}

function renderJobs() {
  const n = state.jobs.length;
  jobsCount.textContent = `${n} ${n === 1 ? "post" : "posts"}`;

  if (n === 0) {
    jobsContainer.innerHTML = "";
    const filtered = state.query || state.activeTag || state.activeCity || state.remoteOnly;
    if (state.activeMarket === "saved" && !filtered) {
      emptyTitle.textContent = "No saved posts yet";
      emptyText.textContent = "Use the bookmark on any post to keep it here. Saved posts stay in this browser.";
    } else if (state.activeMarket === "applied" && !filtered) {
      emptyTitle.textContent = "Nothing marked applied yet";
      emptyText.textContent = "Mark a post applied after you reach out and it moves here, so you never pitch the same poster twice.";
    } else {
      emptyTitle.textContent = "Nothing matches these filters";
      emptyText.textContent = "Clear the search or pick a wider view. New posts land here as soon as they are detected.";
    }
    emptyState.hidden = false;
    return;
  }
  emptyState.hidden = true;

  const groups = {};
  state.jobs.forEach((job) => {
    const band = job.is_featured ? "pinned" : ageLabel(minutesOld(job)).band;
    (groups[band] = groups[band] || []).push(job);
  });

  jobsContainer.innerHTML = BANDS.filter((b) => groups[b.id]).map((b) => `
    <section class="band" data-band="${b.id}">
      <div class="band-head">
        <span class="band-swatch" style="background:var(--${b.id === "pinned" ? "ink" : b.id})"></span>
        <h3>${b.title}</h3><span>${b.note}</span>
        <span class="band-rule"></span>
        <span>${groups[b.id].length} ${groups[b.id].length === 1 ? "post" : "posts"}</span>
      </div>
      <div class="band-list">${groups[b.id].map(rowHtml).join("")}</div>
    </section>`).join("");
  state.newIds = new Set();
}

// Stickers age in place once a minute. If a post crosses into another band, regroup.
function tickStickers() {
  let regroup = false;
  jobsContainer.querySelectorAll(".row").forEach((row) => {
    const sticker = row.querySelector("[data-sticker]");
    const job = state.jobs.find((j) => j.id === row.dataset.jobId);
    if (!sticker || !job) return;
    const age = ageLabel(minutesOld(job));
    sticker.textContent = age.short;
    sticker.className = `sticker sticker-${age.band}`;
    sticker.title = age.text;
    if (row.closest(".band").dataset.band !== age.band) regroup = true;
  });
  if (regroup && !jobsContainer.contains(document.activeElement)) renderJobs();
}

// ---------- Feed actions (delegated) ----------

function setRowOpen(row, open) {
  row.classList.toggle("is-open", open);
  row.querySelector(".row-toggle").setAttribute("aria-expanded", String(open));
  row.querySelector(".row-body").hidden = !open;
}

jobsContainer.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-action]");
  if (!btn) return;
  const row = btn.closest(".row");
  const jobId = row.dataset.jobId;
  const action = btn.dataset.action;
  if (action === "toggle") {
    // One post open at a time keeps the list a list.
    const opening = state.openId !== jobId;
    const prev = jobsContainer.querySelector(".row.is-open");
    if (prev) setRowOpen(prev, false);
    state.openId = opening ? jobId : null;
    if (opening) setRowOpen(row, true);
    return;
  }
  if (action === "pitch") {
    const job = state.jobs.find((j) => j.id === jobId);
    if (job) openDmModal(job);
    return;
  }
  toggleInSet(action === "save" ? state.savedJobIds : state.appliedJobIds, jobId);
  const again = jobsContainer.querySelector(`.row[data-job-id="${CSS.escape(jobId)}"] [data-action="${action}"]`);
  if (again) again.focus(); else $("feed").focus();
});

// ---------- Views and filters ----------

function setPressed(buttons, active) {
  buttons.forEach((b) => b.setAttribute("aria-pressed", String(b === active)));
}

function selectMarket(market) {
  state.activeMarket = market;
  state.activeCity = "";
  marketTabs.forEach((t) => t.setAttribute("aria-selected", String(t.dataset.market === market)));
  setPressed(cityChips, cityChips[0]);
  cityRow.hidden = market !== "india";
  state.jobs = [];
  fetchJobs();
}

marketTabs.forEach((tab) => tab.addEventListener("click", () => selectMarket(tab.dataset.market)));

cityChips.forEach((chip) => chip.addEventListener("click", () => {
  setPressed(cityChips, chip);
  state.activeCity = chip.dataset.city;
  fetchJobs();
}));

tagChips.forEach((chip) => chip.addEventListener("click", () => {
  setPressed(tagChips, chip);
  state.activeTag = chip.dataset.tag;
  fetchJobs();
}));

let searchTimeout = null;
searchInput.addEventListener("input", (e) => {
  clearTimeout(searchTimeout);
  state.query = e.target.value.trim();
  searchTimeout = setTimeout(() => fetchJobs(), 250);
});

remoteCheckbox.addEventListener("change", (e) => {
  state.remoteOnly = e.target.checked;
  fetchJobs();
});

$("reset-filters-btn").addEventListener("click", () => {
  state.query = "";
  state.activeTag = "";
  state.remoteOnly = false;
  searchInput.value = "";
  remoteCheckbox.checked = false;
  setPressed(tagChips, tagChips[0]);
  selectMarket("india");
});

$("retry-btn").addEventListener("click", () => fetchJobs());

window.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    searchInput.focus();
    searchInput.select();
  }
});

$("audio-toggle-btn").addEventListener("click", () => {
  state.soundEnabled = !state.soundEnabled;
  store.write("hiringsonar_sound", state.soundEnabled);
  renderSoundToggle();
  playSonarChime();
});

// ---------- Pitch composer ----------

function updatePitchText() {
  const job = state.activePitchJob;
  if (!job) return;
  const pitches = parsePitches(job);
  dmPitchText.value = pitches[state.activePitchTone] || pitches.portfolio;
  syncEmailLink();
}

function syncEmailLink() {
  const job = state.activePitchJob;
  dmEmailBtn.hidden = !(job && job.direct_email);
  if (job && job.direct_email) dmEmailBtn.href = mailtoHref(job, dmPitchText.value);
}

function openDmModal(job) {
  state.activePitchJob = job;
  state.activePitchTone = "portfolio";
  $("dm-modal-role").textContent = `Pitch for ${job.title}${job.company ? ` at ${job.company}` : ""}`;
  pitchTabs.forEach((t) => t.setAttribute("aria-pressed", String(t.dataset.tone === "portfolio")));
  updatePitchText();
  dmOpenBtn.href = job.post_url;
  $("dm-open-label").textContent = job.source === "hacker_news" ? "Open on Hacker News" : "Open on LinkedIn";
  $("copy-btn-text").textContent = "Copy pitch";
  dmModal.showModal();
}

pitchTabs.forEach((tab) => tab.addEventListener("click", () => {
  pitchTabs.forEach((t) => t.setAttribute("aria-pressed", String(t === tab)));
  state.activePitchTone = tab.dataset.tone;
  updatePitchText();
}));

dmPitchText.addEventListener("input", syncEmailLink);

$("copy-pitch-btn").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(dmPitchText.value);
  } catch (err) {
    dmPitchText.select();
    document.execCommand("copy");
  }
  $("copy-btn-text").textContent = "Copied";
  setTimeout(() => { $("copy-btn-text").textContent = "Copy pitch"; }, 2500);
});

// ---------- Dialog plumbing ----------

[dmModal, alertModal, featuredModal].forEach((modal) => {
  modal.addEventListener("click", (e) => {
    if (e.target !== modal) return; // only the backdrop targets the dialog itself
    const r = modal.getBoundingClientRect();
    const inside = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
    if (!inside) modal.close();
  });
});

$("close-dm-modal").addEventListener("click", () => dmModal.close());
$("open-alert-modal-btn").addEventListener("click", () => alertModal.showModal());
$("close-alert-modal").addEventListener("click", () => alertModal.close());
$("cancel-alert-btn").addEventListener("click", () => alertModal.close());
$("open-featured-modal-btn").addEventListener("click", () => featuredModal.showModal());
$("close-featured-modal").addEventListener("click", () => featuredModal.close());
$("cancel-featured-btn").addEventListener("click", () => featuredModal.close());
$("footer-post-job").addEventListener("click", (e) => {
  e.preventDefault();
  featuredModal.showModal();
});

async function submitForm({ form, url, data, button, busyLabel, statusEl, onSuccess }) {
  const idleLabel = button.textContent;
  button.textContent = busyLabel;
  button.disabled = true;
  statusEl.hidden = true;
  try {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data)
    });
    const result = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(result.error || "The server rejected this. Check the fields and try again.");
    form.reset();
    onSuccess();
  } catch (err) {
    statusEl.textContent = err instanceof TypeError
      ? "Could not reach the server. Check your connection and try again."
      : err.message;
    statusEl.hidden = false;
  } finally {
    button.textContent = idleLabel;
    button.disabled = false;
  }
}

alertForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const fd = new FormData(alertForm);
  submitForm({
    form: alertForm,
    url: "/api/alerts/subscribe",
    data: {
      email: fd.get("email"),
      telegram_handle: fd.get("telegram_handle"),
      city_filter: fd.get("city_filter"),
      role_keywords: fd.get("role_keywords"),
      market: state.activeMarket === "global" ? "global" : "india"
    },
    button: $("submit-alert-btn"),
    busyLabel: "Turning on",
    statusEl: $("alert-status"),
    onSuccess: () => {
      alertModal.close();
      showToast("Alerts are on. We will message you when a matching post is detected.");
    }
  });
});

featuredForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const fd = new FormData(featuredForm);
  submitForm({
    form: featuredForm,
    url: "/api/featured/submit",
    data: {
      company: fd.get("company"),
      title: fd.get("title"),
      location: fd.get("location"),
      apply_url: fd.get("apply_url"),
      description: fd.get("description"),
      contact_email: fd.get("contact_email"),
      tags: (fd.get("tags") || "").split(",").map((t) => t.trim()).filter(Boolean)
    },
    button: $("submit-featured-btn"),
    busyLabel: "Submitting",
    statusEl: $("featured-status"),
    onSuccess: () => {
      featuredModal.close();
      showToast("Submitted. We will review it and email your invoice and confirmation link.");
      loadStats();
      fetchJobs({ silent: true });
    }
  });
});

// ---------- Start ----------

if (!/Mac|iPhone|iPad/.test(navigator.platform)) $("kbd-hint").textContent = "Ctrl K";
renderSoundToggle();
updateCounters();
loadStats();
fetchJobs();

setInterval(tickStickers, 60 * 1000);
setInterval(() => {
  if (document.hidden || document.querySelector("dialog[open]")) return;
  loadStats();
  fetchJobs({ silent: true });
}, REFRESH_MS);
