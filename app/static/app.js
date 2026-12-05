/* RoleSignal front-end: plain JS, no build step. */

const state = {
  sessionId: null,
  profile: null,
  matches: [],
  insightsLoaded: false,
  busy: false,
  selected: null,
  tab: "matches",
  user: null,
  filters: { level: "", type: "", sort: "score", text: "", remote: false, saved: false },
  saved: new Set(JSON.parse(localStorage.getItem("rolesignal_saved") || "[]")),
};

const $ = (id) => document.getElementById(id);

const LEVELS = [
  ["intern", /\b(intern|internship|trainee|apprentice|fresher|graduate trainee|werkstudent)\b/i],
  ["junior", /\b(junior|jr|entry|graduate)\b/i],
  ["lead", /\b(lead|principal|staff|head|director|chief|vp|manager|architect)\b/i],
  ["senior", /\b(senior|sr)\b/i],
  ["mid", /\b(mid|intermediate|ii|iii)\b/i],
];

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[ch]);
}

// Roadmap resources come from the LLM and can be malformed ("https://", a bare
// path). Parsing them with new URL() must not be able to throw and freeze the
// whole panel: on a bad URL, fall back to showing the raw string.
function safeHostname(urlString) {
  try {
    return new URL(urlString).hostname || urlString;
  } catch {
    return urlString;
  }
}

function ago(iso) {
  if (!iso) return "date unknown";
  const posted = new Date(iso);
  if (Number.isNaN(posted.getTime())) return "date unknown";
  const minutes = Math.max(0, Math.round((Date.now() - posted.getTime()) / 60000));
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  return days === 1 ? "1 day ago" : `${days} days ago`;
}

function levelOf(job) {
  const raw = String(job.seniority || "").toLowerCase();
  for (const [name, pattern] of LEVELS) {
    if (raw && pattern.test(raw)) return name;
  }
  const title = String(job.title || "").toLowerCase();
  for (const [name, pattern] of LEVELS) {
    if (pattern.test(title)) return name;
  }
  return "";
}

function prettyType(value) {
  return String(value || "")
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function initials(name) {
  const parts = String(name || "").trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "G";
  return (parts[0][0] + (parts[1]?.[0] || "")).toUpperCase();
}

function toast(message, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  $("toasts").appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transform = "translateY(8px)";
    setTimeout(() => el.remove(), 260);
  }, 2600);
}

/* ------------------------------------------------------------------ session */

const params = new URLSearchParams(location.search);
const asGuest = params.get("guest") === "1";
if (asGuest) sessionStorage.setItem("rolesignal_guest", "1");

async function loadUser() {
  try {
    const response = await fetch("/api/auth/me");
    const data = await response.json();
    state.user = data.user || null;
  } catch {
    state.user = null;
  }
  renderAccount();
  return state.user;
}

function renderAccount() {
  const user = state.user;
  $("avatar").textContent = user ? initials(user.name || user.email) : "G";
  $("accountName").textContent = user ? (user.name || "").split(" ")[0] || "Account" : "Guest";
  $("amName").textContent = user ? user.name || "Account" : "Guest session";
  $("amMail").textContent = user ? user.email : "Exploring without an account";
  $("amSignin").hidden = Boolean(user);
  $("amSignup").hidden = Boolean(user);
  $("signoutBtn").hidden = !user;
}

function wireAccount() {
  const button = $("accountBtn");
  const menu = $("accountMenu");
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    const open = menu.hidden;
    menu.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
  });
  document.addEventListener("click", () => {
    menu.hidden = true;
    button.setAttribute("aria-expanded", "false");
  });
  menu.addEventListener("click", (event) => event.stopPropagation());

  $("signoutBtn").addEventListener("click", async () => {
    try {
      await fetch("/api/auth/signout", { method: "POST" });
    } finally {
      sessionStorage.removeItem("rolesignal_guest");
      location.href = "/signin";
    }
  });
}

