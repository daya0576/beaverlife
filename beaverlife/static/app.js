import { esc, countHtml, fmtBytes } from "./format.js";
import { activityCalendar } from "./heatmap.js";
import { samplePanel } from "./samples.js";
import { archivePlatform, dataFlow } from "./flow.js";

const PRIMITIVES = ["Message", "Document", "Media", "Entity"];
const PRIMITIVE_ICONS = {
  Message: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
  Document: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M8 13h8M8 17h5"/></svg>',
  Media: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></svg>',
  Entity: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>'
};

const SOURCE_ICONS = {
  "apple-mail": '<svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="2" y="4.5" width="20" height="15" rx="3"/><path d="m3 6 9 7 9-7"/></svg>',
  imessage: '<svg width="21" height="21" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 3c5.8 0 10.5 3.8 10.5 8.5S17.8 20 12 20a13 13 0 0 1-3.4-.45L3.5 21l1.1-3.5a7.8 7.8 0 0 1-3.1-6C1.5 6.8 6.2 3 12 3Z"/></svg>',
  rss: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" aria-hidden="true"><circle cx="5" cy="19" r="1"/><path d="M4 11a9 9 0 0 1 9 9M4 4a16 16 0 0 1 16 16"/></svg>',
  wechat: '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M9.2 4C5.22 4 2 6.69 2 10c0 1.89 1.05 3.57 2.7 4.67l-.68 2.05a.35.35 0 0 0 .5.42l2.36-1.36c.74.19 1.52.29 2.32.29.31 0 .62-.02.92-.05A5.46 5.46 0 0 1 9.8 14.2c0-3.22 3.13-5.82 7-5.82.19 0 .38.01.57.02C16.59 5.86 13.23 4 9.2 4Zm-2.4 3.9a.9.9 0 1 1 0 1.8.9.9 0 0 1 0-1.8Zm4.8 0a.9.9 0 1 1 0 1.8.9.9 0 0 1 0-1.8Z"/><path d="M16.8 9.6c-3.31 0-6 2.24-6 5s2.69 5 6 5c.66 0 1.3-.09 1.9-.25l1.94 1.12a.3.3 0 0 0 .43-.35l-.56-1.69C21.89 17.51 22.8 16.12 22.8 14.6c0-2.76-2.69-5-6-5Zm-2 2.95a.75.75 0 1 1 0 1.5.75.75 0 0 1 0-1.5Zm4 0a.75.75 0 1 1 0 1.5.75.75 0 0 1 0-1.5Z"/></svg>',
  photo: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></svg>',
  document: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M8 13h8M8 17h5"/></svg>',
  default: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.66 3.58 3 8 3s8-1.34 8-3V5"/><path d="M4 11v6c0 1.66 3.58 3 8 3s8-1.34 8-3v-6"/></svg>'
};

function renderSourceIcon(src) {
  const key = String(src.icon || src.source || "").toLowerCase();
  const svg = SOURCE_ICONS[key] || SOURCE_ICONS.default;
  const cls = SOURCE_ICONS[key] ? "src-icon " + esc(key) : "src-icon";
  return '<div class="' + cls + '">' + svg + "</div>";
}

function tabFromHash() {
  if (location.hash === "#statistics") return "statistics";
  if (location.hash === "#flow") return "flow";
  return ["#connections", "#sources", "#pipelines"].includes(location.hash) ? "connections" : "home";
}

