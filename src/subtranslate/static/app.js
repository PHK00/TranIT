/* subtranslate workbench frontend controller */

const state = {
  view: "translate",
  health: null,
  config: null,
  shows: [],
  activeSeries: "",
  activeProfile: null,
  activeGlossary: { entries: [], relationships: [] },
  glossaryTab: "entries",
  rulesDraft: [],

  // Subtitle + Job state
  loadedSubtitle: null, // { filename, content, path, format, cue_count, detected_show, detected_slug, cues }
  selectedCueIndex: null,
  cueFilter: "all",
  cueSearch: "",
  activeJob: null,
  jobCues: [],
  eventSource: null,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

/* ---------- API Helper ---------- */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (body && body.detail) detail = body.detail;
    } catch {
      // ignore non-JSON body
    }
    throw new Error(detail);
  }
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) return res.json();
  return res.text();
}

let toastTimer = null;
function notify(message, isError = false) {
  const el = $("#toast");
  el.textContent = message;
  el.classList.toggle("is-error", isError);
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.hidden = true;
  }, 3600);
}

function fmtInt(n) {
  return new Intl.NumberFormat("en-US").format(Math.round(Number(n) || 0));
}

function fmtUsd(n) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
  return `$${Number(n).toFixed(4)}`;
}

function fmtDurationMs(ms) {
  const totalSec = Math.max(0, Math.floor((ms || 0) / 1000));
  const h = String(Math.floor(totalSec / 3600)).padStart(2, "0");
  const m = String(Math.floor((totalSec % 3600) / 60)).padStart(2, "0");
  const s = String(totalSec % 60).padStart(2, "0");
  return `${h}:${m}:${s}`;
}

function splitTiming(timing) {
  const parts = String(timing || "").split("-->");
  return [
    (parts[0] || "").trim(),
    (parts[1] || "").trim().split(/\s+/)[0] || "",
  ];
}

function escapeHtml(text) {
  return String(text ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function setSegmented(containerSel, value) {
  const box = $(containerSel);
  if (!box) return;
  box.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.value === value);
  });
}

function getSegmented(containerSel) {
  const active = $(`${containerSel} .seg-btn.is-active`);
  return active ? active.dataset.value : "transliterate";
}

/* ---------- View Navigation ---------- */
const VIEW_META = {
  translate: {
    title: "Translate",
    context: "Spotting sheet and episode runner",
  },
  glossary: {
    title: "Glossary and pronouns",
    context: "Locked names, places, and pair speech rules",
  },
  rules: {
    title: "Show rules",
    context: "Persistent naming style and custom instructions",
  },
  usage: {
    title: "Usage and cost",
    context: "Measured tokens, prompt cache rate, and run history",
  },
  settings: {
    title: "Provider and setup",
    context: "Endpoint, API key pool, storage, and legacy import",
  },
};

function updateTopbarActions() {
  const primary = $("#topbar-primary-btn");
  const secondary = $("#topbar-secondary-btn");
  primary.hidden = true;
  secondary.hidden = true;
  primary.onclick = null;
  secondary.onclick = null;

  if (state.view === "glossary") {
    secondary.hidden = false;
    secondary.textContent = "Export sheet";
    secondary.onclick = exportGlossarySheet;

    primary.hidden = false;
    primary.textContent = state.glossaryTab === "entries" ? "Add entity" : "Add relationship";
    primary.onclick = () => {
      if (!state.activeSeries) {
        notify("Select or create a series first", true);
        return;
      }
      if (state.glossaryTab === "entries") openGlossaryEntryModal(null);
      else openRelationshipModal(null);
    };
  } else if (state.view === "rules") {
    primary.hidden = false;
    primary.textContent = "Save show rules";
    primary.onclick = saveShowRules;
  } else if (state.view === "usage") {
    secondary.hidden = false;
    secondary.textContent = "Refresh";
    secondary.onclick = loadUsage;
  } else if (state.view === "settings") {
    primary.hidden = false;
    primary.textContent = "Save settings";
    primary.onclick = saveProviderSettings;
  }
}

function switchView(viewName) {
  if (!VIEW_META[viewName]) return;
  state.view = viewName;
  $$(".view").forEach((el) => el.classList.toggle("is-active", el.id === `view-${viewName}`));
  $$(".nav-item").forEach((btn) => btn.classList.toggle("is-active", btn.dataset.view === viewName));
  $("#topbar-title").textContent = VIEW_META[viewName].title;
  $("#topbar-context").textContent = state.activeProfile && (viewName === "glossary" || viewName === "rules")
    ? `${state.activeProfile.display_name} — ${VIEW_META[viewName].context}`
    : VIEW_META[viewName].context;
  updateTopbarActions();
  $("#sidebar").classList.remove("is-open");

  if (viewName === "usage") loadUsage();
  if (viewName === "settings") loadConfig();
  if (viewName === "glossary" || viewName === "rules") {
    if (state.activeSeries) loadShowDetail(state.activeSeries);
  }
}

/* ---------- Bootstrap & Global State ---------- */
async function bootstrap() {
  try {
    const [health, config, showsData] = await Promise.all([
      api("/api/health"),
      api("/api/config"),
      api("/api/shows"),
    ]);
    state.health = health;
    state.config = config;
    state.shows = showsData.shows || [];

    $("#sidebar-version").textContent = `v${health.version}`;
    const modeMap = { portable: "Portable", installed: "Installed", workspace: "Local" };
    $("#sidebar-runtime-mode").textContent = modeMap[health.mode] || "Local";

    renderConfigUI();
    renderStoragePaths();
    renderShowSelector();

    if (state.shows.length > 0) {
      await selectShow(state.shows[0].series_name);
    }
    await loadRecentJobs();
  } catch (err) {
    notify(err.message, true);
  }
}

async function refreshShows(selectSlug = null) {
  const data = await api("/api/shows");
  state.shows = data.shows || [];
  renderShowSelector();
  if (selectSlug && state.shows.some((s) => s.series_name === selectSlug)) {
    await selectShow(selectSlug);
  } else if (!state.activeSeries && state.shows.length > 0) {
    await selectShow(state.shows[0].series_name);
  }
}

function renderShowSelector() {
  const sel = $("#active-show-select");
  sel.innerHTML = "";
  if (state.shows.length === 0) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "No series yet";
    sel.appendChild(opt);
    return;
  }
  state.shows.forEach((show) => {
    const opt = document.createElement("option");
    opt.value = show.series_name;
    opt.textContent = show.display_name || show.series_name;
    if (show.series_name === state.activeSeries) opt.selected = true;
    sel.appendChild(opt);
  });
}

async function selectShow(seriesSlug) {
  state.activeSeries = seriesSlug || "";
  $("#active-show-select").value = state.activeSeries;
  if (!state.activeSeries) {
    state.activeProfile = null;
    state.activeGlossary = { entries: [], relationships: [] };
    $("#nav-glossary-count").textContent = "0";
    $("#nav-rules-count").textContent = "0";
    renderGlossaryTables();
    renderShowRulesForm();
    return;
  }
  await loadShowDetail(state.activeSeries);
}

