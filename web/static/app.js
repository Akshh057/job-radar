// JobRadar 2.0 Web Client - High-Speed Founder Hiring Alert Stream

let state = {
  jobs: [],
  query: "",
  activeMarket: "india", // 'india', 'global', 'all', or 'saved'
  activeCity: "",
  activeTag: "",
  remoteOnly: false,
  activePitchJob: null,
  activePitchTone: "portfolio",
  soundEnabled: true,
  savedJobIds: new Set(JSON.parse(localStorage.getItem("jobradar_saved_ids") || "[]")),
  appliedJobIds: new Set(JSON.parse(localStorage.getItem("jobradar_applied_ids") || "[]"))
};

// DOM Elements
const jobsContainer = document.getElementById("jobs-container");
const jobsCountBadge = document.getElementById("jobs-count-badge");
const emptyState = document.getElementById("empty-state");
const searchInput = document.getElementById("search-input");
const remoteCheckbox = document.getElementById("remote-only-checkbox");
const tagPills = document.querySelectorAll(".tag-btn");
const resetFiltersBtn = document.getElementById("reset-filters-btn");
const streamHeading = document.getElementById("stream-heading");

// Market and City Elements
const marketTabs = document.querySelectorAll("#market-tabs .market-tab");
const cityChipsContainer = document.getElementById("city-chips-container");
const cityChips = document.querySelectorAll("#city-chips-container .city-chip");
const badgeIndiaCount = document.getElementById("badge-india-count");
const badgeGlobalCount = document.getElementById("badge-global-count");
const badgeSavedTabCount = document.getElementById("badge-saved-tab-count");

// Header Nav Actions
const audioToggleBtn = document.getElementById("audio-toggle-btn");
const audioStatus = document.getElementById("audio-status");
const audioIcon = document.getElementById("audio-icon");
const viewSavedBtn = document.getElementById("view-saved-btn");
const viewAppliedBtn = document.getElementById("view-applied-btn");
const savedCounter = document.getElementById("saved-counter");
const appliedCounter = document.getElementById("applied-counter");

// Modals
const dmModal = document.getElementById("dm-modal");
const closeDmModalBtn = document.getElementById("close-dm-modal");
const dmModalRole = document.getElementById("dm-modal-role");
const dmPitchText = document.getElementById("dm-pitch-text");
const copyPitchBtn = document.getElementById("copy-pitch-btn");
const copyBtnText = document.getElementById("copy-btn-text");
const dmOpenLinkedinBtn = document.getElementById("dm-open-linkedin-btn");
const dmEmailRecruiterBtn = document.getElementById("dm-email-recruiter-btn");
const pitchTabs = document.querySelectorAll(".pitch-tab");

// VIP Alert Modal
const alertModal = document.getElementById("alert-modal");
const openAlertBtn = document.getElementById("open-alert-modal-btn");
const closeAlertBtn = document.getElementById("close-alert-modal");
const cancelAlertBtn = document.getElementById("cancel-alert-btn");
const alertForm = document.getElementById("alert-subscription-form");

// Featured Job Modal
const featuredModal = document.getElementById("featured-modal");
const openFeaturedBtn = document.getElementById("open-featured-modal-btn");
const closeFeaturedBtn = document.getElementById("close-featured-modal");
const cancelFeaturedBtn = document.getElementById("cancel-featured-btn");
const featuredForm = document.getElementById("featured-job-form");
const footerPostJob = document.getElementById("footer-post-job");

// Stats elements
const statIndia = document.getElementById("stat-india");
const statGlobal = document.getElementById("stat-global");
const statJobs = document.getElementById("stat-jobs");