/* -------------------------------------------------------------------- boot */

async function boot() {
  const signedIn = await loadUser();
  if (!signedIn && !asGuest && sessionStorage.getItem("rolesignal_guest") !== "1") {
    location.replace("/signin");
    return;
  }

  try {
    const health = await (await fetch("/api/meta")).json();
    const chips = [];
    chips.push(
      health.model.enabled
        ? `<span class="chip-dot" title="LLM parsing enabled: ${esc(health.model.name)}"><i></i>${esc(health.model.label || health.model.name)}</span>`
        : `<span class="chip-dot demo" title="No OPENAI_API_KEY: heuristic parser"><i></i>heuristic parser</span>`
    );
    // /api/meta reports the feeds a search actually uses: when Apify is on,
    // LinkedIn + Naukri AND the keyless public boards all merge into one board.
    const feeds = (health.feeds || []).filter((feed) => feed !== "local-feed");
    if (health.apify.enabled && feeds.length > 2) {
      chips.push(
        `<span class="chip-dot" title="Apify (LinkedIn + Naukri) merged with the keyless public boards"><i></i>${feeds.length} live sources · Apify + public boards</span>`
      );
      $("statSources").textContent = String(feeds.length);
    } else if (health.apify.enabled) {
      chips.push(`<span class="chip-dot"><i></i>Apify · LinkedIn + Naukri</span>`);
      $("statSources").textContent = "2";
    } else if (feeds.length) {
      chips.push(`<span class="chip-dot"><i></i>live · ${feeds.map(esc).join(" + ")}</span>`);
      $("statSources").textContent = String(feeds.length);
    } else {
      chips.push(`<span class="chip-dot demo"><i></i>demo feed (offline)</span>`);
      $("statSources").textContent = "0";
    }
    $("status").innerHTML = chips.join("");
    const parser = health.model.label || health.model.name;
    $("dropnote").textContent = feeds.length
      ? `Parsed with PyMuPDF + ${parser}; matched against live ${feeds.join(", ")} postings.`
      : `Parsed with PyMuPDF + ${parser}; matched against the bundled demo feed.`;
  } catch {
    $("status").innerHTML = `<span class="chip-dot off"><i></i>backend unreachable</span>`;
  } finally {
    renderPreview(null);
    $("veil").classList.add("hide");
  }
}

/* ------------------------------------------------------------------ upload */

function setDropstate(text, kind = "") {
  const el = $("dropstate");
  el.className = `dropstate ${kind}`;
  el.innerHTML = text;
}

async function uploadFile(file) {
  if (!file || state.busy) return;
  state.busy = true;
  $("dropzone").classList.remove("compact");
  setDropstate(`<span class="spinner"></span>Parsing ${esc(file.name)}…`, "busy");

  const body = new FormData();
  body.append("file", file);

  try {
    const response = await fetch("/api/resume", { method: "POST", body });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Upload failed");

    state.sessionId = data.session_id;
    state.profile = data.profile;
    state.matches = [];
    state.selected = null;
    state.insightsLoaded = false;

    $("dropzone").classList.add("compact");
    setDropstate(`${esc(data.filename)} · ${data.pages}p · ${esc(data.parser)}`, "ok");
    renderProfile(data.profile, data.parser, data.notice);
    resetPanels();
    renderPreview(null);

    $("query").value = data.profile.headline || "";
    $("location").value = data.profile.location || "";
    $("searchBtn").disabled = false;
    $("resultsTitle").textContent = "Profile ready";
    $("resultsSub").textContent = "Press “Find matches” to rank live postings against this resume.";
    $("matches").innerHTML = `
      <div class="placeholder">
        <span class="ph-art"><i></i><i></i><i></i></span>
        <h3>Resume parsed — ${esc(data.profile.skills.length)} skills found</h3>
        <p>Search a role above. Matching is scoped to your level (${esc(data.profile.seniority || "unknown")}), so the board only shows postings you can realistically land.</p>
      </div>`;
    toast("Resume parsed.", "ok");
  } catch (err) {
    setDropstate(esc(err.message), "err");
    toast(err.message);
  } finally {
    state.busy = false;
    $("file").value = "";
  }
}