async function loadShowDetail(seriesSlug) {
  const data = await api(`/api/shows/${encodeURIComponent(seriesSlug)}`);
  state.activeProfile = data.profile;
  state.activeGlossary = data.glossary || { entries: [], relationships: [] };
  state.rulesDraft = [...(data.profile.custom_instructions || [])];

  $("#nav-glossary-count").textContent = String(state.activeGlossary.entries.length);
  $("#nav-rules-count").textContent = String(state.rulesDraft.length);

  // Sync run defaults softly if user hasn't loaded a different filename
  if (!$("#run-series-input").value.trim() || state.shows.some((s) => s.series_name === $("#run-series-input").value.trim() || s.display_name === $("#run-series-input").value.trim())) {
    $("#run-series-input").value = data.profile.display_name || data.profile.series_name;
  }
  if (data.profile.target_language) $("#run-target-lang").value = data.profile.target_language;
  if (data.profile.source_language) $("#run-source-lang").value = data.profile.source_language;
  setSegmented("#run-name-style", data.profile.name_style || "transliterate");

  renderGlossaryTables();
  renderShowRulesForm();

  if (state.view === "glossary" || state.view === "rules") {
    $("#topbar-context").textContent = `${data.profile.display_name} — ${VIEW_META[state.view].context}`;
  }
}

/* ---------- Translate & Spotting Sheet ---------- */
async function handleSubtitleFile(file) {
  if (!file) return;
  try {
    const content = await file.text();
    const inspected = await api("/api/subtitles/inspect", {
      method: "POST",
      body: JSON.stringify({ filename: file.name, content }),
    });
    applyInspectedSubtitle({ ...inspected, content, path: null });
  } catch (err) {
    notify(err.message, true);
  }
}

async function handleSubtitlePath(filePath) {
  if (!filePath) return;
  try {
    const inspected = await api("/api/subtitles/inspect", {
      method: "POST",
      body: JSON.stringify({ path: filePath }),
    });
    applyInspectedSubtitle({ ...inspected, content: null, path: filePath });
  } catch (err) {
    notify(err.message, true);
  }
}

function applyInspectedSubtitle(info) {
  state.loadedSubtitle = info;
  state.activeJob = null;
  state.jobCues = info.cues.map((c) => ({
    ...c,
    translation: "",
    speaker: "",
    listener: "",
    quality_flags: [],
  }));
  state.selectedCueIndex = null;

  $("#dropzone-title").textContent = info.filename;
  $("#dropzone-meta").textContent = `${fmtInt(info.cue_count)} cues · ${fmtDurationMs(info.duration_ms)} · ${info.format.toUpperCase()} · ${info.detected_episode}`;
  $("#run-series-input").value = info.detected_show || "";
  if (info.inferred_source_lang) {
    $("#run-source-lang").value = info.inferred_source_lang;
  }

  // Auto-match existing show vault if present
  const existing = state.shows.find(
    (s) => s.series_name.toLowerCase() === String(info.detected_slug || "").toLowerCase()
  );
  if (existing) {
    selectShow(existing.series_name);
  }

  $("#job-strip").hidden = true;
  renderSpottingSheet();
}

function updateMediaContextSummary() {
  const sec = $("#secondary-path-input").value.trim();
  const vid = $("#video-path-input").value.trim();
  const mode = $("#video-mode-select").value;
  const bits = [];
  if (sec) bits.push("Secondary SRT");
  if (vid && mode !== "off") bits.push(mode === "storyboard" ? "Storyboard vision" : "Keyframes");
  $("#media-context-summary").textContent = bits.length ? bits.join(" + ") : "Text only";
}