// Web Audio API Synthesizer (Zero MP3 file dependency)
function playRadarChime() {
  if (!state.soundEnabled) return;
  try {
    const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    const now = audioCtx.currentTime;
    
    // Note 1: 523.25 Hz (C5)
    const osc1 = audioCtx.createOscillator();
    const gain1 = audioCtx.createGain();
    osc1.type = "sine";
    osc1.frequency.setValueAtTime(523.25, now);
    gain1.gain.setValueAtTime(0.15, now);
    gain1.gain.exponentialRampToValueAtTime(0.001, now + 0.3);
    osc1.connect(gain1);
    gain1.connect(audioCtx.destination);
    osc1.start(now);
    osc1.stop(now + 0.3);

    // Note 2: 659.25 Hz (E5)
    const osc2 = audioCtx.createOscillator();
    const gain2 = audioCtx.createGain();
    osc2.type = "sine";
    osc2.frequency.setValueAtTime(659.25, now + 0.12);
    gain2.gain.setValueAtTime(0.2, now + 0.12);
    gain2.gain.exponentialRampToValueAtTime(0.001, now + 0.5);
    osc2.connect(gain2);
    gain2.connect(audioCtx.destination);
    osc2.start(now + 0.12);
    osc2.stop(now + 0.5);
  } catch (e) {
    console.log("Audio alert suppressed:", e);
  }
}

// Update LocalStorage Counters
function updateStorageCounters() {
  if (savedCounter) savedCounter.textContent = state.savedJobIds.size;
  if (appliedCounter) appliedCounter.textContent = state.appliedJobIds.size;
  if (badgeSavedTabCount) badgeSavedTabCount.textContent = state.savedJobIds.size;
  localStorage.setItem("jobradar_saved_ids", JSON.stringify([...state.savedJobIds]));
  localStorage.setItem("jobradar_applied_ids", JSON.stringify([...state.appliedJobIds]));
}

// Toggle Save / Bookmark
function toggleSave(jobId) {
  if (state.savedJobIds.has(jobId)) {
    state.savedJobIds.delete(jobId);
  } else {
    state.savedJobIds.add(jobId);
  }
  updateStorageCounters();
  renderJobs();
}

// Toggle Applied
function toggleApplied(jobId) {
  if (state.appliedJobIds.has(jobId)) {
    state.appliedJobIds.delete(jobId);
  } else {
    state.appliedJobIds.add(jobId);
  }
  updateStorageCounters();
  renderJobs();
}

// Time Formatter
function formatRelativeTime(dateString) {
  if (!dateString) return "Recently";
  const date = new Date(dateString);
  const now = new Date();
  const diffInMinutes = Math.floor((now - date) / (1000 * 60));
  
  if (diffInMinutes < 1) return "Just now ⚡";
  if (diffInMinutes < 60) return `${diffInMinutes}m ago`;
  const diffInHours = Math.floor(diffInMinutes / 60);
  if (diffInHours < 24) {
    const remMins = diffInMinutes % 60;
    return remMins > 0 && diffInHours < 4 ? `${diffInHours}h ${remMins}m ago` : `${diffInHours}h ago`;
  }
  const diffInDays = Math.floor(diffInHours / 24);
  return `${diffInDays}d ago`;
}

// Fetch Stats & Badges
async function loadStats() {
  try {
    const res = await fetch("/api/stats");
    if (!res.ok) return;
    const data = await res.json();
    if (statIndia) statIndia.textContent = data.india_jobs || "0";
    if (statGlobal) statGlobal.textContent = data.global_jobs || "0";
    if (statJobs) statJobs.textContent = data.total_jobs || "0";
    if (badgeIndiaCount) badgeIndiaCount.textContent = data.india_jobs || "0";
    if (badgeGlobalCount) badgeGlobalCount.textContent = data.global_jobs || "0";
  } catch (err) {
    console.error("Failed to load stats:", err);
  }
}

