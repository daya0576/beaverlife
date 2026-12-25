import { countHtml, esc, fmtBytes } from "./format.js";

const recordNames = { Message: "Messages", Document: "Documents", Media: "Media", Entity: "Entities" };
const searchIcon = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/></svg>';

function archivePlatform(source, kind) {
  if (source === "apple-mail" || source === "imessage") return "macOS";
  if (source === "rss") return "Web";
  if (source !== "wechat") return "";
  if (kind === "json_sync") return "macOS";
  if (kind === "ios_backup" || kind === "ios_manifest_zip" || kind === "json_export") return "iOS";
  return "";
}

function viewName(output) {
  return output.slice(5).replace(/[-_]/g, " ").replace(/^./, c => c.toUpperCase());
}

function rawId(pipe) {
  return `raw:${pipe.pipeline_id}:${pipe.platform}`;
}

function inputsFor(src, connections) {
  const inputs = connections.filter(p => p.source === src.source && p.flow).map(p => ({
    id: rawId(p), platform: p.platform, name: p.title, ...p.flow
  }));
  // Older imports may have no associated connection.
  const unlinked = new Map();
  for (const archive of src.archives || []) {
    const platform = archivePlatform(src.source, archive.kind);
    if (inputs.some(input => input.platform === platform)) continue;
    const feed = unlinked.get(platform) || {
      id: `raw:${src.source}:${platform}`, platform, count: 0, bytes: 0, latest: ""
    };
    feed.count += archive.count;
    feed.bytes += archive.bytes;
    if (archive.latest > feed.latest) feed.latest = archive.latest;
    unlinked.set(platform, feed);
  }
  return [...inputs, ...unlinked.values()];
}

function buildGraph(sources, totals, connections, { renderSourceIcon, icons }) {
  const columns = [new Map(), new Map(), new Map()];
  const [raw, records] = columns;
  const views = new Map();
  for (const src of sources) {
    const inputs = inputsFor(src, connections);
    if (!inputs.length) continue;
    for (const feed of inputs) {
      const { id, platform } = feed;
      const name = feed.name || src.title || src.source;
      const title = platform ? `${name} · ${platform}` : name;
      const size = feed.bytes ? ` · ${fmtBytes(feed.bytes)}` : "";
      const count = countHtml(feed.count) + (feed.count === 1 ? " archive" : " archives");
      const latest = feed.latest ? ` · Last imported ${esc(feed.latest.slice(0, 10))}` : "";
      raw.set(id, {
        title, icon: renderSourceIcon(src), inputs: [],
        note: count + size, detail: count + size + latest, count,
        counts: feed.l1_by_type || src.l1_by_type || {}
      });
    }
    for (const [type, value] of Object.entries(src.l1_by_type || {})) {
      if (!value) continue;
      const id = `L1:${type}`;
      if (!records.has(id)) {
        records.set(id, {
          title: recordNames[type] || type, icon: icons[type], note: countHtml(totals[type]),
          inputs: [], breakdown: []
        });
      }
      const node = records.get(id);
      for (const input of inputs) {
        if (raw.get(input.id).counts[type]) node.inputs.push(input.id);
      }
      node.breakdown.push(`${esc(src.title || src.source)} · ${countHtml(value)}`);
    }
    for (const stage of src.pipeline || []) {
      if (stage.output.startsWith("View:")) views.set(stage.output, stage);
    }
  }

  // Registered views are in dependency order. Shared outputs appear only once.
  const depth = new Map();
  for (const [id, view] of views) {
    const inputs = new Set();
    let column = 2;
    for (const input of view.input.split(/,\s*/)) {
      if (input === "L1") records.forEach((_, key) => inputs.add(key));
      else if (records.has(input)) inputs.add(input);
      else if (depth.has(input)) {
        inputs.add(input);
        column = Math.max(column, depth.get(input) + 1);
      }
    }
    if (!inputs.size) continue;
    depth.set(id, column);
    columns[column] ??= new Map();
    columns[column].set(id, {
      column, title: viewName(id), icon: id === "View:search" ? searchIcon : icons.Document,
      note: id === "View:search" ? "Full-text index" : "Derived view",
      inputs: [...inputs], detail: `Version ${esc(view.version)}`
    });
  }
  return columns;
}