function setTab(next) {
  const changed = document.documentElement.dataset.tab !== next;
  if (changed) {
    samples.close();
    calendar.clearDay();
  }
  document.documentElement.dataset.tab = next;
  for (const button of document.querySelectorAll(".tab-btn")) {
    const active = button.dataset.tab === next;
    document.getElementById("tab-" + button.dataset.tab).hidden = !active;
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  if (changed && next === "statistics") calendar.enter();
  const targetHash = "#" + next;
  if (location.hash !== targetHash) {
    history.replaceState(null, "", targetHash);
  }
}

document.querySelectorAll(".tab-btn").forEach(btn => {
  btn.addEventListener("click", () => setTab(btn.dataset.tab));
});
window.addEventListener("hashchange", () => setTab(tabFromHash()));

document.getElementById("app-main").addEventListener("click", e => {
  const jumpBtn = e.target.closest("[data-jump]");
  if (jumpBtn) {
    setTab(jumpBtn.dataset.jump);
    return;
  }
  const button = e.target.closest("[data-prompt]");
  if (!button) return;
  copyText(button.dataset.prompt).then(() => {
    button.classList.add("copied");
    setTimeout(() => button.classList.remove("copied"), 1400);
  }).catch(() => window.prompt("Copy this import prompt:", button.dataset.prompt));
});

const SOURCE_PLATFORMS = {
  "apple-mail": [{ platform: "macOS", steps: ["ready", "capture"] }],
  imessage: [{ platform: "macOS", steps: ["ready", "capture"] }],
  rss: [{ platform: "Web", steps: ["ready", "capture"] }],
  wechat: [
    {
      platform: "macOS",
      steps: ["await_db_key", "await_sync"],
      setup: {
        label: "Live sync",
        prompt: "Start with -p mode=live to sync new messages from WeChat for Mac. Skip the history import."
      }
    },
    {
      platform: "iOS",
      steps: ["await_iphone_backup", "await_zip_export", "await_import"],
      setup: {
        label: "History from iPhone backup",
        prompt: "Start with -p mode=history to import chat history from an iPhone backup or exported archive. Stop after the history import without setting up live sync."
      }
    }
  ]
};

function buildPrompt(src, option) {
  const url = location.origin + "/welcome/" + encodeURIComponent(src.source) + ".md";
  if (src.pipeline_id) {
    return `Read ${url} and help me continue pipeline ${src.pipeline_id}. Check its status by ID first. Do not start a new pipeline.`;
  }
  if (src.source === "rss") {
    return `Read ${url} and help me add RSS or Atom feeds. Ask for the public feed URLs if missing. Check existing RSS connections first. Start one new pipeline per new URL with -p url=... and import each by its pipeline ID.`;
  }
  const setup = option?.setup ? " " + option.setup.prompt : "";
  return `Read ${url} and help me start a new pipeline to import my ${src.title || src.source} data.${setup} Keep existing pipelines separate.`;
}

function renderSourcePicker(list) {
  const groups = new Map();
  for (const src of list) {
    const options = SOURCE_PLATFORMS[src.source] || [{ platform: "Other" }];
    for (const option of options) {
      const { platform, setup } = option;
      if (!groups.has(platform)) groups.set(platform, []);
      const title = esc(src.title || src.source);
      groups.get(platform).push(`
        <button class="src-tile" type="button" data-source="${esc(src.source)}"
                data-prompt="${esc(buildPrompt(src, option))}" aria-label="Copy new import prompt for ${title} on ${esc(platform)}">
          ${renderSourceIcon(src)}
          <span class="tile-name">${title}${setup ? `<span class="src-stats">${esc(setup.label)}</span>` : ""}</span>
          <span class="tile-feedback" aria-hidden="true">Copied</span>
        </button>`);
    }
  }
  return Array.from(groups, ([platform, tiles]) => `
    <section class="platform-group">
      <h2 class="platform-tag">${esc(platform)}</h2>
      ${tiles.join("")}
    </section>`).join("") || '<p class="page-sub">No connections available.</p>';
}

function importSummary(pipe, source) {
  const parts = [];
  // Source totals are attributable only when this row owns all its archives.
  if (pipe.l0_count > 0 && pipe.l0_count === source?.l0_count && source.l1_count > 0) {
    parts.push(countHtml(source.l1_count) + (source.l1_count === 1 ? " record" : " records"));
  } else if (pipe.l0_count > 0) {
    parts.push(countHtml(pipe.l0_count) + (pipe.l0_count === 1 ? " archive" : " archives"));
  }
  if (pipe.l0_bytes > 0) parts.push(fmtBytes(pipe.l0_bytes));
  return parts.join(" · ");
}

function currentStep(pipe) {
  const steps = pipe.steps || [];
  return steps.find(step => ["waiting", "running", "failed"].includes(step.status))
    || steps.findLast(step => step.status === "done");
}

function platformFor(pipe) {
  const current = currentStep(pipe);
  return SOURCE_PLATFORMS[pipe.source]?.find(item => item.steps.includes(current?.id));
}

// One persisted run may have imported history before starting desktop sync.
function connectionRows(pipe) {
  const current = platformFor(pipe);
  const options = SOURCE_PLATFORMS[pipe.source];
  if (!current || options.length < 2 || !pipe.archives) {
    const processed = Object.values(pipe.archives || {}).reduce((n, a) => n + a.processed, 0);
    return [{ ...pipe, processed }];
  }

  const groups = new Map();
  for (const [kind, stats] of Object.entries(pipe.archives)) {
    const platform = archivePlatform(pipe.source, kind);
    const option = options.find(item => item.platform === platform)
      || options.find(item => item.steps.includes("await_import"));
    if (!option) continue;
    const group = groups.get(option) || { count: 0, bytes: 0, processed: 0 };
    group.processed += stats.processed;
    group.count += stats.count;
    group.bytes += stats.bytes;
    groups.set(option, group);
  }
  if (!groups.has(current)) groups.set(current, { count: 0, bytes: 0, processed: 0 });

  return Array.from(groups, ([option, stats]) => {
    const past = option !== current;
    const steps = pipe.steps.filter(step => option.steps.includes(step.id));
    return {
      ...pipe, option, past,
      l0_count: stats.count, l0_bytes: stats.bytes, processed: stats.processed,
      steps: past ? steps.map(step => ({ ...step, status: "done" })) : steps,
      category: past ? "idle" : pipe.category,
      state: past ? (option.platform === "macOS" ? "live_done" : "done") : pipe.state
    };
  });
}

function importSteps(pipe) {
  const steps = [...(pipe.steps || [])];
  const stages = pipe.pipeline || [];
  if (!stages.some(stage => stage.output === "L1")) return steps;

  // Source steps end at capture. Normalization commits separately, even on retry.
  const failure = pipe.category === "failed" && !pipe.past
    ? stages.find(stage => stage.name === pipe.error_stage)?.output : null;
  const downstreamFailure = failure === "L1" || failure?.startsWith("View:");
  const last = steps.at(-1);
  const capture = ["await_import", "capture"].includes(last?.id) ? steps.pop() : null;
  if (downstreamFailure && !capture && last?.status === "failed") {
    steps[steps.length - 1] = { ...last, status: "done" };
  }
  const saved = pipe.l0_count > 0 && (pipe.category === "idle" || downstreamFailure);
  const l0 = saved ? "done" : capture?.status === "done" ? "pending" : capture?.status || "pending";
  let l1 = "pending";
  if (failure === "L1") l1 = "failed";
  else if (saved) l1 = pipe.processed === pipe.l0_count ? "done" : "waiting";
  steps.push({ label: "Save archive (L0)", status: l0 }, { label: "Build records (L1)", status: l1 });
  if (failure?.startsWith("View:")) steps.push({ label: "Update view", status: "failed" });
  return steps;
}

function renderPipelineStatus(pipe, steps) {
  if (pipe.category === "failed") return '<span class="status err">Failed</span>';
  if (pipe.category === "running") return '<span class="status">Running</span>';
  if (pipe.category !== "idle") return "";
  if (steps.at(-1)?.status === "waiting") return '<span class="status">Awaiting processing</span>';
  return `<span class="status ok">${pipe.state === "live_done" ? "Synced" : "Completed"}</span>`;
}

const WECHAT_NEXT_STEPS = {
  await_iphone_backup: "Choose an iPhone backup or an existing WeChat archive.",
  await_zip_export: "Export your WeChat history from the iPhone backup.",
  await_import: "Import the exported archive to make your messages searchable.",
  await_desktop_login: "Sign in to WeChat on your Mac to set up live sync.",
  await_db_key: "Verify the database key locally to sync new messages from WeChat for Mac.",
  await_sync: "Sync new messages from WeChat for Mac."
};

function renderImportDetails(pipe, steps) {
  const next = pipe.source === "wechat" && ["waiting", "idle"].includes(pipe.category)
    ? WECHAT_NEXT_STEPS[pipe.state] : pipe.category === "waiting" ? pipe.hint : "";
  const items = steps.map((step, i) => {
    const status = step.status || "pending";
    const current = status === "waiting" || status === "running" || status === "failed";
    const badge = status === "done" ? "✓" : status === "failed" ? "!" : i + 1;
    return `
      <li class="sm-step ${esc(status)}"${current ? ' aria-current="step"' : ""}>
        <span class="sm-dot" aria-hidden="true">${badge}</span>
        <span>${esc(step.label || `Step ${i + 1}`)}</span>
      </li>`;
  }).join("");
  return `
    <div class="import-details">
      <ol class="sm-steps" aria-label="Import progress">${items}</ol>
      ${next ? `<p class="next-step"><strong>Next step</strong> ${esc(next)}</p>` : ""}
    </div>`;
}

function renderPipelineCard(pipe, source, expanded) {
  const steps = importSteps(pipe);
  const option = pipe.option || platformFor(pipe);
  const tag = option ? `<span class="platform-tag">${esc(option.platform)}</span>` : "";
  const feed = pipe.source === "rss" && source && pipe.title !== source.title ? pipe.title : "";
  const progress = importSummary(pipe, source) || (pipe.category === "waiting" ? "Awaiting import" : "");
  const summary = [esc(feed), progress].filter(Boolean).join(" · ");
  const key = pipe.pipeline_id + ":" + (pipe.option?.platform || "");
  const open = expanded.get(key);
  const title = esc(feed ? source.title : pipe.title || pipe.source);
  return `
    <div class="source-row">
      <details data-pipeline="${esc(key)}" ${open ? "open" : ""}>
        <summary>
          ${renderSourceIcon(pipe)}
          <span class="src-meta">
            <span class="src-title"><strong>${title}</strong>${tag}</span>
            ${summary ? `<span class="src-stats">${summary}</span>` : ""}
          </span>
          ${renderPipelineStatus(pipe, steps)}
        </summary>
        ${renderImportDetails(pipe, steps)}
      </details>
      ${pipe.past ? "" : `<button class="continue-btn" type="button" data-prompt="${esc(buildPrompt(pipe))}" aria-label="Copy prompt to continue ${esc(feed || pipe.title || pipe.source)}">
        <span>Copy to continue</span><span class="tile-feedback">Copied</span>
      </button>`}
    </div>`;
}

function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text);
  }
  return new Promise((resolve, reject) => {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    ok ? resolve() : reject(new Error("Copy failed"));
  });
}