// Fetch Jobs
async function fetchJobs() {
  const params = new URLSearchParams();
  if (state.query) params.set("q", state.query);
  if (state.activeMarket && state.activeMarket !== "all" && state.activeMarket !== "saved") {
    params.set("market", state.activeMarket);
  }
  if (state.activeCity) params.set("city", state.activeCity);
  if (state.activeTag) params.set("tag", state.activeTag);
  if (state.remoteOnly) params.set("remote", "1");
  
  if (jobsCountBadge) jobsCountBadge.textContent = "Scanning...";
  
  // Update Stream Heading
  if (streamHeading) {
    if (state.activeMarket === "saved") {
      streamHeading.textContent = `⭐ My Bookmarked Openings`;
    } else if (state.activeMarket === "india") {
      streamHeading.textContent = state.activeCity 
        ? `🇮🇳 ${state.activeCity} Tech Openings` 
        : `🇮🇳 India Tech Openings`;
    } else if (state.activeMarket === "global") {
      streamHeading.textContent = `🌍 Global & US Remote Openings`;
    } else {
      streamHeading.textContent = `⚡ All Live Openings`;
    }
  }

  try {
    const res = await fetch(`/api/jobs?${params.toString()}`);
    if (!res.ok) throw new Error("Network response was not ok");
    const data = await res.json();
    let jobs = data.jobs || [];
    
    // Filter by saved if activeMarket === 'saved'
    if (state.activeMarket === "saved") {
      jobs = jobs.filter(j => state.savedJobIds.has(j.id));
    }
    
    // Check if new sub-hour post exists to play chime
    const hasSubHour = jobs.some(j => {
      const mins = (new Date() - new Date(j.posted_at || j.created_at)) / (1000 * 60);
      return mins < 60;
    });
    if (hasSubHour && state.jobs.length > 0 && jobs.length > state.jobs.length) {
      playRadarChime();
    }
    
    state.jobs = jobs;
    renderJobs();
  } catch (err) {
    console.error("Error fetching jobs:", err);
    if (jobsCountBadge) jobsCountBadge.textContent = "Error loading";
  }
}