function renderProfile(profile, parser, notice) {
  $("profileCard").hidden = false;
  $("pInitials").textContent = initials(profile.name);
  $("pName").textContent = profile.name || "Candidate";
  $("pHeadline").textContent = profile.headline || "—";
  $("parserBadge").textContent = parser;

  const meta = [
    profile.location,
    profile.years_experience ? `${profile.years_experience} yrs exp` : null,
    profile.seniority || null,
  ].filter(Boolean);
  $("pMeta").textContent = meta.join(" · ");

  $("pSummary").textContent = notice
    ? `${profile.summary || ""} (${notice})`.trim()
    : profile.summary || "";

  const skills = profile.skills || [];
  const shown = skills.slice(0, 14).map((s) => `<span class="chip">${esc(s)}</span>`);
  if (skills.length > 14) shown.push(`<span class="chip more">+${skills.length - 14}</span>`);
  $("pSkills").innerHTML = shown.join("") || `<span class="chip more">no skills detected</span>`;

  $("pRoles").innerHTML = (profile.roles || [])
    .slice(0, 3)
    .map((role) => {
      const detail = [role.company, role.period].filter(Boolean).join(" · ");
      return `<li>${esc(role.title)}${detail ? ` <span>— ${esc(detail)}</span>` : ""}</li>`;
    })
    .join("");
}

function resetPanels() {
  $("gapBody").hidden = true;
  $("gapBody").innerHTML = "";
  $("gapEmpty").hidden = false;
  $("roadmapBody").hidden = true;
  $("roadmapBody").innerHTML = "";
  $("roadmapEmpty").hidden = false;
  $("reports").innerHTML = "";
  $("countMatches").textContent = "0";
}

/* ------------------------------------------------------------------ search */

async function runSearch() {
  if (!state.sessionId) {
    toast("Upload a resume first.");
    $("dropzone").scrollIntoView({ behavior: "smooth", block: "center" });
    return;
  }

  const button = $("searchBtn");
  button.disabled = true;
  button.textContent = "Searching…";

  // A live scrape is slow (LinkedIn + Naukri in parallel, ~30-90s). Show a running
  // clock so a long search never looks frozen.
  const startedAt = Date.now();
  $("matches").innerHTML = `
    <div class="placeholder">
      <span class="ph-art"><i></i><i></i><i></i></span>
      <h3><span class="spinner"></span>Fetching live postings <span id="searchClock" class="clock">0s</span></h3>
      <p>Scraping LinkedIn and Naukri, then scoring each posting against your resume. This usually takes 30–90 seconds.</p>
    </div>`;
  const clock = setInterval(() => {
    const el = $("searchClock");
    if (!el) return;
    el.textContent = `${Math.round((Date.now() - startedAt) / 1000)}s`;
  }, 500);

  try {
    const response = await fetch("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: state.sessionId,
        query: $("query").value.trim(),
        location: $("location").value.trim(),
      }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Search failed");

    state.matches = data.matches;
    state.insightsLoaded = false;
    state.selected = data.matches[0] || null;
    resetPanels();
    renderReports(data);
    renderCards(data);
    renderPreview(state.selected);
    switchTab("matches");
    $("statMatches").textContent = String(data.count);
    $("statLive").textContent = String(data.live_count);
  } catch (err) {
    $("matches").innerHTML = `<div class="error-box">${esc(err.message)}</div>`;
    toast(err.message);
  } finally {
    clearInterval(clock);
    button.disabled = false;
    button.textContent = "Find matches";
  }
}