function render(snap) {
  const list = Array.isArray(snap.sources) ? snap.sources : [];
  const pipelines = Array.isArray(snap.pipelines) ? snap.pipelines : [];
  const totals = snap.totals || {};
  const byType = totals.l1_by_type || {};
  const importedSources = snap.initialized
    ? list.filter(s => s.l0_count > 0 || s.l1_count > 0).length
    : 0;

  document.getElementById("ver-label").textContent = "v" + (snap.version || "0.1.0");
  document.getElementById("home-sub").textContent = snap.initialized
    ? "Data coverage and quality."
    : "First run — storage has not been initialized yet.";

  const repoUrl = snap.repo_url || "https://github.com/daya0576/beaverlife";
  const repoLabel = repoUrl.replace(/^https?:\/\//, "");
  const storageHtml = snap.initialized
    ? '<code class="inline-code">' + esc(snap.home) + "</code>"
    : '<div class="row-between"><span style="color:var(--muted)">Not initialized</span><button class="text-btn" type="button" data-jump="connections">Choose storage via Connections &rarr;</button></div>';

  document.getElementById("overview-card").innerHTML =
    '<div class="kv">' +
      '<div class="kv-k">Repository</div>' +
      '<div class="kv-v"><a class="ext-link" href="' + esc(repoUrl) + '" target="_blank" rel="noreferrer">' + esc(repoLabel) + "</a></div>" +
      '<div class="kv-k">Storage</div>' +
      '<div class="kv-v">' + storageHtml + "</div>" +
    "</div>";

  const totalL1 = Math.max(0, Number(totals.l1_records || 0));
  document.getElementById("metrics-grid").innerHTML =
    '<div class="metric"><div class="metric-k">Sources</div><div class="metric-v">' + countHtml(importedSources) + " / " + countHtml(list.length) + "</div></div>" +
    '<div class="metric"><div class="metric-k">Archives (L0)</div><div class="metric-v">' + countHtml(totals.l0_archives) + "</div></div>" +
    '<div class="metric"><div class="metric-k">Raw Size</div><div class="metric-v">' + esc(fmtBytes(totals.l0_bytes)) + "</div></div>" +
    '<div class="metric"><div class="metric-k">Records (L1)</div><div class="metric-v">' + countHtml(totalL1) + "</div></div>";

  document.getElementById("type-table").innerHTML = PRIMITIVES.map(t => {
    const val = Number(byType[t] || 0);
    const pct = totalL1 > 0 ? Math.max(val > 0 ? 2 : 0, Math.round((val / totalL1) * 100)) : 0;
    return (
      "<tr>" +
        '<td class="type-name"><span class="prim-label">' + (PRIMITIVE_ICONS[t] || "") + "<span>" + esc(t) + "</span></span></td>" +
        '<td class="type-bar-cell"><div class="bar-track"><div class="bar-fill" style="width:' + pct + '%"></div></div></td>' +
        '<td class="type-num">' + (val
          ? '<button type="button" data-type="' + t + '" aria-label="Inspect ' + t + ' samples">' + countHtml(val) + '</button>'
          : "0") + "</td>" +
      "</tr>"
    );
  }).join("");

  const connected = document.getElementById("connected-sources");
  const expanded = new Map(Array.from(connected.querySelectorAll("details"), el => [el.dataset.pipeline, el.open]));
  const sources = new Map(list.map(src => [src.source, src]));
  const rows = pipelines.flatMap(connectionRows);
  document.getElementById("nav-src-count").innerHTML = countHtml(rows.length);
  connected.innerHTML = rows.map(p => renderPipelineCard(p, sources.get(p.source), expanded)).join("");

  document.getElementById("sources-list").innerHTML = renderSourcePicker(list);
  flow.update(list, byType);
}

const flow = dataFlow(document.getElementById("flow"), {
  renderSourceIcon, icons: PRIMITIVE_ICONS
});
const samples = samplePanel();
const statsGrid = document.getElementById("stats-grid");
function renderStats(totals) {
  statsGrid.innerHTML = PRIMITIVES.map(type => `
    <div class="metric">
      <div class="metric-k prim-label">${PRIMITIVE_ICONS[type]}${type}</div>
      <div class="metric-v">${totals ? countHtml(totals[type]) : "—"}</div>
    </div>`).join("");
}
renderStats();
const calendar = activityCalendar(samples, renderStats);
const notice = document.getElementById("notice");
const layout = document.querySelector(".layout");
const activityError = document.getElementById("activity-error");
let snapshot;
let counts;
let home;
const loading = setTimeout(() => {
  notice.textContent = "Loading Life Tracker…";
  notice.hidden = false;
}, 400);

document.getElementById("type-table").addEventListener("click", event => {
  const button = event.target.closest("[data-type]");
  if (!button) return;
  calendar.clearDay();
  samples.show({ type: button.dataset.type });
});
document.getElementById("close-samples").addEventListener("click", calendar.clearDay);

async function getJson(path) {
  // The server sends no-store. Default fetch options reuse the initial preloads.
  const response = await fetch(path);
  if (!response.ok) throw new Error("Request failed");
  return response.json();
}

async function poll() {
  const activity = getJson("/api/statistics").catch(() => null);
  try {
    const next = await getJson("/api/sources");
    const key = JSON.stringify(next);
    if (key !== snapshot) {
      if (home !== next.home) {
        samples.close();
        calendar.clearDay();
        counts = undefined;
        home = next.home;
      }
      render(next);
      snapshot = key;
    }
    clearTimeout(loading);
    notice.hidden = true;
    layout.hidden = false;

    const statistics = await activity;
    if (statistics === null) {
      activityError.hidden = false;
      activityError.textContent = counts ? "Showing the last statistics. Retrying…" : "Statistics unavailable. Retrying…";
    } else {
      activityError.hidden = true;
      document.getElementById("tab-statistics").setAttribute("aria-busy", "false");
      const signature = JSON.stringify([statistics, next.sources.map(s => [s.source, s.title])]);
      if (signature !== counts) {
        calendar.update(statistics, next.sources);
        counts = signature;
      }
    }
  } catch {
    clearTimeout(loading);
    notice.hidden = false;
    notice.classList.add("error");
    notice.textContent = snapshot ? "Showing the last available data. Retrying…" : "Cannot load Life Tracker. Retrying…";
  } finally {
    setTimeout(poll, 4000);
  }
}

setTab(tabFromHash());
poll();