// Render Job Cards
function renderJobs() {
  jobsContainer.innerHTML = "";
  if (jobsCountBadge) jobsCountBadge.textContent = `${state.jobs.length} active roles`;
  
  if (state.jobs.length === 0) {
    emptyState.style.display = "block";
    return;
  }
  
  emptyState.style.display = "none";
  
  state.jobs.forEach(job => {
    const card = document.createElement("article");
    const isSaved = state.savedJobIds.has(job.id);
    const isApplied = state.appliedJobIds.has(job.id);
    
    card.className = `job-card ${job.is_featured ? "is-featured" : ""} ${isApplied ? "is-applied" : ""}`;
    card.id = `job-${job.id}`;
    
    const initials = (job.poster_name || job.company || "HR")
      .split(" ")
      .map(w => w[0])
      .slice(0, 2)
      .join("")
      .toUpperCase();
      
    const tagsHtml = (job.tags || [])
      .map(tag => `<span class="pill-tag">${escapeHtml(tag)}</span>`)
      .join("");
      
    const featuredBadge = job.is_featured
      ? `<span class="featured-badge">⭐ Featured Sponsor</span>`
      : "";

    const isIndia = (job.market === "india") || (job.location && job.location.toLowerCase().includes("india"));
    const locBadgeClass = isIndia ? "badge-loc badge-loc-india" : "badge-loc badge-loc-global";
    const locIcon = isIndia ? "🇮🇳" : "🌍";

    // Recency badge
    const postedDate = new Date(job.posted_at || job.created_at);
    const minsAgo = Math.floor((new Date() - postedDate) / (1000 * 60));
    let freshBadge = "";
    if (minsAgo < 75) {
      freshBadge = `<span class="badge-fresh-live"><span class="fresh-dot"></span>⚡ Sub-1h Post</span>`;
    } else if (minsAgo < 180) {
      freshBadge = `<span class="badge-fresh-hot">🔥 Early Radar</span>`;
    }

    // Poster Type badge
    let posterTypeBadge = "";
    if (job.poster_type === "founder") {
      posterTypeBadge = `<span class="badge-meta badge-founder">👑 Founder / Lead</span>`;
    } else if (job.poster_type === "agency") {
      posterTypeBadge = `<span class="badge-meta badge-agency">📋 Staffing Partner</span>`;
    } else {
      posterTypeBadge = `<span class="badge-meta badge-company">🏢 Direct Team</span>`;
    }

    // Experience badge
    const expBadge = job.experience_level ? `<span class="badge-meta badge-exp">🎓 ${escapeHtml(job.experience_level)}</span>` : "";

    // Salary / LPA badge
    const salBadge = job.salary_range ? `<span class="badge-meta badge-salary">💰 ${escapeHtml(job.salary_range)}</span>` : "";

    // Direct Email badge
    const emailButton = job.direct_email ? `
      <a href="mailto:${escapeHtml(job.direct_email)}?subject=Application:%20${encodeURIComponent(job.title)}%20-%20[Candidate%20Name]&body=${encodeURIComponent(getPitchSnippet(job))}" class="btn-email-direct" title="1-Click Direct Email">
        📧 Email Lead (${escapeHtml(job.direct_email.split('@')[0])}...)
      </a>
    ` : "";

    // Source link title
    const sourceIcon = job.source === "hacker_news" ? "🟠 Hacker News" : "🚀 Open Post";

    card.innerHTML = `
      <div class="card-top">
        <div class="card-meta">
          <div class="poster-row">
            <span class="poster-avatar ${job.source === 'hacker_news' ? 'avatar-hn' : ''}">${initials}</span>
            <span class="poster-name">${escapeHtml(job.poster_name || "Hiring Lead")}</span>
            <span>•</span>
            <span class="poster-title">${escapeHtml(job.poster_title || job.company)}</span>
            ${freshBadge}
            <button class="btn-save-bookmark ${isSaved ? 'active' : ''}" data-job-id="${job.id}" title="${isSaved ? 'Remove Bookmark' : 'Save Job'}">
              ${isSaved ? '⭐ Saved' : '☆ Save'}
            </button>
          </div>
          <h3 class="job-role">${escapeHtml(job.title)}</h3>
          <div class="company-row">
            <span class="company-name">${escapeHtml(job.company)}</span>
            <span class="${locBadgeClass}">${locIcon} ${escapeHtml(job.location)}</span>
            ${posterTypeBadge}
            ${expBadge}
            ${salBadge}
            ${featuredBadge}
          </div>
        </div>
      </div>

      <p class="job-summary">${escapeHtml(job.summary)}</p>

      <div class="card-tags">
        ${tagsHtml}
      </div>

      <div class="card-actions">
        <span class="posted-time ${minsAgo < 180 ? 'time-fresh' : ''}">🕒 Posted ${formatRelativeTime(job.posted_at || job.created_at)}</span>
        <div class="action-buttons">
          <button class="btn-applied-toggle ${isApplied ? 'applied' : ''}" data-job-id="${job.id}">
            ${isApplied ? '✓ Applied' : 'Mark Applied'}
          </button>
          ${emailButton}
          <button class="btn-secondary copy-dm-trigger" data-job-id="${job.id}">
            💬 1-Click Cold DM
          </button>
          <a href="${escapeHtml(job.post_url)}" target="_blank" rel="noopener noreferrer" class="btn-primary">
            ${sourceIcon}
          </a>
        </div>
      </div>
    `;
    
    jobsContainer.appendChild(card);
  });
  
  // Attach Cold DM Click Listeners
  document.querySelectorAll(".copy-dm-trigger").forEach(btn => {
    btn.addEventListener("click", () => {
      const jobId = btn.dataset.jobId;
      const job = state.jobs.find(j => j.id === jobId);
      if (job) openDmModal(job);
    });
  });

  // Attach Save Listeners
  document.querySelectorAll(".btn-save-bookmark").forEach(btn => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleSave(btn.dataset.jobId);
    });
  });

  // Attach Applied Listeners
  document.querySelectorAll(".btn-applied-toggle").forEach(btn => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleApplied(btn.dataset.jobId);
    });
  });
}

