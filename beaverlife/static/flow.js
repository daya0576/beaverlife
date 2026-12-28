import { countHtml, esc, fmtBytes, recordNames } from "./format.js";
import { tableFor } from "./samples.js";

const searchIcon = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/></svg>';

function archivePlatform(source, kind) {
  if (source === "pi") return "CLI";
  if (source === "apple-mail" || source === "imessage") return "macOS";
  if (source === "rss" || source === "web" || source === "immich") return "Web";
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

function rawCounts(feed) {
  if (feed.references > 1) return countHtml(feed.references) + " references";
  if (feed.references) return "Reference";
  return countHtml(feed.count) + (feed.count === 1 ? " archive" : " archives");
}

function inputsFor(src, connections) {
  const inputs = connections.filter(p => p.source === src.source && p.flow).map(p => ({
    id: rawId(p), platform: p.platform, name: p.title, ...p.flow,
    query: new URLSearchParams({ pipeline: p.pipeline_id, platform: p.platform || "" })
  }));
  // Pi devices share a single connection. A device selection still uses its own pipeline query.
  if (src.source === "pi" && inputs.length > 1) {
    return [{
      id: "raw:pi:CLI", platform: "CLI", count: src.l0_count, references: src.l0_count,
      query: new URLSearchParams({ source: src.source, kind: "reference" })
    }];
  }
  // Older imports may have no associated connection.
  const unlinked = new Map();
  for (const archive of src.archives || []) {
    const platform = archivePlatform(src.source, archive.kind);
    if (inputs.some(input => input.platform === platform)) continue;
    const feed = unlinked.get(platform) || {
      id: `raw:${src.source}:${platform}`, platform, count: 0, bytes: 0,
      query: new URLSearchParams({ source: src.source })
    };
    feed.query.append("kind", archive.kind || "");
    feed.count += archive.count;
    if (archive.kind === "reference") feed.references = (feed.references || 0) + archive.count;
    feed.bytes += archive.bytes;
    unlinked.set(platform, feed);
  }
  return [...inputs, ...unlinked.values()];
}

function buildGraph(sources, totals, connections, { renderSourceIcon, icons, inline }) {
  const columns = [new Map(), new Map(), new Map()];
  const [raw, records] = columns;
  const views = new Map();
  for (const src of sources) {
    const inputs = inputsFor(src, connections);
    if (!inputs.length) continue;
    const showPlatform = new Set(inputs.map(feed => feed.platform)).size > 1;
    const webSource = src.source === "rss" ? "RSS" : src.source === "web" ? "Web" : "";
    for (const feed of inputs) {
      const { id, platform } = feed;
      const name = feed.name || src.title || src.source;
      const parts = webSource ? [webSource, feed.name] : [name, platform];
      const label = parts.filter(Boolean).join(" · ");
      const distinguish = webSource ? inputs.length > 1 : showPlatform;
      const heading = distinguish ? label : webSource || name;
      const size = feed.bytes ? " · " + fmtBytes(feed.bytes) : "";
      const count = rawCounts(feed);
      const reference = feed.references > 0 && feed.references === feed.count;
      raw.set(id, {
        label, title: inline ? name : label, heading: inline ? name : heading,
        icon: inline ? renderSourceIcon(src) : "", inputs: [], query: feed.query,
        type: reference ? "Reference" : "Archive",
        note: inline ? count + size : count, total: feed.count, summary: count + size,
        counts: feed.l1_by_type || src.l1_by_type || {}
      });
    }
    for (const [type, value] of Object.entries(src.l1_by_type || {})) {
      if (!value) continue;
      const id = `L1:${type}`;
      if (!records.has(id)) {
        records.set(id, {
          title: recordNames[type] || type, icon: icons[type], note: countHtml(totals[type]),
          inputs: [], type, source: src.source, total: totals[type]
        });
      }
      const node = records.get(id);
      for (const input of inputs) {
        if (raw.get(input.id).counts[type]) node.inputs.push(input.id);
      }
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
      title: id === "View:search" ? "Search index" : viewName(id),
      icon: id === "View:search" ? searchIcon : icons.Document,
      note: `${inline ? "Version " : "v"}${esc(view.version)}`, inputs: [...inputs]
    });
  }
  return columns;
}