export function dataFlow(root, options) {
  let nodes = new Map();
  let links = [];
  let selected = null;
  let graph;

  // Spread the ports of merging paths along the node edge.
  function port(keys, id) {
    return (keys.indexOf(id) - (keys.length - 1) / 2) * Math.min(16, 44 / keys.length);
  }

  function draw() {
    if (!graph?.offsetWidth) return;
    const bounds = graph.getBoundingClientRect();
    const vertical = getComputedStyle(graph).flexDirection === "column";
    const boxes = new Map(Array.from(nodes, ([id, node]) => [id, node.button.getBoundingClientRect()]));
    for (const { from, to, path } of links) {
      const a = boxes.get(from), b = boxes.get(to);
      const outPort = port(nodes.get(from).outputs, to);
      const inPort = port(nodes.get(to).inputs, from);
      const x = (vertical ? a.left + a.width / 2 + outPort : a.right) - bounds.left;
      const y = (vertical ? a.bottom : a.top + a.height / 2 + outPort) - bounds.top;
      const u = (vertical ? b.left + b.width / 2 + inPort : b.left - 3) - bounds.left;
      const v = (vertical ? b.top - 3 : b.top + b.height / 2 + inPort) - bounds.top;
      const mid = vertical ? (y + v) / 2 : (x + u) / 2;
      const curve = vertical ? `${x},${mid} ${u},${mid}` : `${mid},${y} ${mid},${v}`;
      path.setAttribute("d", `M${x},${y} C${curve} ${u},${v}`);
    }
  }

  function highlight(id) {
    const related = new Set([id]);
    // Walk each direction separately so a shared view doesn't light up its siblings.
    for (const direction of ["inputs", "outputs"]) {
      const queue = new Set([id]);
      for (const key of queue) {
        for (const neighbor of nodes.get(key)?.[direction] || []) {
          related.add(neighbor);
          queue.add(neighbor);
        }
      }
    }
    for (const [key, node] of nodes) {
      node.button.classList.toggle("dim", !!id && !related.has(key));
      node.button.setAttribute("aria-pressed", String(selected === key));
    }
    for (const { from, to, path } of links) {
      path.setAttribute("class", !id ? "" : related.has(from) && related.has(to) ? "lit" : "dim");
    }
  }

  function select(id) {
    selected = id;
    highlight(id);
    const node = nodes.get(id);
    const detail = root.querySelector(".flow-detail");
    detail.hidden = !node;
    if (!node) return;
    const names = keys => keys.map(key => esc(nodes.get(key).title)).join(", ");
    detail.innerHTML = `<strong>${esc(node.title)}</strong>
      <span>${node.detail || node.breakdown.join(" · ")}</span>
      ${node.inputs.length ? `<span>From: ${names(node.inputs)}</span>` : ""}
      ${node.outputs.length ? `<span>To: ${names(node.outputs)}</span>` : ""}`;
  }

  const observer = new ResizeObserver(draw);
  root.addEventListener("click", e => {
    const id = e.target.closest("[data-node]")?.dataset.node;
    if (graph && (id || graph.contains(e.target))) select(id && id !== selected ? id : null);
  });
  root.addEventListener("keydown", e => {
    if (graph && e.key === "Escape") select(null);
  });

  function summary(pipe) {
    const id = rawId(pipe);
    const raw = nodes.get(id);
    if (!raw) return "";
    const records = raw.outputs.map(key => {
      const type = key.slice(3);
      const count = raw.counts[type];
      const label = count === 1 ? type : nodes.get(key).title;
      return `<span>${countHtml(count)} ${esc(label)}</span>`;
    });
    const stages = [raw.count, records.join("") || "0 records"];
    // Nodes are in dependency order; only include views reachable from this input.
    const path = new Set(raw.outputs);
    const views = new Map();
    for (const [key, node] of nodes) {
      if (!key.startsWith("View:") || !node.inputs.some(input => path.has(input))) continue;
      path.add(key);
      if (!views.has(node.column)) views.set(node.column, []);
      views.get(node.column).push(esc(node.title));
    }
    for (const names of views.values()) stages.push(names.join(", "));
    return `<button type="button" class="connection-flow" data-jump="flow" data-path="${esc(id)}">
      <strong>Data Flow</strong>
      ${stages.map(stage => `<span class="flow-stage">${stage}</span>`).join('<span class="flow-separator" aria-hidden="true">→</span>')}
      <span aria-hidden="true" class="flow-open">↗</span>
    </button>`;
  }

  function update(sources, totals, connections) {
    const columns = buildGraph(sources, totals, connections, options);
    const focused = document.activeElement?.dataset.node;
    observer.disconnect();
    nodes = new Map(columns.flatMap(column => [...column]));
    links = [];
    if (!nodes.size) {
      selected = null;
      graph = null;
      root.innerHTML = '<div class="panel">No completed imports yet. <button class="text-btn" data-jump="connections">View connections →</button></div>';
      return;
    }
    const lanes = columns.map((column, i) => `
      <section class="flow-lane">
        <h2>${["Raw", "Records", "Views"][i] || "Views"}</h2>
        <div class="flow-stack">${Array.from(column, ([id, node]) => `
          <button type="button" data-node="${esc(id)}" class="flow-node">
            ${node.icon || ""}<span><strong>${esc(node.title)}</strong><span>${node.note}</span></span>
          </button>`).join("") || '<span class="page-sub">None yet</span>'}</div>
      </section>`).join("");
    root.innerHTML = `<div class="flow-board"><div class="flow-graph">
      <svg aria-hidden="true">
        <marker id="flow-arrow" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto">
          <path d="M1 1 5 3 1 5" stroke-linejoin="round" stroke-width="1"/>
        </marker>
      </svg>${lanes}</div>
      <div class="flow-detail" aria-live="polite" hidden></div></div>`;
    graph = root.querySelector(".flow-graph");
    const svg = graph.querySelector("svg");
    for (const button of graph.querySelectorAll("[data-node]")) {
      const id = button.dataset.node;
      const node = nodes.get(id);
      node.button = button;
      node.outputs = [];
      observer.observe(button);
      button.addEventListener("mouseenter", () => { if (!selected) highlight(id); });
      button.addEventListener("mouseleave", () => { if (!selected) highlight(null); });
    }
    for (const [to, node] of nodes) {
      for (const from of node.inputs) {
        const path = document.createElementNS(svg.namespaceURI, "path");
        nodes.get(from).outputs.push(to);
        svg.append(path);
        links.push({ from, to, path });
      }
    }
    observer.observe(graph);
    select(nodes.has(selected) ? selected : null);
    nodes.get(focused)?.button.focus({ preventScroll: true });
  }
  function open(id) {
    if (!nodes.has(id)) return;
    select(id);
    nodes.get(id).button.focus({ preventScroll: true });
    root.scrollIntoView({ block: "nearest" });
  }
  return { update, summary, open };
}