function renderReports(data) {
  const chips = [];
  for (const report of data.reports || []) {
    const cls =
      report.status === "ok" ? "chip-dot" : report.status === "fallback" ? "chip-dot demo" : "chip-dot off";
    const label =
      report.status === "ok"
        ? `${report.source} · ${report.count}`
        : report.status === "fallback"
          ? `fallback · ${report.count}`
          : report.status === "disabled"
            ? `${report.source} off`
            : `${report.source} error`;
    chips.push(`<span class="${cls}" title="${esc(report.detail)}"><i></i>${esc(label)}</span>`);
  }
  chips.push(`<span class="chip-dot off"><i></i>${data.elapsed_ms} ms</span>`);
  $("reports").innerHTML = chips.join("");
}

/* ------------------------------------------------------------------- cards */

function filteredMatches() {
  const f = state.filters;
  let list = state.matches.slice();

  if (f.remote) list = list.filter((m) => m.job.remote);
  if (f.level) list = list.filter((m) => levelOf(m.job) === f.level);
  if (f.type) {
    list = list.filter((m) => String(m.job.employment_type || "").toLowerCase().includes(f.type));
  }
  if (f.saved) list = list.filter((m) => state.saved.has(m.job.id));
  if (f.text.trim()) {
    const needle = f.text.trim().toLowerCase();
    list = list.filter((m) =>
      `${m.job.title} ${m.job.company} ${(m.job.skills || []).join(" ")}`.toLowerCase().includes(needle)
    );
  }
  if (f.sort === "newest") {
    list.sort((a, b) => (Date.parse(b.job.posted_at) || 0) - (Date.parse(a.job.posted_at) || 0));
  } else if (f.sort === "company") {
    list.sort((a, b) => String(a.job.company).localeCompare(String(b.job.company)));
  }
  return list;
}

function badgeFor(score) {
  if (score >= 72) return `<span class="fitbadge top">Top match</span>`;
  if (score >= 52) return `<span class="fitbadge good">Good match</span>`;
  return `<span class="fitbadge fair">Fair match</span>`;
}

function ringClass(score) {
  if (score >= 72) return "high";
  if (score < 45) return "low";
  return "";
}

function cardHtml(match, index = 0) {
  const job = match.job;
  const score = Math.round(match.score);
  const saved = state.saved.has(job.id);
  const logo = initials(job.company || "?").slice(0, 1);

  const meta = [
    `<span class="logo">${esc(logo)}</span>`,
    `<span>${esc(job.company || "Company hidden")}</span>`,
    job.location
      ? `<span class="sep">·</span><span>${esc(job.location)}${job.remote ? " · remote" : ""}</span>`
      : "",
    job.salary ? `<span class="sep">·</span><span class="salary">${esc(job.salary)}</span>` : "",
    job.employment_type ? `<span class="sep">·</span><span>${esc(prettyType(job.employment_type))}</span>` : "",
  ].join("");

  const chips = [
    ...match.matched_skills.slice(0, 6).map((s) => `<span class="chip hit">${esc(s)}</span>`),
    ...match.missing_skills.slice(0, 4).map((s) => `<span class="chip miss">${esc(s)}</span>`),
    ...match.extra_skills.slice(0, 2).map((s) => `<span class="chip">+${esc(s)}</span>`),
  ].join("");

  // Bundled postings have no stable public URL, so they link to a live search.
  const isSearch = job.url_kind === "search";
  const apply = /^https?:\/\//i.test(job.url || "")
    ? `<a class="btn-apply${isSearch ? " search" : ""}" href="${esc(job.url)}" target="_blank" rel="noreferrer noopener">${isSearch ? "Live results ↗" : "Apply now ↗"}</a>`
    : "";

  return `
    <article class="jobcard${state.selected && state.selected.job.id === job.id ? " selected" : ""}" data-id="${esc(job.id)}" tabindex="0" style="animation-delay:${Math.min(index * 28, 280)}ms">
      <button class="save" type="button" aria-pressed="${saved}" aria-label="Save job" title="Save job" data-save="${esc(job.id)}">
        <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M5 3h10a1 1 0 011 1v13l-6-4-6 4V4a1 1 0 011-1z" fill="${saved ? "currentColor" : "none"}" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>
      </button>
      <div class="ring ${ringClass(score)}" style="--p:${score}"><span>${score}</span></div>
      <div class="jobbody">
        <div class="jobtop">
          <h3>${esc(job.title)}</h3>
          ${badgeFor(score)}
        </div>
        <div class="jobmeta">${meta}<span class="sep">·</span><span class="tag ${job.live ? "live" : ""}">${esc(job.source)}</span></div>
        <p class="jobwhy">${esc((match.reasons || [])[0] || "Scored on skills, level and recency.")}</p>
        <div class="chips">${chips}</div>
        <div class="jobactions">
          ${apply}
          <button class="btn-soft" type="button" data-open="${esc(job.id)}">Match report</button>
          <span class="jobpost">${esc(ago(job.posted_at))}</span>
        </div>
      </div>
    </article>`;
}