export function dataFlow(root, options) {
  let nodes = new Map();
  let links = [];
  let selected = null;
  let connection = "";
  let pending;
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
      const u = (vertical ? b.left + b.width / 2 + inPort : b.left) - bounds.left;
      const v = (vertical ? b.top : b.top + b.height / 2 + inPort) - bounds.top;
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

  async function loadRows(body, type, scope) {
    pending?.abort();
    pending = new AbortController();
    const { signal } = pending;
    const query = new URLSearchParams(scope);
    query.set("type", type);
    const items = type === "Reference" ? "references" : type === "Archive" ? "inputs" : "records";
    body.textContent = `Loading ${items}…`;
    try {
      const rows = await options.getJson("/api/flow?" + query, { signal });
      if (signal.aborted) return;
      if (rows.length) body.replaceChildren(tableFor(type, rows));
      else body.textContent = `No ${items} found.`;
    } catch {
      if (!signal.aborted) body.textContent = `Could not load ${items}. Close and reopen this card to try again.`;
    }
  }

  function select(id, scroll = false) {
    pending?.abort();
    if (id !== selected) connection = "";
    selected = id;
    highlight(id);
    const node = nodes.get(id);
    const detail = root.querySelector(".flow-detail");
    detail.hidden = !node;
    detail.replaceChildren();
    if (!node) return;
    if (!node.type) {
      const names = keys => keys.map(key => esc(nodes.get(key).title)).join(", ");
      detail.innerHTML = `<strong>${esc(node.title)}</strong>
        <span>Built from: ${names(node.inputs)}</span>
        ${node.outputs.length ? `<span>Used by: ${names(node.outputs)}</span>` : ""}`;
      return;
    }
    detail.innerHTML = `<div class="flow-heading">
      <strong>${esc(node.title)}</strong>
      <span></span>
      </div><div class="flow-rows"></div>`;
    const body = detail.querySelector(".flow-rows");
    const inputs = node.inputs.map(key => nodes.get(key));
    const all = options.inline ? { source: node.source } : {};
    const refresh = () => {
      const input = nodes.get(connection);
      const total = input?.counts[node.type] ?? node.total;
      const count = node.query ? node.summary : countHtml(total) + (total === 1 ? " record" : " records");
      detail.querySelector(".flow-heading span").innerHTML = total > 10 ? `Latest 10 of ${count}` : count;
      loadRows(body, node.type, node.query || input?.query || all);
    };
    if (!node.query && options.inline && inputs.length === 1) {
      connection = node.inputs[0];
    } else if (!node.query) {
      if (!node.inputs.includes(connection)) connection = "";
      const filter = document.createElement("select");
      filter.setAttribute("aria-label", "Filter by connection");
      filter.add(new Option("All connections", ""));
      inputs.forEach((input, i) => filter.add(new Option(input.label, node.inputs[i])));
      filter.value = connection;
      filter.addEventListener("change", () => {
        connection = filter.value;
        refresh();
      });
      detail.querySelector(".flow-heading").append(filter);
    }
    refresh();
    if (scroll && detail.getBoundingClientRect().top > window.innerHeight - 230) {
      detail.scrollIntoView({ block: "start" });
    }
  }

  const observer = new ResizeObserver(draw);
  root.addEventListener("click", e => {
    const id = e.target.closest("[data-node]")?.dataset.node;
    if (graph && (id || graph.contains(e.target))) select(id && id !== selected ? id : null, true);
  });
  root.addEventListener("keydown", e => {
    if (graph && e.key === "Escape") select(null);
  });

  function update(sources, totals, connections) {
    // Switching a source filter must clear any highlight from the previous selection.
    pending?.abort();
    if (options.inline) selected = null;
    const columns = buildGraph(sources, totals, connections, options);
    const focused = root.contains(document.activeElement) && document.activeElement.dataset.node;
    observer.disconnect();
    nodes = new Map(columns.flatMap(column => [...column]));
    links = [];
    if (!nodes.size) {
      selected = null;
      graph = null;
      root.innerHTML = options.inline ? "" : '<div class="panel">No data imported yet. <a class="text-btn" href="/connections" data-jump>Choose a source →</a></div>';
      return;
    }
    const lanes = columns.map((column, i) => `
      <section class="flow-lane">
        <h2>${["Raw data (L0)", "Normalized records (L1)"][i] || "Derived views"}</h2>
        <div class="flow-stack">${Array.from(column, ([id, node]) => `
          <button type="button" data-node="${esc(id)}" class="flow-node"${node.query ? ` data-input="${node.type.toLowerCase()}"` : ""}>
            ${options.inline ? node.icon || "" : ""}
            <span><strong title="${esc(node.title)}">${esc(node.heading || node.title)}</strong><span>${node.note}</span></span>
          </button>`).join("") || `<span class="page-sub">${i === 1 ? "No records yet" : "No views yet"}</span>`}</div>
      </section>`).join("");
    root.innerHTML = `<div class="flow-board"><div class="flow-graph">
      <svg aria-hidden="true"></svg>${lanes}</div>
      <div class="flow-detail" aria-live="polite" hidden></div></div>`;
    graph = root.querySelector(".flow-graph");
    const svg = graph.querySelector("svg");
    for (const button of graph.querySelectorAll("[data-node]")) {
      const id = button.dataset.node;
      const node = nodes.get(id);
      node.button = button;
      node.outputs = [];
      observer.observe(button);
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
  return { update, disconnect() { pending?.abort(); observer.disconnect(); } };
}