function getPitchSnippet(job) {
  let pitches = parsePitches(job);
  return pitches.immediate || pitches.portfolio;
}

function parsePitches(job) {
  if (job.cold_dm_pitch) {
    try {
      const obj = JSON.parse(job.cold_dm_pitch);
      if (obj && typeof obj === "object" && obj.portfolio) return obj;
    } catch (e) {}
  }
  const fname = (job.poster_name || "").split(" ")[0] || "there";
  const tagsList = (job.tags || []).slice(0, 3).join(", ") || "full stack engineering";
  return {
    portfolio: `Hi ${fname}, saw your post regarding the ${job.title} role at ${job.company}. I specialize in ${tagsList} and have built production systems solving similar challenges. Would love to share 2 quick examples of my work!`,
    immediate: `Hi ${fname}, reaching out regarding the ${job.title} opening at ${job.company}. I have hands-on experience in ${tagsList} and am an immediate joiner (0-15 days notice). Would love to connect for 5 mins!`,
    senior: `Hi ${fname}, noticed you're hiring for ${job.title} at ${job.company}. Over the last several years, I've designed and scaled systems with ${tagsList}, focusing on reliability and velocity. Would love to share architecture highlights!`
  };
}

function escapeHtml(str) {
  if (!str) return "";
  return str.replace(/[&<>'"]/g, 
    tag => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[tag] || tag)
  );
}

// Modal Handlers
function openDmModal(job) {
  state.activePitchJob = job;
  state.activePitchTone = "portfolio";
  dmModalRole.textContent = `Outreach Pitch for ${job.title} at ${job.company}`;
  
  // Set tabs
  pitchTabs.forEach(t => {
    t.classList.toggle("active", t.dataset.tone === "portfolio");
  });
  
  updatePitchText();
  dmOpenLinkedinBtn.href = job.post_url;
  dmOpenLinkedinBtn.textContent = job.source === "hacker_news" ? "🚀 Open Hacker News Post" : "🚀 Open Post on LinkedIn";
  
  // Direct email button in modal
  if (job.direct_email) {
    dmEmailRecruiterBtn.style.display = "inline-flex";
    dmEmailRecruiterBtn.href = `mailto:${job.direct_email}?subject=${encodeURIComponent("Application: " + job.title + " - [Your Name]")}&body=${encodeURIComponent(dmPitchText.value)}`;
  } else {
    dmEmailRecruiterBtn.style.display = "none";
  }
  
  copyBtnText.textContent = "Copy to Clipboard";
  dmModal.showModal();
}

function updatePitchText() {
  if (!state.activePitchJob) return;
  const pitches = parsePitches(state.activePitchJob);
  dmPitchText.value = pitches[state.activePitchTone] || pitches.portfolio;
  if (state.activePitchJob.direct_email) {
    dmEmailRecruiterBtn.href = `mailto:${state.activePitchJob.direct_email}?subject=${encodeURIComponent("Application: " + state.activePitchJob.title + " - [Your Name]")}&body=${encodeURIComponent(dmPitchText.value)}`;
  }
}

// Pitch Tone Switching
pitchTabs.forEach(tab => {
  tab.addEventListener("click", () => {
    pitchTabs.forEach(t => t.classList.remove("active"));
    tab.classList.add("active");
    state.activePitchTone = tab.dataset.tone;
    updatePitchText();
  });
});