function renderCards(data) {
  const list = filteredMatches();
  const total = state.matches.length;
  const query = (data && data.query) || $("query").value.trim() || "your profile";

  $("countMatches").textContent = String(list.length);
  $("resultsTitle").textContent = list.length
    ? `${list.length} ${list.length === 1 ? "match" : "matches"} for ${query}`
    : "No matches in this view";
  $("resultsSub").textContent = total
    ? `Ranked from ${total} postings, filtered by level${state.filters.level ? ` (${state.filters.level})` : ""}.`
    : data
      ? `The scrapers returned no postings for “${query}”${data.location ? ` in ${data.location}` : ""}. Try a shorter role title or leave the location empty.`
      : "Upload a resume, then search for the role you want.";

  if (!list.length) {
    $("matches").innerHTML = `
      <div class="placeholder">
        <span class="ph-art alt"><i></i><i></i><i></i></span>
        <h3>Nothing passes these filters</h3>
        <p>Try a wider level, clear the keyword filter, or search a related role title.</p>
      </div>`;
    return;
  }

  $("matches").innerHTML = list.map((match, index) => cardHtml(match, index)).join("");
}

function renderPreview(match) {
  const box = $("previewInner");
  if (!match) {
    box.innerHTML = `
      <div class="pv-empty">
        <span class="ph-art"><i></i><i></i><i></i></span>
        <h3>Select a posting</h3>
        <p>Open any card to see the full description, the skills that already match and the exact gaps before you apply.</p>
        <div class="pv-hint">Save roles with the bookmark button — they stay on this device and can be filtered from the rail.</div>
      </div>`;
    return;
  }

  const job = match.job;
  const score = Math.round(match.score);
  const saved = state.saved.has(job.id);
  const isSearch = job.url_kind === "search";

  const metaChips = [
    job.location ? `${job.location}${job.remote ? " · remote" : ""}` : null,
    prettyType(job.employment_type),
    job.salary,
    job.source,
    ago(job.posted_at),
  ]
    .filter(Boolean)
    .map((value) => `<span>${esc(value)}</span>`)
    .join("");

  const matched = match.matched_skills.length
    ? match.matched_skills.map((s) => `<span class="chip hit">${esc(s)}</span>`).join("")
    : `<span class="chip more">none detected</span>`;
  const missing = match.missing_skills.length
    ? match.missing_skills.map((s) => `<span class="chip miss">${esc(s)}</span>`).join("")
    : `<span class="chip hit">nothing critical</span>`;
  const reasons = (match.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("");

  const apply = /^https?:\/\//i.test(job.url || "")
    ? `<a class="btn-primary" href="${esc(job.url)}" target="_blank" rel="noreferrer noopener">${isSearch ? "Live results ↗" : "Apply now ↗"}</a>`
    : `<span class="btn-primary" style="opacity:.5;cursor:default">No link</span>`;

  box.innerHTML = `
    <button class="pv-close" type="button" data-close aria-label="Close details">✕</button>
    <div class="pv-top">
      <span class="pv-logo">${esc(initials(job.company || "?").slice(0, 1))}</span>
      <div>
        <h3>${esc(job.title)}</h3>
        <p>${esc(job.company || "Company hidden")}</p>
      </div>
    </div>
    <div class="pv-score">
      <div class="ring big ${ringClass(score)}" style="--p:${score}"><span>${score}</span></div>
      <div>
        <b>${score >= 72 ? "Top match" : score >= 52 ? "Good match" : "Fair match"}</b>
        <p>${match.matched_skills.length} matching skills${match.missing_skills.length ? ` · ${match.missing_skills.length} gaps` : " · no gaps"}</p>
      </div>
    </div>
    <div class="pv-meta">${metaChips}</div>
    ${job.description ? `<p class="pv-desc">${esc(job.description)}</p>` : ""}
    <div class="pv-block"><h4>You already match</h4><div class="chips">${matched}</div></div>
    <div class="pv-block"><h4>Still missing</h4><div class="chips">${missing}</div></div>
    <div class="pv-block"><h4>Why it ranks here</h4><ul class="reasons">${reasons}</ul></div>
    <div class="pv-actions">
      ${apply}
      <button class="btn-soft" type="button" data-save="${esc(job.id)}">${saved ? "Saved" : "Save"}</button>
    </div>`;
}

function selectJob(id) {
  const match = state.matches.find((m) => m.job.id === id);
  if (!match) return;
  state.selected = match;
  document.querySelectorAll(".jobcard").forEach((card) => {
    card.classList.toggle("selected", card.dataset.id === id);
  });
  renderPreview(match);
  if (window.matchMedia("(max-width: 1200px)").matches) {
    $("preview").classList.add("open");
    $("previewBackdrop").classList.add("open");
  }
}

function closePreview() {
  $("preview").classList.remove("open");
  $("previewBackdrop").classList.remove("open");
}

function toggleSave(id) {
  if (state.saved.has(id)) state.saved.delete(id);
  else state.saved.add(id);
  localStorage.setItem("rolesignal_saved", JSON.stringify([...state.saved]));
  document.querySelectorAll(`[data-save="${CSS.escape(id)}"]`).forEach((button) => {
    if (button.classList.contains("save")) {
      button.setAttribute("aria-pressed", String(state.saved.has(id)));
      button.querySelector("path")?.setAttribute("fill", state.saved.has(id) ? "currentColor" : "none");
    } else {
      button.textContent = state.saved.has(id) ? "Saved" : "Save";
    }
  });
  toast(state.saved.has(id) ? "Saved to this device." : "Removed from saved.", "ok");
  if (state.filters.saved) renderCards();
}

async function withFilters(apply) {
  apply();
  if (state.matches.length) {
    renderCards();
    switchTab("matches");
  }
}

/* ---------------------------------------------------------------- insights */

async function loadInsights() {
  if (!state.sessionId || state.insightsLoaded) return;
  state.insightsLoaded = true;

  $("gapEmpty").hidden = false;
  $("gapEmpty").innerHTML = `<span class="spinner"></span> Comparing your profile with the ranked postings…`;
  $("roadmapEmpty").hidden = false;
  $("roadmapEmpty").innerHTML = `<span class="spinner"></span> Sequencing the missing skills into a plan…`;

  try {
    const response = await fetch("/api/insights", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: state.sessionId,
        target_role: $("query").value.trim(),
        horizon_weeks: 12,
      }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Insight generation failed");

    renderGap(data.gap);
    renderRoadmap(data.roadmap);
  } catch (err) {
    state.insightsLoaded = false;
    const box = `<div class="error-box">${esc(err.message)}</div>`;
    $("gapEmpty").innerHTML = box;
    $("roadmapEmpty").innerHTML = box;
  }
}

function renderGap(gap) {
  $("gapEmpty").hidden = true;
  const body = $("gapBody");
  body.hidden = false;

  const strengths = (gap.strengths || [])
    .map((s) => `<span class="chip hit">${esc(s)}</span>`)
    .join("");

  const rows = (gap.gaps || [])
    .map(
      (item) => `
        <div class="gaprow">
          <div class="gapskill"><i class="pri ${esc(item.priority)}"></i>${esc(item.skill)}</div>
          <div>
            <div class="why">${esc(item.why)}</div>
            <div class="how">${esc(item.how_to_close)}</div>
          </div>
        </div>`
    )
    .join("");

  body.innerHTML = `
    <div class="insight-head">
      <div class="readiness"><b>${Math.round(gap.readiness)}</b><small>readiness</small></div>
      <div>
        <h3>${esc(gap.target_role)}</h3>
        <p>${esc(gap.summary)}</p>
        <div class="meter"><i style="width:${Math.max(3, Math.min(100, gap.readiness))}%"></i></div>
        <div class="chips">${strengths}</div>
      </div>
    </div>
    <div class="section-title">Gaps to close · ${esc(gap.generated_by)}</div>
    ${rows || `<div class="placeholder"><h3>No gaps found</h3><p>Your profile already covers the required skills in these postings.</p></div>`}`;
}

function renderRoadmap(roadmap) {
  $("roadmapEmpty").hidden = true;
  const body = $("roadmapBody");
  body.hidden = false;

  const phases = (roadmap.phases || [])
    .map((phase) => {
      const outcomes = (phase.outcomes || []).map((o) => `<li>${esc(o)}</li>`).join("");
      const resources = (phase.resources || [])
        .map((r) =>
          /^https?:\/\//i.test(String(r))
            ? `<a href="${esc(r)}" target="_blank" rel="noreferrer noopener">${esc(safeHostname(String(r)))}</a>`
            : `<span class="chip">${esc(r)}</span>`
        )
        .join("");
      return `
        <div class="phase">
          <div class="window">${esc(phase.window)}</div>
          <h3>${esc(phase.focus)}</h3>
          <ul>${outcomes}</ul>
          ${resources ? `<div class="res">${resources}</div>` : ""}
        </div>`;
    })
    .join("");

  const milestones = (roadmap.milestones || []).map((m) => `<span class="chip">${esc(m)}</span>`).join("");

  body.innerHTML = `
    <div class="insight-head">
      <div class="readiness"><b>${roadmap.horizon_weeks}</b><small>weeks</small></div>
      <div>
        <h3>${esc(roadmap.target_role)}</h3>
        <p>${roadmap.phases.length} phases, generated by ${esc(roadmap.generated_by)}.</p>
      </div>
    </div>
    <div class="section-title">Plan</div>
    <div class="timeline">${phases}</div>
    ${milestones ? `<div class="section-title">Milestones</div><div class="chips">${milestones}</div>` : ""}
    ${roadmap.portfolio_project ? `<div class="project"><strong>Portfolio project.</strong> ${esc(roadmap.portfolio_project)}</div>` : ""}`;
}

/* -------------------------------------------------------------------- tabs */

function switchTab(name) {
  state.tab = name;
  document.querySelectorAll(".seg, .navtab").forEach((tab) => {
    tab.classList.toggle("active", tab.dataset.tab === name);
  });
  ["matches", "gap", "roadmap"].forEach((key) => {
    $(`panel-${key}`).hidden = key !== name;
  });
  if (name !== "matches" && state.sessionId) loadInsights();
}

/* -------------------------------------------------------------------- tilt */

function attachTilt(el, max) {
  if (!el || window.matchMedia("(pointer: coarse)").matches) return;
  el.addEventListener("pointermove", (event) => {
    const rect = el.getBoundingClientRect();
    const px = (event.clientX - rect.left) / rect.width - 0.5;
    const py = (event.clientY - rect.top) / rect.height - 0.5;
    el.style.transform = `perspective(1200px) rotateY(${(px * max).toFixed(2)}deg) rotateX(${(-py * max).toFixed(2)}deg)`;
  });
  el.addEventListener("pointerleave", () => {
    el.style.transform = "";
  });
}

/* -------------------------------------------------------------------- wire */

document.querySelectorAll(".seg, .navtab").forEach((tab) => {
  tab.addEventListener("click", () => switchTab(tab.dataset.tab));
});

$("browse").addEventListener("click", () => $("file").click());
$("file").addEventListener("change", (event) => uploadFile(event.target.files[0]));
$("searchForm").addEventListener("submit", (event) => {
  event.preventDefault();
  runSearch();
});

document.querySelectorAll("#presets button").forEach((preset) => {
  preset.addEventListener("click", () => {
    $("query").value = preset.dataset.q;
    if (state.sessionId) runSearch();
    else toast("Upload a resume first.");
  });
});

const dropzone = $("dropzone");
["dragenter", "dragover"].forEach((type) =>
  dropzone.addEventListener(type, (event) => {
    event.preventDefault();
    dropzone.classList.add("drag");
  })
);
["dragleave", "drop"].forEach((type) =>
  dropzone.addEventListener(type, (event) => {
    event.preventDefault();
    dropzone.classList.remove("drag");
  })
);
dropzone.addEventListener("drop", (event) => uploadFile(event.dataTransfer.files[0]));

$("matches").addEventListener("click", (event) => {
  const saveButton = event.target.closest("[data-save]");
  if (saveButton) {
    event.stopPropagation();
    toggleSave(saveButton.dataset.save);
    return;
  }
  const open = event.target.closest("[data-open]");
  if (open) {
    event.stopPropagation();
    selectJob(open.dataset.open);
    return;
  }
  if (event.target.closest("a")) return;
  const card = event.target.closest(".jobcard");
  if (card) selectJob(card.dataset.id);
});

$("matches").addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  const card = event.target.closest(".jobcard");
  if (card) selectJob(card.dataset.id);
});