async function startJob(pass0Only = false) {
  if (!state.loadedSubtitle) {
    notify("Load an SRT, VTT, or ASS subtitle file first", true);
    return;
  }
  if (!state.config || !state.config.configured) {
    notify("Configure your provider URL, model, and API key first", true);
    switchView("settings");
    return;
  }

  const limitRaw = $("#run-limit-input").value.trim();
  const limit = limitRaw ? Math.max(1, parseInt(limitRaw, 10)) : null;

  const payload = {
    subtitle_filename: state.loadedSubtitle.filename,
    subtitle_content: state.loadedSubtitle.content,
    subtitle_path: state.loadedSubtitle.path,
    secondary_path: $("#secondary-path-input").value.trim() || null,
    video_path: $("#video-path-input").value.trim() || null,
    video_mode: $("#video-mode-select").value,
    storyboard_tiles: parseInt($("#storyboard-tiles-input").value, 10) || 6,
    series: $("#run-series-input").value.trim() || null,
    target_language: $("#run-target-lang").value.trim() || "Burmese",
    source_language: $("#run-source-lang").value.trim(),
    name_style: getSegmented("#run-name-style"),
    limit,
    pass0_only: pass0Only,
    run_pass0: $("#opt-pass0").checked,
    run_repair: $("#opt-repair").checked,
    track_speakers: $("#opt-speakers").checked,
    force: $("#opt-force").checked,
  };

  try {
    setRunButtonsBusy(true);
    const data = await api("/api/jobs", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    attachJob(data.job);
  } catch (err) {
    setRunButtonsBusy(false);
    notify(err.message, true);
  }
}

function setRunButtonsBusy(busy) {
  $("#btn-start-translate").disabled = busy;
  $("#btn-pass0-only").disabled = busy;
  const dot = $("#sidebar-status-dot");
  dot.classList.toggle("is-active", busy);
  $("#sidebar-live-status").title = busy ? "Translating episode" : "Engine idle";
}

function attachJob(job) {
  state.activeJob = job;
  renderJobStrip(job);
  if (state.eventSource) {
    state.eventSource.close();
    state.eventSource = null;
  }

  const es = new EventSource(`/api/jobs/${encodeURIComponent(job.job_id)}/events`);
  state.eventSource = es;

  es.onmessage = async (event) => {
    const snap = JSON.parse(event.data);
    const prevTranslated = state.activeJob ? state.activeJob.translated_count : -1;
    state.activeJob = snap;
    renderJobStrip(snap);

    if (snap.translated_count !== prevTranslated || snap.status === "completed") {
      await fetchJobCues(snap.job_id);
    }

    if (["completed", "failed", "cancelled"].includes(snap.status)) {
      es.close();
      state.eventSource = null;
      setRunButtonsBusy(false);
      if (snap.status === "completed") {
        await refreshShows(snap.series_slug);
        notify(snap.pass0_only ? "Glossary locked" : "Episode translation complete");
      } else if (snap.status === "failed") {
        notify(snap.error || "Translation failed", true);
      } else {
        notify("Translation cancelled");
      }
    }
  };

  es.onerror = () => {
    es.close();
    state.eventSource = null;
    setRunButtonsBusy(false);
  };
}

async function loadRecentJobs() {
  const data = await api("/api/jobs");
  const list = data.jobs || [];
  if (list.length > 0 && !state.loadedSubtitle) {
    const latest = list[0];
    state.activeJob = latest;
    if (latest.series_slug && state.shows.some((s) => s.series_name === latest.series_slug)) {
      await selectShow(latest.series_slug);
    }
    renderJobStrip(latest);
    await fetchJobCues(latest.job_id);
    $("#dropzone-title").textContent = latest.subtitle_name;
    $("#dropzone-meta").textContent = `${fmtInt(latest.total_cues)} cues · ${latest.display_name} · ${latest.episode_label}`;
  }
}

async function fetchJobCues(jobId) {
  try {
    const data = await api(`/api/jobs/${encodeURIComponent(jobId)}/cues`);
    state.jobCues = data.cues || [];
    renderSpottingSheet();
  } catch {
    // ignore transient poll errors
  }
}

function renderJobStrip(job) {
  const strip = $("#job-strip");
  strip.hidden = false;

  const dot = $("#job-status-dot");
  dot.className = "status-dot";
  if (job.status === "running" || job.status === "queued") dot.classList.add("is-active");
  else if (job.status === "completed") dot.classList.add("is-ok");
  else if (job.status === "failed") dot.classList.add("is-err");

  $("#job-phase-text").textContent = job.phase || job.status;
  $("#job-progress-meta").textContent = `${fmtInt(job.done_cues)} / ${fmtInt(job.total_cues)} cues`;

  const ratio = job.total_cues > 0 ? Math.min(1, Math.max(0, job.done_cues / job.total_cues)) : 0;
  $("#job-progress-fill").style.transform = `scaleX(${job.status === "completed" ? 1 : ratio})`;

  const bits = [];
  if (job.elapsed_seconds !== null && job.elapsed_seconds !== undefined) {
    bits.push(`${job.elapsed_seconds.toFixed(1)}s`);
  }
  if (job.report && job.report.usage) {
    const u = job.report.usage;
    bits.push(`${fmtInt(u.calls)} calls`);
    bits.push(`${fmtInt(u.total_tokens)} tokens`);
    if (u.estimated_cost_usd !== undefined) bits.push(fmtUsd(u.estimated_cost_usd));
  }
  $("#job-telemetry-meta").textContent = bits.join(" · ");

  const running = job.status === "running" || job.status === "queued";
  $("#btn-cancel-job").hidden = !running;

  const doneOk = job.status === "completed";
  $("#job-export-group").hidden = !doneOk;
  if (doneOk) {
    const hasAss = (job.outputs || []).some((p) => p.toLowerCase().endsWith(".ass"));
    $("#btn-dl-ass").hidden = !hasAss;
    const hasSrt = (job.outputs || []).some((p) => p.toLowerCase().endsWith(".srt"));
    const hasVtt = (job.outputs || []).some((p) => p.toLowerCase().endsWith(".vtt"));
    $('[data-download="srt"]').hidden = !hasSrt;
    $('[data-download="vtt"]').hidden = !hasVtt;
  }

  const errEl = $("#job-error-text");
  if (job.error && job.status === "failed") {
    errEl.textContent = job.error;
    errEl.hidden = false;
  } else {
    errEl.hidden = true;
  }
}

function renderSpottingSheet() {
  const tbody = $("#spotting-tbody");
  const all = state.jobCues || [];
  const translatedTotal = all.filter((c) => c.translation).length;
  $("#spotting-count").textContent = all.length
    ? `${fmtInt(translatedTotal)} / ${fmtInt(all.length)} translated`
    : "0 cues";

  if (all.length === 0) {
    tbody.innerHTML = `
      <tr class="empty-row">
        <td colspan="5">
          <div class="spotting-empty">
            <div class="spotting-empty-title">No subtitle loaded</div>
            <div class="spotting-empty-copy">Drop an SRT, VTT, or ASS file above to inspect timecodes, lock character names and pronouns, and edit translated lines in place</div>
          </div>
        </td>
      </tr>`;
    return;
  }

  const q = state.cueSearch.trim().toLowerCase();
  const filtered = all.filter((c) => {
    if (state.cueFilter === "translated" && !c.translation) return false;
    if (state.cueFilter === "repaired" && !(c.quality_flags || []).some((f) => f.includes("repair") || f.includes("normalized"))) return false;
    if (state.cueFilter === "edited" && !(c.quality_flags || []).includes("manual_edit")) return false;
    if (q) {
      const hay = `${c.index} ${c.timing} ${c.source} ${c.translation} ${c.speaker} ${c.listener}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (filtered.length === 0) {
    tbody.innerHTML = `
      <tr class="empty-row">
        <td colspan="5">
          <div class="spotting-empty">
            <div class="spotting-empty-title">No matching cues</div>
            <div class="spotting-empty-copy">Clear the filter or search term to view all cues</div>
          </div>
        </td>
      </tr>`;
    return;
  }

  // Render up to 600 rows smoothly
  const visible = filtered.slice(0, 600);
  tbody.innerHTML = visible.map((cue) => {
    const [tcStart, tcEnd] = splitTiming(cue.timing);
    const pair = cue.speaker
      ? `${escapeHtml(cue.speaker)}${cue.listener ? ` → ${escapeHtml(cue.listener)}` : ""}`
      : "";
    const flagLabels = {
      consistency_repaired: "repaired",
      glossary_normalized: "normalized",
      manual_edit: "edited",
    };
    const flagsHtml = (cue.quality_flags || []).map((f) => {
      const cls = f === "consistency_repaired" ? "is-accent" : f === "manual_edit" ? "is-positive" : "";
      const label = flagLabels[f] || f.replaceAll("_", " ");
      return `<span class="quiet-tag ${cls}">${escapeHtml(label)}</span>`;
    }).join("");
    const sel = cue.index === state.selectedCueIndex ? " is-selected" : "";
    return `
      <tr class="cue-row${sel}" data-cue-index="${cue.index}" tabindex="0">
        <td class="col-num">${cue.index}</td>
        <td class="col-tc">
          <div class="smpte-gutter">
            <span class="smpte-start">${escapeHtml(tcStart)}</span>
            <span class="smpte-end">${escapeHtml(tcEnd)}</span>
          </div>
        </td>
        <td class="col-src">${escapeHtml(cue.source)}</td>
        <td class="col-tgt">${cue.translation ? escapeHtml(cue.translation) : '<span class="tgt-placeholder">Pending</span>'}</td>
        <td class="col-spk">
          ${pair ? `<div class="pair-label">${pair}</div>` : ""}
          ${flagsHtml ? `<div class="flag-list">${flagsHtml}</div>` : ""}
        </td>
      </tr>`;
  }).join("");
}

function openCueEditModal(cueIndex) {
  const cue = state.jobCues.find((c) => c.index === cueIndex);
  if (!cue || !state.activeJob) return;
  state.selectedCueIndex = cueIndex;
  renderSpottingSheet();

  openModal({
    title: `Edit cue #${cue.index}`,
    submitLabel: "Save line",
    bodyHtml: `
      <div class="field">
        <label class="field-label">Timecode</label>
        <div class="mono-meta">${escapeHtml(cue.timing)}</div>
      </div>
      <div class="field">
        <label class="field-label">Source dialogue</label>
        <div class="rule-row"><span class="rule-text">${escapeHtml(cue.source)}</span></div>
      </div>
      <div class="field">
        <label class="field-label" for="m-cue-translation">Translated line</label>
        <textarea id="m-cue-translation" class="input textarea" rows="3" required>${escapeHtml(cue.translation)}</textarea>
      </div>
      <div class="field-row-2">
        <div class="field">
          <label class="field-label" for="m-cue-speaker">Speaker</label>
          <input type="text" id="m-cue-speaker" class="input" value="${escapeHtml(cue.speaker)}">
        </div>
        <div class="field">
          <label class="field-label" for="m-cue-listener">Listener</label>
          <input type="text" id="m-cue-listener" class="input" value="${escapeHtml(cue.listener)}">
        </div>
      </div>
    `,
    onSubmit: async () => {
      const translation = $("#m-cue-translation").value.trim();
      const speaker = $("#m-cue-speaker").value.trim();
      const listener = $("#m-cue-listener").value.trim();
      await api(`/api/jobs/${encodeURIComponent(state.activeJob.job_id)}/cues/${cue.index}`, {
        method: "PUT",
        body: JSON.stringify({ translation, speaker, listener }),
      });
      await fetchJobCues(state.activeJob.job_id);
      notify(`Updated cue #${cue.index}`);
    },
  });
}

/* ---------- Glossary & Relationships ---------- */
function renderGlossaryTables() {
  const entries = state.activeGlossary.entries || [];
  const rels = state.activeGlossary.relationships || [];
  $("#tab-entries-count").textContent = String(entries.length);
  $("#tab-rels-count").textContent = String(rels.length);

  const q = ($("#glossary-search-input").value || "").trim().toLowerCase();
  const cat = $("#glossary-category-filter").value;

  const filteredEntries = entries.filter((e) => {
    if (cat !== "all" && e.category !== cat) return false;
    if (q) {
      const hay = `${e.canonical} ${e.target} ${(e.aliases || []).join(" ")} ${(e.never_use || []).join(" ")} ${e.notes || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const eBody = $("#glossary-entries-tbody");
  if (!state.activeSeries) {
    eBody.innerHTML = `<tr class="empty-row"><td colspan="6"><div class="spotting-empty"><div class="spotting-empty-title">No series selected</div><div class="spotting-empty-copy">Create a series in the sidebar or run Pass 0 on an episode to lock names automatically</div></div></td></tr>`;
  } else if (filteredEntries.length === 0) {
    eBody.innerHTML = `<tr class="empty-row"><td colspan="6"><div class="spotting-empty"><div class="spotting-empty-title">No glossary entries yet</div><div class="spotting-empty-copy">Entries locked during Pass 0 or added manually appear here across every episode</div></div></td></tr>`;
  } else {
    eBody.innerHTML = filteredEntries.map((e) => {
      const pron = [e.gender, e.self_pronoun, e.polite_particle].filter(Boolean).join(" · ");
      const aliases = (e.aliases || []).map((a) => `<span class="quiet-tag">${escapeHtml(a)}</span>`).join(" ");
      const blocked = (e.never_use || []).map((b) => `<span class="quiet-tag is-negative">${escapeHtml(b)}</span>`).join(" ");
      return `
        <tr>
          <td>
            <div>${escapeHtml(e.canonical)}</div>
            ${e.notes ? `<div class="meta-label">${escapeHtml(e.notes)}</div>` : ""}
          </td>
          <td><strong>${escapeHtml(e.target)}</strong></td>
          <td><span class="quiet-tag">${escapeHtml(e.category)}</span></td>
          <td class="mono-meta">${pron ? escapeHtml(pron) : "—"}</td>
          <td><div class="flag-list">${aliases}${blocked}</div></td>
          <td class="col-actions">
            <div class="row-actions">
              <button type="button" class="text-btn" data-edit-entry="${escapeHtml(e.canonical)}">Edit</button>
              <button type="button" class="text-btn is-danger" data-del-entry="${escapeHtml(e.canonical)}">Remove</button>
            </div>
          </td>
        </tr>`;
    }).join("");
  }

  const filteredRels = rels.filter((r) => {
    if (!q) return true;
    const hay = `${r.source} ${r.target} ${r.relation} ${r.speaker_pronoun || ""} ${r.listener_address || ""}`.toLowerCase();
    return hay.includes(q);
  });

  const rBody = $("#glossary-rels-tbody");
  if (!state.activeSeries || filteredRels.length === 0) {
    rBody.innerHTML = `<tr class="empty-row"><td colspan="7"><div class="spotting-empty"><div class="spotting-empty-title">No locked relationships</div><div class="spotting-empty-copy">Pair pronouns and address rules prevent drift between polite and casual speech across episodes</div></div></td></tr>`;
  } else {
    rBody.innerHTML = filteredRels.map((r) => {
      const policy = r.forbid_informal
        ? '<span class="quiet-tag is-accent">Forbid informal</span>'
        : '<span class="quiet-tag">Casual allowed</span>';
      return `
        <tr>
          <td>${escapeHtml(r.source)} → ${escapeHtml(r.target)}</td>
          <td>${escapeHtml(r.relation)}</td>
          <td><span class="quiet-tag">${escapeHtml(r.authority || "Unknown")}</span></td>
          <td>${escapeHtml(r.speaker_pronoun || "—")}</td>
          <td>${escapeHtml(r.listener_address || "—")}</td>
          <td>
            <div class="flag-list">
              ${r.polite_particle ? `<span class="quiet-tag">${escapeHtml(r.polite_particle)}</span>` : ""}
              ${policy}
            </div>
          </td>
          <td class="col-actions">
            <div class="row-actions">
              <button type="button" class="text-btn" data-edit-rel-src="${escapeHtml(r.source)}" data-edit-rel-tgt="${escapeHtml(r.target)}">Edit</button>
              <button type="button" class="text-btn is-danger" data-del-rel-src="${escapeHtml(r.source)}" data-del-rel-tgt="${escapeHtml(r.target)}">Remove</button>
            </div>
          </td>
        </tr>`;
    }).join("");
  }
}

function openGlossaryEntryModal(entry) {
  const isEdit = Boolean(entry);
  openModal({
    title: isEdit ? `Edit ${entry.canonical}` : "Add glossary entity",
    submitLabel: isEdit ? "Save changes" : "Lock entity",
    bodyHtml: `
      <div class="field-row-2">
        <div class="field">
          <label class="field-label" for="m-canonical">Canonical source name</label>
          <input type="text" id="m-canonical" class="input" value="${escapeHtml(entry?.canonical || "")}" required>
        </div>
        <div class="field">
          <label class="field-label" for="m-target">Locked target spelling</label>
          <input type="text" id="m-target" class="input" value="${escapeHtml(entry?.target || "")}" required>
        </div>
      </div>
      <div class="field-row-2">
        <div class="field">
          <label class="field-label" for="m-category">Category</label>
          <select id="m-category" class="input">
            ${["character", "place", "faction", "title", "term"].map((c) => `<option value="${c}" ${entry?.category === c ? "selected" : ""}>${c[0].toUpperCase() + c.slice(1)}</option>`).join("")}
          </select>
        </div>
        <div class="field">
          <label class="field-label" for="m-gender">Gender (characters)</label>
          <select id="m-gender" class="input">
            <option value="">Unspecified</option>
            <option value="male" ${entry?.gender === "male" ? "selected" : ""}>Male</option>
            <option value="female" ${entry?.gender === "female" ? "selected" : ""}>Female</option>
            <option value="unknown" ${entry?.gender === "unknown" ? "selected" : ""}>Unknown</option>
          </select>
        </div>
      </div>
      <div class="field-row-2">
        <div class="field">
          <label class="field-label" for="m-self">Default self-pronoun</label>
          <input type="text" id="m-self" class="input" value="${escapeHtml(entry?.self_pronoun || "")}" placeholder="e.g. ကျွန်တော်, ผม, 僕">
        </div>
        <div class="field">
          <label class="field-label" for="m-particle">Polite particle</label>
          <input type="text" id="m-particle" class="input" value="${escapeHtml(entry?.polite_particle || "")}" placeholder="e.g. ဗျာ, ครับ, ค่ะ">
        </div>
      </div>
      <div class="field">
        <label class="field-label" for="m-aliases">Source aliases (comma separated)</label>
        <input type="text" id="m-aliases" class="input" value="${escapeHtml((entry?.aliases || []).join(", "))}">
      </div>
      <div class="field">
        <label class="field-label" for="m-never">Blocked spellings (never use, comma separated)</label>
        <input type="text" id="m-never" class="input" value="${escapeHtml((entry?.never_use || []).join(", "))}">
      </div>
      <div class="field">
        <label class="field-label" for="m-notes">Role note</label>
        <input type="text" id="m-notes" class="input" value="${escapeHtml(entry?.notes || "")}">
      </div>
    `,
    onSubmit: async () => {
      const splitList = (v) => v.split(",").map((s) => s.trim()).filter(Boolean);
      const res = await api(`/api/shows/${encodeURIComponent(state.activeSeries)}/glossary/entry`, {
        method: "PUT",
        body: JSON.stringify({
          original_canonical: entry?.canonical || null,
          canonical: $("#m-canonical").value.trim(),
          target: $("#m-target").value.trim(),
          category: $("#m-category").value,
          gender: $("#m-gender").value,
          self_pronoun: $("#m-self").value.trim(),
          polite_particle: $("#m-particle").value.trim(),
          aliases: splitList($("#m-aliases").value),
          never_use: splitList($("#m-never").value),
          notes: $("#m-notes").value.trim(),
          locked: true,
        }),
      });
      state.activeGlossary = res.glossary;
      $("#nav-glossary-count").textContent = String(state.activeGlossary.entries.length);
      renderGlossaryTables();
      notify("Glossary entry saved");
    },
  });
}

function openRelationshipModal(rel) {
  const isEdit = Boolean(rel);
  openModal({
    title: isEdit ? `${rel.source} → ${rel.target}` : "Add relationship and pair pronouns",
    submitLabel: isEdit ? "Save relationship" : "Lock relationship",
    bodyHtml: `
      <div class="field-row-2">
        <div class="field">
          <label class="field-label" for="r-source">Speaker</label>
          <input type="text" id="r-source" class="input" value="${escapeHtml(rel?.source || "")}" required>
        </div>
        <div class="field">
          <label class="field-label" for="r-target">Listener</label>
          <input type="text" id="r-target" class="input" value="${escapeHtml(rel?.target || "")}" required>
        </div>
      </div>
      <div class="field-row-2">
        <div class="field">
          <label class="field-label" for="r-relation">Relation</label>
          <input type="text" id="r-relation" class="input" value="${escapeHtml(rel?.relation || "")}" placeholder="younger brother, subordinate, colleague" required>
        </div>
        <div class="field">
          <label class="field-label" for="r-auth">Speaker authority</label>
          <select id="r-auth" class="input">
            ${["Superior", "Subordinate", "Equal", "Unknown"].map((a) => `<option value="${a}" ${(rel?.authority || "Unknown") === a ? "selected" : ""}>${a}</option>`).join("")}
          </select>
        </div>
      </div>
      <div class="field-row-3">
        <div class="field">
          <label class="field-label" for="r-self">Self pronoun</label>
          <input type="text" id="r-self" class="input" value="${escapeHtml(rel?.speaker_pronoun || "")}">
        </div>
        <div class="field">
          <label class="field-label" for="r-address">Listener address</label>
          <input type="text" id="r-address" class="input" value="${escapeHtml(rel?.listener_address || "")}">
        </div>
        <div class="field">
          <label class="field-label" for="r-particle">Polite particle</label>
          <input type="text" id="r-particle" class="input" value="${escapeHtml(rel?.polite_particle || "")}">
        </div>
      </div>
      <div class="field">
        <label class="field-label" for="r-forbid-list">Forbidden pronouns for this pair (optional, comma separated)</label>
        <input type="text" id="r-forbid-list" class="input" value="${escapeHtml((rel?.forbidden_pronouns || []).join(", "))}">
      </div>
      <label class="check-item">
        <input type="checkbox" id="r-forbid-informal" ${rel ? (rel.forbid_informal ? "checked" : "") : ""}>
        <span>Forbid informal pronouns when speaker addresses listener</span>
      </label>
    `,
    onSubmit: async () => {
      const splitList = (v) => v.split(",").map((s) => s.trim()).filter(Boolean);
      const res = await api(`/api/shows/${encodeURIComponent(state.activeSeries)}/glossary/relationship`, {
        method: "PUT",
        body: JSON.stringify({
          original_source: rel?.source || null,
          original_target: rel?.target || null,
          source: $("#r-source").value.trim(),
          target: $("#r-target").value.trim(),
          relation: $("#r-relation").value.trim(),
          authority: $("#r-auth").value,
          speaker_pronoun: $("#r-self").value.trim(),
          listener_address: $("#r-address").value.trim(),
          polite_particle: $("#r-particle").value.trim(),
          forbid_informal: $("#r-forbid-informal").checked,
          forbidden_pronouns: splitList($("#r-forbid-list").value),
          locked: true,
        }),
      });
      state.activeGlossary = res.glossary;
      renderGlossaryTables();
      notify("Relationship saved");
    },
  });
}

function exportGlossarySheet() {
  if (!state.activeSeries) {
    notify("Select a series first", true);
    return;
  }
  window.location.href = `/api/shows/${encodeURIComponent(state.activeSeries)}/glossary/export`;
}

/* ---------- Show Rules ---------- */
function renderShowRulesForm() {
  const p = state.activeProfile;
  $("#prof-display-name").value = p?.display_name || "";
  $("#prof-era").value = p?.era_setting || "";
  $("#prof-source-lang").value = p?.source_language || "";
  $("#prof-target-lang").value = p?.target_language || "Burmese";
  $("#prof-tone").value = p?.tone_style || "";
  $("#prof-synopsis").value = p?.synopsis || "";
  $("#prof-strip-burmese").checked = p ? Boolean(p.burmese_strip_punctuation) : true;
  setSegmented("#prof-name-style", p?.name_style || "transliterate");
  renderRulesList();
}

function renderRulesList() {
  const box = $("#rules-list");
  if (state.rulesDraft.length === 0) {
    box.innerHTML = `<div class="rule-row"><span class="meta-label">No custom instructions added yet</span></div>`;
    return;
  }
  box.innerHTML = state.rulesDraft.map((rule, idx) => `
    <div class="rule-row">
      <span class="rule-text">${escapeHtml(rule)}</span>
      <button type="button" class="text-btn is-danger" data-remove-rule="${idx}">Remove</button>
    </div>
  `).join("");
}

async function saveShowRules() {
  if (!state.activeSeries) {
    notify("Select or create a series first", true);
    return;
  }
  try {
    const res = await api(`/api/shows/${encodeURIComponent(state.activeSeries)}/profile`, {
      method: "PUT",
      body: JSON.stringify({
        display_name: $("#prof-display-name").value.trim(),
        era_setting: $("#prof-era").value.trim(),
        source_language: $("#prof-source-lang").value.trim(),
        target_language: $("#prof-target-lang").value.trim() || "Burmese",
        name_style: getSegmented("#prof-name-style"),
        tone_style: $("#prof-tone").value.trim(),
        synopsis: $("#prof-synopsis").value.trim(),
        burmese_strip_punctuation: $("#prof-strip-burmese").checked,
        custom_instructions: state.rulesDraft,
      }),
    });
    state.activeProfile = res.profile;
    $("#nav-rules-count").textContent = String(state.rulesDraft.length);
    await refreshShows(state.activeSeries);
    notify("Show rules saved");
  } catch (err) {
    notify(err.message, true);
  }
}

function openNewShowModal() {
  openModal({
    title: "New series",
    submitLabel: "Create series",
    bodyHtml: `
      <div class="field">
        <label class="field-label" for="ns-name">Series title</label>
        <input type="text" id="ns-name" class="input" placeholder="e.g. Sword and Silence" required>
      </div>
      <div class="field-row-2">
        <div class="field">
          <label class="field-label" for="ns-src">Source language code</label>
          <input type="text" id="ns-src" class="input mono-input" placeholder="ko, ja, zh, th, en">
        </div>
        <div class="field">
          <label class="field-label" for="ns-tgt">Target language</label>
          <input type="text" id="ns-tgt" class="input" list="lang-datalist" value="Burmese">
        </div>
      </div>
      <div class="field">
        <label class="field-label" for="ns-style">Proper-noun naming style</label>
        <select id="ns-style" class="input">
          <option value="transliterate">Transliterate to target script</option>
          <option value="english">Keep English names</option>
          <option value="keep_original">Keep original script</option>
          <option value="custom">Custom</option>
        </select>
      </div>
    `,
    onSubmit: async () => {
      const title = $("#ns-name").value.trim();
      const res = await api("/api/shows", {
        method: "POST",
        body: JSON.stringify({
          series_name: title,
          display_name: title,
          source_language: $("#ns-src").value.trim(),
          target_language: $("#ns-tgt").value.trim() || "Burmese",
          name_style: $("#ns-style").value,
        }),
      });
      await refreshShows(res.profile.series_name);
      notify(`Created series ${res.profile.display_name}`);
    },
  });
}

/* ---------- Usage & Cost Chart ---------- */
async function loadUsage() {
  try {
    const data = await api("/api/usage");
    const t = data.totals || {};

    $("#stat-calls").textContent = fmtInt(t.calls);
    $("#stat-calls-sub").textContent = `${fmtInt(t.pass0_calls)} Pass 0, ${fmtInt(t.worker_calls)} worker, ${fmtInt(t.repair_calls)} repair`;

    $("#stat-tokens").textContent = fmtInt(t.total_tokens);
    $("#stat-tokens-sub").textContent = `${fmtInt(t.prompt_tokens)} input, ${fmtInt(t.completion_tokens)} output`;

    const hitPct = ((t.cache_hit_rate || 0) * 100).toFixed(1);
    $("#stat-cache-hit").textContent = `${hitPct}%`;
    $("#stat-cache-sub").textContent = `${fmtInt(t.cached_tokens)} cached input tokens`;

    if (t.estimated_cost_usd !== null && t.estimated_cost_usd !== undefined) {
      $("#stat-cost").textContent = fmtUsd(t.estimated_cost_usd);
      $("#stat-cost-sub").textContent = t.estimated_savings_usd > 0
        ? `Saved ${fmtUsd(t.estimated_savings_usd)} vs uncached`
        : "Measured from configured rates";
    } else {
      $("#stat-cost").textContent = "—";
      $("#stat-cost-sub").textContent = "Set pricing in Provider and setup";
    }

    renderUsageChart(data.daily || []);
    renderModelShares(data.models || []);
    renderRecentCalls(data.recent_calls || []);
  } catch (err) {
    notify(err.message, true);
  }
}

function renderUsageChart(daily) {
  const box = $("#usage-chart-container");
  if (!daily.length) {
    box.innerHTML = `<div class="spotting-empty"><div class="spotting-empty-title">No usage recorded yet</div><div class="spotting-empty-copy">Token volume and prompt cache savings appear here after your first translation run</div></div>`;
    return;
  }

  const w = 680;
  const h = 264;
  const padL = 56;
  const padR = 16;
  const padT = 16;
  const padB = 36;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const maxTotal = Math.max(
    1,
    ...daily.map((d) => (d.prompt_tokens || 0) + (d.completion_tokens || 0))
  );

  const gridLines = [0, 0.25, 0.5, 0.75, 1].map((frac) => {
    const y = padT + plotH * (1 - frac);
    const val = Math.round(maxTotal * frac);
    const label = val >= 1000 ? `${(val / 1000).toFixed(val >= 10000 ? 0 : 1)}k` : String(val);
    return `
      <line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="rgba(237,237,237,0.08)" stroke-width="1"/>
      <text x="${padL - 10}" y="${y + 4}" text-anchor="end" fill="#85858b" font-family="IBM Plex Mono, monospace" font-size="11">${label}</text>
    `;
  }).join("");

  const step = plotW / Math.max(1, daily.length);
  const barW = Math.min(36, Math.max(10, step * 0.56));

  const bars = daily.map((d, idx) => {
    const x = padL + idx * step + (step - barW) / 2;
    const cached = d.cached_tokens || 0;
    const uncached = Math.max(0, (d.prompt_tokens || 0) - cached);
    const output = d.completion_tokens || 0;

    const hCached = (cached / maxTotal) * plotH;
    const hUncached = (uncached / maxTotal) * plotH;
    const hOutput = (output / maxTotal) * plotH;

    let cursorY = padT + plotH;
    const rects = [];
    if (hCached > 0) {
      cursorY -= hCached;
      rects.push(`<rect x="${x}" y="${cursorY}" width="${barW}" height="${hCached}" rx="2" fill="#d99b43"/>`);
    }
    if (hUncached > 0) {
      cursorY -= hUncached;
      rects.push(`<rect x="${x}" y="${cursorY}" width="${barW}" height="${hUncached}" rx="2" fill="#52525b"/>`);
    }
    if (hOutput > 0) {
      cursorY -= hOutput;
      rects.push(`<rect x="${x}" y="${cursorY}" width="${barW}" height="${hOutput}" rx="2" fill="#a1a1a6"/>`);
    }
    const dayShort = (d.day || "").slice(5);
    return `
      <g>
        <title>${d.day}: ${fmtInt(cached)} cached, ${fmtInt(uncached)} uncached, ${fmtInt(output)} output</title>
        ${rects.join("")}
        <text x="${x + barW / 2}" y="${h - 12}" text-anchor="middle" fill="#85858b" font-family="IBM Plex Mono, monospace" font-size="11">${escapeHtml(dayShort)}</text>
      </g>
    `;
  }).join("");

  box.innerHTML = `<svg viewBox="0 0 ${w} ${h}" width="100%" height="100%" role="img" aria-label="Daily token usage chart">${gridLines}${bars}</svg>`;
}

function renderModelShares(models) {
  const box = $("#usage-models-list");
  if (!models.length) {
    box.innerHTML = `<div class="meta-label">No model calls recorded yet</div>`;
    return;
  }
  const grandTotal = Math.max(1, models.reduce((acc, m) => acc + m.prompt_tokens + m.completion_tokens, 0));
  box.innerHTML = models.map((m) => {
    const tot = m.prompt_tokens + m.completion_tokens;
    const pct = Math.max(2, Math.round((tot / grandTotal) * 100));
    return `
      <div class="model-share-item">
        <div class="model-share-head">
          <span class="mono-meta truncate">${escapeHtml(m.model)}</span>
          <span class="mono-meta">${fmtInt(tot)}</span>
        </div>
        <div class="model-bar-track"><div class="model-bar-fill" style="width:${pct}%"></div></div>
        <div class="meta-label">${fmtInt(m.calls)} calls · ${fmtInt(m.cached_tokens)} cached</div>
      </div>`;
  }).join("");
}

function renderRecentCalls(calls) {
  $("#recent-calls-count").textContent = `${fmtInt(calls.length)} recent`;
  const tbody = $("#recent-calls-tbody");
  if (!calls.length) {
    tbody.innerHTML = `<tr class="empty-row"><td colspan="7"><div class="spotting-empty"><div class="spotting-empty-title">No API calls logged</div></div></td></tr>`;
    return;
  }
  tbody.innerHTML = calls.map((c) => `
    <tr>
      <td class="mono-meta">${escapeHtml((c.ts || "").replace("T", " ").replace("Z", ""))}</td>
      <td><span class="quiet-tag">${escapeHtml(c.type || "worker")}</span></td>
      <td class="mono-meta">${escapeHtml(c.model || "")}</td>
      <td class="num-col">${fmtInt(c.prompt_tokens)}</td>
      <td class="num-col">${fmtInt(c.cached_tokens)}</td>
      <td class="num-col">${fmtInt(c.completion_tokens)}</td>
      <td class="num-col">${c.status || 200}</td>
    </tr>
  `).join("");
}

/* ---------- Settings & Migration ---------- */
async function loadConfig() {
  state.config = await api("/api/config");
  renderConfigUI();
}

function renderConfigUI() {
  const c = state.config || {};
  $("#sidebar-model-name").textContent = c.model || "Not configured";
  const dot = $("#nav-provider-dot");
  dot.className = "status-dot";
  dot.classList.add(c.configured ? "is-ok" : "is-muted");

  $("#cfg-base-url").value = c.base_url || "";
  $("#cfg-model").value = c.model || "";
  $("#cfg-pass0-model").value = c.pass0_model || "";
  $("#cfg-api-keys").value = "";
  $("#cfg-in-price").value = c.input_price_per_m ?? "";
  $("#cfg-cached-price").value = c.cached_input_price_per_m ?? "";
  $("#cfg-out-price").value = c.output_price_per_m ?? "";

  const previews = c.key_previews || [];
  $("#cfg-key-previews").textContent = previews.length
    ? `${previews.length} saved key(s): ${previews.join(", ")}`
    : "No API keys configured yet";
}

function renderStoragePaths() {
  if (!state.health) return;
  const rows = [
    { name: "Shows and glossaries", path: state.health.shows_dir },
    { name: "Translated outputs", path: state.health.output_dir },
    { name: "Provider config", path: state.health.config_path },
  ];
  const modeDesc = {
    portable: "Portable mode — data stored beside the executable",
    installed: "Installed mode — user data stored in AppData and Documents",
    workspace: "Workspace mode — data stored in current directory",
  };
  $("#storage-mode-copy").textContent = modeDesc[state.health.mode] || modeDesc.workspace;
  $("#storage-path-list").innerHTML = rows.map((r) => `
    <div class="path-row">
      <div class="path-info">
        <div class="path-name">${escapeHtml(r.name)}</div>
        <div class="path-val" title="${escapeHtml(r.path)}">${escapeHtml(r.path)}</div>
      </div>
      <button type="button" class="btn-secondary btn-sm" data-open-path="${escapeHtml(r.path)}">Open</button>
    </div>
  `).join("");
}

async function saveProviderSettings() {
  const parsePrice = (sel) => {
    const raw = $(sel).value.trim();
    return raw === "" ? null : Number(raw);
  };
  try {
    const res = await api("/api/config", {
      method: "PUT",
      body: JSON.stringify({
        base_url: $("#cfg-base-url").value.trim(),
        model: $("#cfg-model").value.trim(),
        pass0_model: $("#cfg-pass0-model").value.trim(),
        api_keys: $("#cfg-api-keys").value.trim() || null,
        input_price_per_m: parsePrice("#cfg-in-price"),
        cached_input_price_per_m: parsePrice("#cfg-cached-price"),
        output_price_per_m: parsePrice("#cfg-out-price"),
      }),
    });
    state.config = res;
    renderConfigUI();
    notify("Provider settings saved");
  } catch (err) {
    notify(err.message, true);
  }
}

async function pickNativePath(kind) {
  try {
    const res = await api("/api/dialog/pick", {
      method: "POST",
      body: JSON.stringify({ kind }),
    });
    return res.path || null;
  } catch {
    return null;
  }
}

/* ---------- Modal Engine ---------- */
let modalSubmitHandler = null;

function openModal({ title, bodyHtml, submitLabel = "Save", onSubmit }) {
  $("#modal-title").textContent = title;
  $("#modal-form").innerHTML = bodyHtml;
  $("#modal-submit-btn").textContent = submitLabel;
  modalSubmitHandler = onSubmit;
  $("#modal-backdrop").hidden = false;
  const firstInput = $("#modal-form input, #modal-form textarea, #modal-form select");
  if (firstInput) firstInput.focus();
}

function closeModal() {
  $("#modal-backdrop").hidden = true;
  modalSubmitHandler = null;
}

/* ---------- Event Wiring ---------- */
function bindEvents() {
  // Sidebar navigation
  $$(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  $("#btn-toggle-sidebar").addEventListener("click", () => {
    $("#sidebar").classList.toggle("is-open");
  });

  $("#active-show-select").addEventListener("change", (e) => {
    selectShow(e.target.value);
  });

  $("#btn-new-show").addEventListener("click", openNewShowModal);

  $("#btn-open-output-dir").addEventListener("click", async () => {
    if (!state.health?.output_dir) return;
    try {
      await api("/api/open-path", {
        method: "POST",
        body: JSON.stringify({ path: state.health.output_dir }),
      });
    } catch (err) {
      notify(err.message, true);
    }
  });

  // Segmented controls
  $$(".segmented").forEach((group) => {
    group.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      group.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("is-active", b === btn));
    });
  });

  // Subtitle dropzone
  const dz = $("#subtitle-dropzone");
  const fileInput = $("#subtitle-file-input");

  dz.addEventListener("click", (e) => {
    if (e.target.closest("button")) return;
    fileInput.click();
  });

  dz.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInput.click();
    }
  });

  fileInput.addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    if (file) handleSubtitleFile(file);
    fileInput.value = "";
  });

  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("is-dragover");
  });

  dz.addEventListener("dragleave", () => dz.classList.remove("is-dragover"));

  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("is-dragover");
    const file = e.dataTransfer?.files?.[0];
    if (file) handleSubtitleFile(file);
  });

  $("#btn-browse-sub-native").addEventListener("click", async (e) => {
    e.stopPropagation();
    const chosen = await pickNativePath("subtitle");
    if (chosen) await handleSubtitlePath(chosen);
    else fileInput.click();
  });

  // Optional media context toggle
  $("#btn-toggle-media-context").addEventListener("click", () => {
    const panel = $("#media-context-panel");
    const expanded = panel.hidden;
    panel.hidden = !expanded;
    $("#btn-toggle-media-context").setAttribute("aria-expanded", String(expanded));
  });

  $("#secondary-path-input").addEventListener("input", updateMediaContextSummary);
  $("#video-path-input").addEventListener("input", updateMediaContextSummary);
  $("#video-mode-select").addEventListener("change", updateMediaContextSummary);

  $("#btn-pick-secondary").addEventListener("click", async () => {
    const p = await pickNativePath("subtitle");
    if (p) {
      $("#secondary-path-input").value = p;
      updateMediaContextSummary();
    }
  });

  $("#btn-pick-video").addEventListener("click", async () => {
    const p = await pickNativePath("video");
    if (p) {
      $("#video-path-input").value = p;
      updateMediaContextSummary();
    }
  });

  // Run buttons
  $("#btn-start-translate").addEventListener("click", () => startJob(false));
  $("#btn-pass0-only").addEventListener("click", () => startJob(true));
  $("#btn-cancel-job").addEventListener("click", async () => {
    if (!state.activeJob) return;
    await api(`/api/jobs/${encodeURIComponent(state.activeJob.job_id)}/cancel`, { method: "POST" });
  });

  // Downloads
  $("#job-export-group").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-download]");
    if (!btn || !state.activeJob) return;
    window.location.href = `/api/jobs/${encodeURIComponent(state.activeJob.job_id)}/download/${btn.dataset.download}`;
  });

  // Spotting sheet filters & row click
  $("#cue-filter-group").addEventListener("click", (e) => {
    const btn = e.target.closest(".filter-btn");
    if (!btn) return;
    state.cueFilter = btn.dataset.filter;
    $$("#cue-filter-group .filter-btn").forEach((b) => b.classList.toggle("is-active", b === btn));
    renderSpottingSheet();
  });

  $("#cue-search-input").addEventListener("input", (e) => {
    state.cueSearch = e.target.value;
    renderSpottingSheet();
  });

  $("#spotting-tbody").addEventListener("click", (e) => {
    const row = e.target.closest("tr.cue-row");
    if (!row) return;
    const idx = parseInt(row.dataset.cueIndex, 10);
    if (state.activeJob) openCueEditModal(idx);
    else {
      state.selectedCueIndex = idx;
      renderSpottingSheet();
    }
  });

  // Glossary tabs, filters, and CRUD
  $("#glossary-subtabs").addEventListener("click", (e) => {
    const btn = e.target.closest(".subtab");
    if (!btn) return;
    state.glossaryTab = btn.dataset.tab;
    $$("#glossary-subtabs .subtab").forEach((b) => b.classList.toggle("is-active", b === btn));
    $("#glossary-entries-wrap").hidden = state.glossaryTab !== "entries";
    $("#glossary-rels-wrap").hidden = state.glossaryTab !== "relationships";
    $("#glossary-category-filter").hidden = state.glossaryTab !== "entries";
    updateTopbarActions();
  });

  $("#glossary-search-input").addEventListener("input", renderGlossaryTables);
  $("#glossary-category-filter").addEventListener("change", renderGlossaryTables);

  $("#glossary-entries-tbody").addEventListener("click", async (e) => {
    const editBtn = e.target.closest("[data-edit-entry]");
    if (editBtn) {
      const target = editBtn.dataset.editEntry;
      const entry = (state.activeGlossary.entries || []).find((x) => x.canonical === target);
      if (entry) openGlossaryEntryModal(entry);
      return;
    }
    const delBtn = e.target.closest("[data-del-entry]");
    if (delBtn) {
      const canonical = delBtn.dataset.delEntry;
      const res = await api(
        `/api/shows/${encodeURIComponent(state.activeSeries)}/glossary/entry/${encodeURIComponent(canonical)}`,
        { method: "DELETE" }
      );
      state.activeGlossary = res.glossary;
      $("#nav-glossary-count").textContent = String(state.activeGlossary.entries.length);
      renderGlossaryTables();
      notify(`Removed ${canonical}`);
    }
  });

  $("#glossary-rels-tbody").addEventListener("click", async (e) => {
    const editBtn = e.target.closest("[data-edit-rel-src]");
    if (editBtn) {
      const src = editBtn.dataset.editRelSrc;
      const tgt = editBtn.dataset.editRelTgt;
      const rel = (state.activeGlossary.relationships || []).find((r) => r.source === src && r.target === tgt);
      if (rel) openRelationshipModal(rel);
      return;
    }
    const delBtn = e.target.closest("[data-del-rel-src]");
    if (delBtn) {
      const src = delBtn.dataset.delRelSrc;
      const tgt = delBtn.dataset.delRelTgt;
      const res = await api(
        `/api/shows/${encodeURIComponent(state.activeSeries)}/glossary/relationship?source=${encodeURIComponent(src)}&target=${encodeURIComponent(tgt)}`,
        { method: "DELETE" }
      );
      state.activeGlossary = res.glossary;
      renderGlossaryTables();
      notify(`Removed ${src} → ${tgt}`);
    }
  });

  // Show Rules list editing
  const addRule = () => {
    const inp = $("#new-rule-input");
    const val = inp.value.trim();
    if (!val) return;
    if (!state.rulesDraft.includes(val)) {
      state.rulesDraft.push(val);
      renderRulesList();
    }
    inp.value = "";
    inp.focus();
  };

  $("#btn-add-rule").addEventListener("click", addRule);
  $("#new-rule-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      addRule();
    }
  });

  $("#rules-list").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-remove-rule]");
    if (!btn) return;
    const idx = parseInt(btn.dataset.removeRule, 10);
    state.rulesDraft.splice(idx, 1);
    renderRulesList();
  });

  // Settings storage open & migration
  $("#storage-path-list").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-open-path]");
    if (!btn) return;
    try {
      await api("/api/open-path", {
        method: "POST",
        body: JSON.stringify({ path: btn.dataset.openPath }),
      });
    } catch (err) {
      notify(err.message, true);
    }
  });

  $("#btn-pick-mig-show").addEventListener("click", async () => {
    const p = await pickNativePath("directory");
    if (p) $("#mig-show-dir").value = p;
  });

  $("#btn-pick-mig-out").addEventListener("click", async () => {
    const p = await pickNativePath("directory");
    if (p) $("#mig-output-dir").value = p;
  });

  $("#btn-run-migrate").addEventListener("click", async () => {
    const showDir = $("#mig-show-dir").value.trim();
    if (!showDir) {
      notify("Enter or browse for a legacy show folder", true);
      return;
    }
    try {
      const res = await api("/api/migrate", {
        method: "POST",
        body: JSON.stringify({
          legacy_show_dir: showDir,
          legacy_output_dir: $("#mig-output-dir").value.trim() || null,
        }),
      });
      await refreshShows(res.series_name);
      notify(`Imported ${res.series_name} (${res.entries_imported} entries, ${res.rules_count} rules)`);
    } catch (err) {
      notify(err.message, true);
    }
  });

  // Modal controls
  $("#modal-close-btn").addEventListener("click", closeModal);
  $("#modal-cancel-btn").addEventListener("click", closeModal);
  $("#modal-backdrop").addEventListener("click", (e) => {
    if (e.target === $("#modal-backdrop")) closeModal();
  });
  $("#modal-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!modalSubmitHandler) return;
    try {
      await modalSubmitHandler();
      closeModal();
    } catch (err) {
      notify(err.message, true);
    }
  });

  // Keyboard shortcuts (1-5 views, Escape to close modal)
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("#modal-backdrop").hidden) {
      closeModal();
      return;
    }
    if (e.target.closest("input, textarea, select") || e.metaKey || e.ctrlKey || e.altKey) return;
    const map = { "1": "translate", "2": "glossary", "3": "rules", "4": "usage", "5": "settings" };
    if (map[e.key]) switchView(map[e.key]);
  });
}

bindEvents();
bootstrap();