// Copy to Clipboard
copyPitchBtn.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(dmPitchText.value);
    copyBtnText.textContent = "Copied to Clipboard! ✓";
    setTimeout(() => {
      copyBtnText.textContent = "Copy to Clipboard";
    }, 3000);
  } catch (err) {
    dmPitchText.select();
    document.execCommand("copy");
    copyBtnText.textContent = "Copied! ✓";
  }
});

// Close Modals on backdrop click
[dmModal, featuredModal, alertModal].forEach(modal => {
  if (!modal) return;
  modal.addEventListener("click", (e) => {
    const rect = modal.getBoundingClientRect();
    const isInDialog = (
      rect.top <= e.clientY &&
      e.clientY <= rect.top + rect.height &&
      rect.left <= e.clientX &&
      e.clientX <= rect.left + rect.width
    );
    if (!isInDialog) {
      modal.close();
    }
  });
});

closeDmModalBtn.addEventListener("click", () => dmModal.close());

// VIP Role Alert Modal
openAlertBtn.addEventListener("click", () => alertModal.showModal());
closeAlertBtn.addEventListener("click", () => alertModal.close());
cancelAlertBtn.addEventListener("click", () => alertModal.close());

alertForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const formData = new FormData(alertForm);
  const data = {
    email: formData.get("email"),
    telegram_handle: formData.get("telegram_handle"),
    city_filter: formData.get("city_filter"),
    role_keywords: formData.get("role_keywords"),
    market: state.activeMarket === "global" ? "global" : "india"
  };
  
  const submitBtn = document.getElementById("submit-alert-btn");
  submitBtn.textContent = "Activating...";
  submitBtn.disabled = true;
  
  try {
    const res = await fetch("/api/alerts/subscribe", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data)
    });
    if (res.ok) {
      alert("🎉 VIP Alert activated! You'll receive real-time notifications for newly detected posts matching your criteria.");
      alertForm.reset();
      alertModal.close();
    } else {
      const err = await res.json();
      alert("Error: " + (err.error || "Failed to subscribe"));
    }
  } catch (err) {
    alert("Connection error: " + err);
  } finally {
    submitBtn.textContent = "Activate VIP Alerts";
    submitBtn.disabled = false;
  }
});

// Audio Toggle Button
audioToggleBtn.addEventListener("click", () => {
  state.soundEnabled = !state.soundEnabled;
  if (state.soundEnabled) {
    audioIcon.textContent = "🔔";
    audioStatus.textContent = "Sound: On";
    audioToggleBtn.classList.remove("muted");
    playRadarChime();
  } else {
    audioIcon.textContent = "🔕";
    audioStatus.textContent = "Sound: Muted";
    audioToggleBtn.classList.add("muted");
  }
});

// Saved / Applied Quick Filter Handlers
viewSavedBtn.addEventListener("click", () => {
  marketTabs.forEach(t => t.classList.toggle("active", t.dataset.market === "saved"));
  state.activeMarket = "saved";
  state.activeCity = "";
  cityChipsContainer.style.display = "none";
  fetchJobs();
});

viewAppliedBtn.addEventListener("click", () => {
  state.query = "";
  // Filter current jobs to applied
  const appliedJobs = state.jobs.filter(j => state.appliedJobIds.has(j.id));
  if (streamHeading) streamHeading.textContent = `✓ Jobs You Applied To (${appliedJobs.length})`;
  state.jobs = appliedJobs;
  renderJobs();
});

// Featured Job Modal Handlers
function openFeaturedJobModal() {
  featuredModal.showModal();
}

openFeaturedBtn.addEventListener("click", openFeaturedJobModal);
if (footerPostJob) footerPostJob.addEventListener("click", (e) => {
  e.preventDefault();
  openFeaturedJobModal();
});
closeFeaturedBtn.addEventListener("click", () => featuredModal.close());
cancelFeaturedBtn.addEventListener("click", () => featuredModal.close());

featuredForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const formData = new FormData(featuredForm);
  const data = {
    company: formData.get("company"),
    title: formData.get("title"),
    location: formData.get("location"),
    apply_url: formData.get("apply_url"),
    description: formData.get("description"),
    contact_email: formData.get("contact_email"),
    tags: (formData.get("tags") || "").split(",").map(t => t.trim()).filter(Boolean)
  };
  
  const submitBtn = document.getElementById("submit-featured-btn");
  submitBtn.textContent = "Submitting...";
  submitBtn.disabled = true;
  
  try {
    const res = await fetch("/api/featured/submit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data)
    });
    const result = await res.json();
    
    if (res.ok) {
      alert("🎉 Your job has been submitted! An invoice and verification link have been sent to your email. Once confirmed, it will be pinned and broadcasted to Telegram.");
      featuredForm.reset();
      featuredModal.close();
      loadStats();
      fetchJobs();
    } else {
      alert("Error: " + (result.error || "Failed to submit job"));
    }
  } catch (err) {
    alert("Connection error submitting job: " + err);
  } finally {
    submitBtn.textContent = "Submit & Review ($49)";
    submitBtn.disabled = false;
  }
});

// Market Segment Tab Switching (India vs Global vs All vs Saved)
marketTabs.forEach(tab => {
  tab.addEventListener("click", () => {
    marketTabs.forEach(t => t.classList.remove("active"));
    tab.classList.add("active");
    state.activeMarket = tab.dataset.market;
    
    // Reset city filter
    state.activeCity = "";
    cityChips.forEach(c => c.classList.remove("active"));
    const defaultCityChip = document.querySelector('.city-chip[data-city=""]');
    if (defaultCityChip) defaultCityChip.classList.add("active");
    
    // Show city chips only when India is active
    if (state.activeMarket === "india") {
      cityChipsContainer.style.display = "flex";
    } else {
      cityChipsContainer.style.display = "none";
    }
    
    fetchJobs();
  });
});

// City Filter Chips
cityChips.forEach(chip => {
  chip.addEventListener("click", () => {
    cityChips.forEach(c => c.classList.remove("active"));
    chip.classList.add("active");
    state.activeCity = chip.dataset.city;
    fetchJobs();
  });
});

// Search Debounce
let searchTimeout = null;
searchInput.addEventListener("input", (e) => {
  clearTimeout(searchTimeout);
  state.query = e.target.value.trim();
  searchTimeout = setTimeout(() => {
    fetchJobs();
  }, 250);
});

// Tag Pills
tagPills.forEach(pill => {
  pill.addEventListener("click", () => {
    tagPills.forEach(p => p.classList.remove("active"));
    pill.classList.add("active");
    state.activeTag = pill.dataset.tag;
    fetchJobs();
  });
});

// Remote Toggle
remoteCheckbox.addEventListener("change", (e) => {
  state.remoteOnly = e.target.checked;
  fetchJobs();
});

// Reset Filters
resetFiltersBtn.addEventListener("click", () => {
  state.query = "";
  state.activeTag = "";
  state.activeCity = "";
  state.remoteOnly = false;
  state.activeMarket = "india";
  searchInput.value = "";
  remoteCheckbox.checked = false;
  
  marketTabs.forEach(t => t.classList.toggle("active", t.dataset.market === "india"));
  cityChipsContainer.style.display = "flex";
  cityChips.forEach(c => c.classList.remove("active"));
  const defaultCityChip = document.querySelector('.city-chip[data-city=""]');
  if (defaultCityChip) defaultCityChip.classList.add("active");
  
  tagPills.forEach(p => p.classList.remove("active"));
  if (tagPills[0]) tagPills[0].classList.add("active");
  
  fetchJobs();
});

// Keyboard Shortcut: Cmd/Ctrl + K to focus search
window.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    searchInput.focus();
    searchInput.select();
  }
});

// Initialize on Load
document.addEventListener("DOMContentLoaded", () => {
  updateStorageCounters();
  loadStats();
  fetchJobs();
});