$("previewInner").addEventListener("click", (event) => {
  if (event.target.closest("[data-close]")) {
    closePreview();
    return;
  }
  const saveButton = event.target.closest("[data-save]");
  if (saveButton) toggleSave(saveButton.dataset.save);
});

$("previewBackdrop").addEventListener("click", closePreview);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closePreview();
});

$("fLevel").addEventListener("change", () => withFilters(() => (state.filters.level = $("fLevel").value)));
$("fType").addEventListener("change", () => withFilters(() => (state.filters.type = $("fType").value)));
$("fSort").addEventListener("change", () => withFilters(() => (state.filters.sort = $("fSort").value)));
$("fRemote").addEventListener("change", () => withFilters(() => (state.filters.remote = $("fRemote").checked)));
$("fSaved").addEventListener("change", () => withFilters(() => (state.filters.saved = $("fSaved").checked)));
$("fText").addEventListener("input", () => {
  state.filters.text = $("fText").value;
  if (state.matches.length) renderCards();
});

$("resetFilters").addEventListener("click", () => {
  state.filters = { level: "", type: "", sort: "score", text: "", remote: false, saved: false };
  $("fLevel").value = "";
  $("fType").value = "";
  $("fSort").value = "score";
  $("fRemote").checked = false;
  $("fSaved").checked = false;
  $("fText").value = "";
  if (state.matches.length) renderCards();
});

attachTilt(document.querySelector(".hero"), 3);
wireAccount();

// Landing-page search hands over role/location so the board opens pre-filled.
if (!$("query").value) $("query").value = params.get("role") || "";
if (!$("location").value) $("location").value = params.get("location") || "";

boot();
