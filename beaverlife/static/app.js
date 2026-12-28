import { esc, countHtml, fmtBytes, recordNames } from "./format.js";
import { activityCalendar } from "./heatmap.js";
import { dataFlow } from "./flow.js";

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
  pi: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="4" width="20" height="16" rx="3"/><path d="m6 9 3 3-3 3m6 0h5"/></svg>',
  web: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/></svg>',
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

const demo = document.getElementById("demo-data") ? await import("./demo.js") : null;
const tabs = [...document.querySelectorAll(".tab-btn")];

function syncTab() {
  const hash = location.hash.slice(1) || (demo ? "statistics" : "");
  const legacy = hash === "timeline" ? "statistics" : ["sources", "pipelines"].includes(hash) ? "connections" : hash;
  const tab = tabs.find(link => link.dataset.tab === legacy)
    || tabs.find(link => link.pathname === location.pathname)
    || tabs[0];
  if (!demo && (location.hash || location.pathname !== tab.pathname)) {
    history.replaceState(null, "", tab.pathname + location.search);
  }
  const next = tab.dataset.tab;
  const changed = document.documentElement.dataset.tab !== next;
  if (changed) preview.close();
  document.documentElement.dataset.tab = next;
  for (const link of tabs) {
    document.getElementById("tab-" + link.dataset.tab).hidden = link !== tab;
    if (link === tab) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (changed && next === "statistics") {
    calendar.revealDate();
    refreshStatistics();
  }
}

document.addEventListener("click", e => {
  const link = e.target.closest("a.tab-btn, a[data-jump]");
  if (demo || !link || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  if (link.pathname === location.pathname) return;
  history.pushState(null, "", link.pathname);
  syncTab();
});
window.addEventListener("popstate", syncTab);
window.addEventListener("hashchange", syncTab);

document.getElementById("app-main").addEventListener("click", e => {
  const button = e.target.closest("[data-prompt]");
  if (!button) return;
  copyText(button.dataset.prompt).then(() => {
    button.classList.add("copied");
    setTimeout(() => button.classList.remove("copied"), 1400);
  }).catch(() => window.prompt("Copy this import prompt:", button.dataset.prompt));
});

const WECHAT_SETUP = {
  macOS: {
    label: "Live sync",
    prompt: "Start with -p mode=live to sync new messages from WeChat for Mac. Skip the history import."
  },
  iOS: {
    label: "History from iPhone backup",
    prompt: "Start with -p mode=history to import chat history from an iPhone backup or exported archive. Stop after the history import without setting up live sync."
  }
};

function buildPrompt(src, setup) {
  if (demo) return demo.prompt(src, setup);
  const url = location.origin + "/welcome/" + encodeURIComponent(src.source) + ".md";
  if (src.pipeline_id) {
    return `Read ${url} and help me continue pipeline ${src.pipeline_id}. Check its status by ID first. Do not start a new pipeline.`;
  }
  if (src.source === "immich") {
    return `Read ${url} and help me connect Immich. Check existing connections and confirm the library scope first. Guide me through local credential setup without asking for secrets in chat. Import timeline metadata only.`;
  }
  if (src.source === "pi") {
    return `Read ${url} and help me connect Pi Coding Agent. Check existing connections first. Confirm the device, session directory and private scope. Index user text and final replies only.`;
  }
  if (src.source === "web") {
    return `Read ${url} and help me archive a web page. Ask for the URL if missing. Check existing connections first. Use one pipeline per URL. For a sign-in page, pause for me to log in and confirm the content before importing.`;
  }
  if (src.source === "rss") {
    return `Read ${url} and help me add RSS or Atom feeds. Ask for the public feed URLs if missing. Check existing RSS connections first. Start one new pipeline per new URL with -p url=... and import each by its pipeline ID.`;
  }
  if (src.source === "apple-mail") {
    return `Read ${url} and help me connect Apple Mail as one local library. Check existing imports first to avoid duplicates. Confirm access and scope with me before importing.`;
  }
  const instructions = setup ? " " + setup.prompt : "";
  return `Read ${url} and help me start a new pipeline to import my ${src.title || src.source} data.${instructions} Keep existing pipelines separate.`;
}

function renderSourcePicker(list) {
  const groups = new Map();
  for (const src of list) {
    for (const path of src.previews) {
      const platform = path.platform || "Other";
      const setup = src.source === "wechat" && WECHAT_SETUP[platform];
      if (!groups.has(platform)) groups.set(platform, []);
      const title = esc(src.title || src.source);
      groups.get(platform).push(`
        <button class="src-tile" type="button" data-source="${esc(src.source)}"
                data-platform="${esc(path.platform)}" aria-haspopup="dialog"
                aria-label="Preview import for ${title} on ${esc(platform)}">
          ${renderSourceIcon(src)}
          <span class="tile-name">${title}${setup ? `<span class="src-stats">${esc(setup.label)}</span>` : ""}</span>
        </button>`);
    }
  }
  return Array.from(groups, ([platform, tiles]) => `
    <section class="platform-group">
      <h2 class="platform-tag">${esc(platform)}</h2>
      ${tiles.join("")}
    </section>`).join("") || '<p class="page-sub">No sources available.</p>';
}

const preview = document.getElementById("connection-preview");
document.getElementById("sources-list").addEventListener("click", event => {
  const tile = event.target.closest(".src-tile");
  if (!tile) return;
  const src = catalog.sources.find(s => s.source === tile.dataset.source);
  const path = src.previews.find(p => p.platform === tile.dataset.platform);
  const setup = src.source === "wechat" && WECHAT_SETUP[path.platform];
  const prompt = buildPrompt(src, setup);
  preview.querySelector("h2").innerHTML = `
    ${renderSourceIcon(src)} ${esc(src.title || src.source)}
    <span class="platform-tag">${esc(path.platform || "Other")}</span>`;
  preview.querySelector(".sm-steps").innerHTML = renderSteps(path.steps);
  preview.querySelector("#preview-prompt").textContent = prompt;
  const copy = preview.querySelector(".copy-prompt-btn");
  copy.dataset.prompt = prompt;
  copy.classList.remove("copied");
  preview.showModal();
});

function importSummary(pipe, source) {
  const parts = [];
  // Only use source totals when this row owns all its archives.
  const records = pipe.flow?.l1_by_type
    ? Object.values(pipe.flow.l1_by_type).reduce((sum, n) => sum + n, 0)
    : pipe.l0_count === source?.l0_count ? source?.l1_count : 0;
  if (pipe.l0_count > 0 && records > 0) {
    parts.push(countHtml(records) + (records === 1 ? " record" : " records"));
  } else if (pipe.l0_count > 0) {
    parts.push(countHtml(pipe.l0_count) + (pipe.l0_count === 1 ? " input" : " inputs"));
  }
  if (pipe.l0_bytes > 0) parts.push(fmtBytes(pipe.l0_bytes));
  return parts.join(" · ");
}

const runLabels = {
  success: "Succeeded",
  failed: "Failed",
  running: "Running",
  unfinished: "No result",
  none: "No run"
};

function renderLiveDays(pipe) {
  if (pipe.past || !pipe.live_days?.length) return "";
  const days = pipe.live_days.map(day => {
    const label = runLabels[day.status] || runLabels.none;
    const when = day.date + (day.time ? " " + day.time : "");
    const delta = Number.isInteger(day.delta) ? " · " + day.delta.toLocaleString("en-US") + (day.delta === 1 ? " new record" : " new records") : "";
    const detail = esc(when + " · " + label + delta);
    return `<span class="sync-day ${esc(day.status)}" role="img" tabindex="0" aria-label="${detail}"></span>`;
  }).join("");
  return `<span class="live-days">${days}</span>`;
}

function continueButton(pipe) {
  if (pipe.past) return "";
  return `<button class="continue-btn" type="button" data-prompt="${esc(buildPrompt(pipe))}"
      aria-label="Copy prompt to continue the import from ${esc(pipe.title || pipe.source)}">
    <span>Copy prompt</span><span class="tile-feedback">Copied</span>
  </button>`;
}

function renderSteps(steps) {
  return steps.map((step, i) => {
    const status = step.status || "pending";
    const current = status === "waiting" || status === "running" || status === "failed";
    const badge = status === "done" ? "✓" : status === "failed" ? "!" : i + 1;
    return `
      <li class="sm-step ${esc(status)}"${current ? ' aria-current="step"' : ""}>
        <span class="sm-dot" aria-hidden="true">${badge}</span>
        <span>${esc(step.label || `Step ${i + 1}`)}</span>
      </li>`;
  }).join("");
}

function renderImportDetails(pipe, showAction) {
  const next = pipe.next_step;
  return `
    <header class="connection-heading">
      <h3>Import progress</h3>
      ${showAction ? continueButton(pipe) : ""}
    </header>
    <ol class="sm-steps" aria-label="Import progress">${renderSteps(pipe.steps || [])}</ol>
    ${next ? `<p class="next-step"><strong>Next step:</strong> ${esc(next)}</p>` : ""}`;
}

const inputNames = { pi: "device", rss: "feed", web: "page" };

function connectionStats(pipe, source) {
  const progress = importSummary(pipe, source) || (pipe.category === "waiting" ? "Waiting to import" : "");
  const state = pipe.category === "failed" ? '<span class="sync-error">Failed</span>'
    : pipe.category === "running" ? "Running"
    : pipe.category === "idle" && pipe.steps?.at(-1)?.status === "waiting" ? "Processing pending" : "";
  const target = pipe.flow?.target;
  const reference = target ? '<span class="ref-target">Reference → ' + esc(target) + '</span>' : "";
  return [progress, state].filter(Boolean).join(" · ") + reference;
}

function renderInputs(pipes, source) {
  const multiple = pipes.length > 1;
  const name = inputNames[source.source];
  return `<section class="connection-inputs">
    <header class="connection-heading">
      <h3>${name[0].toUpperCase() + name.slice(1)}s</h3>
      ${multiple ? `<button class="all-inputs" type="button" data-filter="">All ${name}s</button>` : ""}
      <button class="continue-btn" type="button" data-prompt="${esc(buildPrompt(source))}"
              aria-label="Copy prompt to add a ${name} to ${esc(source.title)}">
        <span>Copy prompt to add ${name}</span><span class="tile-feedback">Copied</span>
      </button>
    </header>
    <div class="input-list">${pipes.map(pipe => {
      const title = pipe.title || source.title;
      const label = esc(source.source === "pi" ? title.replace(/^Pi Coding Agent · /, "") : title);
      if (!multiple) return `<div class="input-name">${label}</div>`;
      return `<div class="input-row">
        <button type="button" class="input-filter" data-filter="${esc(pipe.pipeline_id)}">
          <span class="input-name">${label}</span>
          <span class="src-stats">${connectionStats(pipe, source)}</span>
          ${renderLiveDays(pipe)}
        </button>
        ${continueButton(pipe)}
      </div>`;
    }).join("")}</div>
  </section>`;
}

function renderConnection(pipes, source, key, open) {
  const first = pipes[0];
  const grouped = inputNames[first.source];
  const title = grouped ? source.title : first.title || first.source;
  const platform = first.platform ? `<span class="platform-tag">${esc(first.platform)}</span>` : "";
  const multiple = pipes.length > 1;
  const stats = multiple
    ? [countHtml(pipes.length) + " " + grouped + "s", importSummary(source, source),
       pipes.some(p => p.category === "failed") ? '<span class="sync-error">Failed</span>' : ""].filter(Boolean).join(" · ")
    : connectionStats(first, source);
  return `<div class="source-row">
    <details data-pipeline="${esc(key)}" ${open ? "open" : ""}>
      <summary>
        ${renderSourceIcon(first)}
        <span class="src-meta">
          <span class="src-title"><strong>${esc(title)}</strong>${platform}</span>
          ${stats ? `<span class="src-stats">${stats}</span>` : ""}
        </span>
        ${multiple ? "" : renderLiveDays(first)}
      </summary>
      <div class="connection-body">
        ${grouped ? renderInputs(pipes, source) : ""}
        <section class="connection-flow" hidden>
          <header class="connection-heading"><h3>Data flow</h3></header>
          <div class="inline-graph"></div>
        </section>
        <section class="import-details" hidden></section>
      </div>
    </details>
  </div>`;
}

const inlineFlows = [];
function renderConnections(rows, sources) {
  const connected = document.getElementById("connected-sources");
  const previous = new Map(Array.from(connected.querySelectorAll("details"), el => [el.dataset.pipeline, el]));
  for (const chart of inlineFlows) chart.disconnect();
  inlineFlows.length = 0;
  const groups = new Map();
  for (const row of rows) {
    const key = inputNames[row.source] ? row.source : row.pipeline_id + ":" + (row.platform || "");
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  calendar.setConnections(groups, sources);
  document.getElementById("nav-src-count").innerHTML = countHtml(groups.size);
  connected.innerHTML = Array.from(groups, ([key, pipes]) =>
    renderConnection(pipes, sources.get(pipes[0].source), key, previous.get(key)?.open)
  ).join("");

  for (const card of connected.querySelectorAll("details")) {
    const key = card.dataset.pipeline;
    const pipes = groups.get(key);
    const source = sources.get(pipes[0].source);
    const progress = card.querySelector(".import-details");
    const diagram = card.querySelector(".connection-flow");
    const chart = dataFlow(card.querySelector(".inline-graph"), { ...graphOptions, inline: true });
    inlineFlows.push(chart);

    function filter(id) {
      const selected = pipes.find(p => p.pipeline_id === id);
      const visible = selected ? [selected] : pipes;
      card.dataset.filterId = selected?.pipeline_id || "";
      for (const button of card.querySelectorAll("[data-filter]")) {
        button.setAttribute("aria-pressed", String(button.dataset.filter === card.dataset.filterId));
      }
      const single = visible.length === 1 ? visible[0] : null;
      progress.hidden = !single;
      progress.innerHTML = single ? renderImportDetails(single, pipes.length === 1) : "";
      const imported = visible.filter(p => p.flow);
      diagram.hidden = !imported.length;
      // Never fall back to other platforms' archives for a filtered chart.
      const totals = single?.flow?.l1_by_type || source.l1_by_type;
      chart.update([{ ...source, archives: [], l1_by_type: totals }], totals, imported);
    }
    card.querySelector(".connection-inputs")?.addEventListener("click", event => {
      const button = event.target.closest("[data-filter]");
      if (button) filter(button.dataset.filter);
    });
    filter(previous.get(key)?.dataset.filterId);
  }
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
    // Outside a modal, the rest of the document is inert and cannot be selected.
    const focused = document.activeElement;
    (preview.open ? preview : document.body).appendChild(ta);
    try {
      ta.select();
      document.execCommand("copy") ? resolve() : reject(new Error("Copy failed"));
    } finally {
      ta.remove();
      focused?.focus({ preventScroll: true });
    }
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

  document.getElementById("ver-label").textContent = demo ? "Demo" : "v" + (snap.version || "0.1.0");
  document.getElementById("home-sub").textContent = snap.initialized
    ? "Review your sources and imported records."
    : "Start your first import in Connections to set up storage.";

  const repoUrl = snap.repo_url || "https://github.com/daya0576/beaverlife";
  const repoLabel = repoUrl.replace(/^https?:\/\//, "");
  const storageHtml = snap.initialized
    ? esc(snap.home)
    : '<div class="row-between"><span style="color:var(--muted)">Not set up</span><a class="text-btn" href="/connections" data-jump>Go to Connections &rarr;</a></div>';

  document.getElementById("overview-card").innerHTML =
    '<div class="kv">' +
      '<div class="kv-k">Repository</div>' +
      '<div class="kv-v"><a class="ext-link" href="' + esc(repoUrl) + '" target="_blank" rel="noreferrer">' + esc(repoLabel) + "</a></div>" +
      '<div class="kv-k">Storage</div>' +
      '<div class="kv-v">' + storageHtml + "</div>" +
    "</div>";

  const totalL1 = Math.max(0, Number(totals.l1_records || 0));
  document.getElementById("metrics-grid").innerHTML =
    '<div class="metric"><div class="metric-k">Sources with data</div><div class="metric-v">' + countHtml(importedSources) + " / " + countHtml(list.length) + "</div></div>" +
    '<div class="metric"><div class="metric-k">Inputs (L0)</div><div class="metric-v">' + countHtml(totals.l0_archives + (totals.l0_references || 0)) + "</div></div>" +
    '<div class="metric"><div class="metric-k">Archive size</div><div class="metric-v">' + esc(fmtBytes(totals.l0_bytes)) + "</div></div>" +
    '<div class="metric"><div class="metric-k">Records (L1)</div><div class="metric-v">' + countHtml(totalL1) + "</div></div>";

  document.getElementById("type-table").innerHTML = PRIMITIVES.map(t => {
    const val = Number(byType[t] || 0);
    const pct = totalL1 > 0 ? Math.max(val > 0 ? 2 : 0, Math.round((val / totalL1) * 100)) : 0;
    return (
      "<tr>" +
        '<td class="type-name"><span class="prim-label">' + (PRIMITIVE_ICONS[t] || "") + "<span>" + recordNames[t] + "</span></span></td>" +
        '<td class="type-bar-cell"><div class="bar-track"><div class="bar-fill" style="width:' + pct + '%"></div></div></td>' +
        '<td class="type-num">' + countHtml(val) + "</td>" +
      "</tr>"
    );
  }).join("");

  const sources = new Map(list.map(src => [src.source, src]));
  const rows = pipelines.flatMap(pipe =>
    pipe.connections?.map(connection => ({ ...pipe, ...connection })) ?? [pipe]
  );
  flow.update(list, byType, rows);
  renderConnections(rows, sources);
  document.getElementById("sources-list").innerHTML = renderSourcePicker(list);
}

const graphOptions = { renderSourceIcon, icons: PRIMITIVE_ICONS, getJson };
const flow = dataFlow(document.getElementById("flow"), graphOptions);
const calendar = activityCalendar(PRIMITIVE_ICONS, getJson, refreshStatistics);
const notice = document.getElementById("notice");
const layout = document.querySelector(".layout");
const activityError = document.getElementById("activity-error");
let snapshot;
let catalog;
let home;
const loading = setTimeout(() => {
  notice.textContent = "Loading Life Tracker…";
  notice.hidden = false;
}, 400);

async function getJson(path, options) {
  if (demo) return demo.read(path);
  // The server sends no-store. Default fetch options reuse the initial preloads.
  const response = await fetch(path, options);
  if (!response.ok) throw new Error("Request failed");
  return response.json();
}

async function refreshStatistics() {
  if (!catalog || document.documentElement.dataset.tab !== "statistics") return;
  const current = catalog;
  const query = calendar.query();
  try {
    const statistics = await getJson("/api/statistics" + query);
    if (current !== catalog || query !== calendar.query()) return;
    calendar.update(statistics, current);
    activityError.hidden = true;
  } catch {
    if (current !== catalog || query !== calendar.query()) return;
    activityError.hidden = false;
    activityError.textContent = "Could not load statistics. Retrying…";
  }
}

async function poll() {
  try {
    const next = await getJson("/api/sources");
    const key = JSON.stringify(next);
    if (key !== snapshot) {
      if (home !== next.home) {
        calendar.reset();
        home = next.home;
      }
      render(next);
      catalog = next;
      snapshot = key;
    }
    clearTimeout(loading);
    notice.hidden = true;
    layout.hidden = false;

    await refreshStatistics();
  } catch {
    clearTimeout(loading);
    notice.hidden = false;
    notice.classList.add("error");
    notice.textContent = snapshot ? "Showing the last available data. Retrying…" : "Could not load Life Tracker. Retrying…";
  } finally {
    if (!demo) setTimeout(poll, 4000);
  }
}

syncTab();
poll();
