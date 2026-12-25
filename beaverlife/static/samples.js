import { fmtBytes, recordNames } from "./format.js";

const columns = {
  Archive: { captured_at: "Imported", kind: "Archive type", size_bytes: "Size", ref: "Reference" },
  Message: { time: "Time", source: "Source", sender: "Sender", thread: "Thread", body: "Body" },
  Document: { time: "Time", source: "Source", title: "Title", text: "Text" },
  Media: { time: "Time", source: "Source", mime_type: "Media type", caption: "Caption", external_ref: "Reference" },
  Entity: { source: "Source", kind: "Entity type", name: "Name", account: "Account", aliases: "Aliases" },
};

// Never fill in a historical name from the current address book. Older L1
// records can have a bare ID instead of a stored identity snapshot.
function display(value) {
  if (value == null || value === "") return "—";
  if (Array.isArray(value)) return value.map(display).join(", ") || "—";
  if (typeof value === "object") {
    if (value.id) return value.name ? `${value.name} · ${value.id}` : value.id;
    return JSON.stringify(value);
  }
  return String(value);
}

export function tableFor(type, records, caption = recordNames[type]) {
  const fields = columns[type];
  const wrapper = document.createElement("div");
  wrapper.className = "sample-scroll";
  const table = document.createElement("table");
  table.className = "samples";
  wrapper.append(table);
  table.dataset.type = type;
  if (caption) table.createCaption().textContent = caption;
  const header = table.createTHead().insertRow();
  for (const title of Object.values(fields)) {
    const th = document.createElement("th");
    th.scope = "col";
    th.textContent = title;
    header.append(th);
  }

  const body = table.createTBody();
  for (const record of records) {
    const row = body.insertRow();
    row.dataset.record = "";
    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", "false");
    for (const [index, key] of Object.keys(fields).entries()) {
      const label = index === 0 ? toggle : document.createElement("span");
      // Treat all imported content as untrusted text, including URLs and markup.
      if ((key === "time" || key === "captured_at") && record[key]?.includes("T")) {
        const stamp = document.createElement("time");
        stamp.dateTime = record[key];
        stamp.textContent = record[key].replace(/\+00:00$/, "Z").replace("T", "\n");
        label.append(stamp);
      } else if (key === "size_bytes" && record[key] != null) {
        label.textContent = fmtBytes(record[key]);
      } else {
        label.textContent = display(record[key]);
      }
      row.insertCell().append(label);
    }
    const detail = body.insertRow();
    detail.hidden = true;
    const cell = detail.insertCell();
    cell.colSpan = header.cells.length;
    row.addEventListener("click", () => {
      if (!cell.firstChild) {
        const pre = document.createElement("pre");
        pre.textContent = JSON.stringify(record, null, 2);
        cell.append(pre);
      }
      toggle.focus({ preventScroll: true });
      detail.hidden = !detail.hidden;
      toggle.setAttribute("aria-expanded", String(!detail.hidden));
    });
  }
  return wrapper;
}

export function samplePanel() {
  const panel = document.getElementById("samples");
  const title = document.getElementById("sample-title");
  const body = document.getElementById("sample-body");
  const refresh = document.getElementById("refresh-samples");
  let selection;
  let pending;

  function close() {
    pending?.abort();
    panel.hidden = true;
    body.replaceChildren();
    selection = null;
  }

  async function show(query, scroll = true) {
    pending?.abort();
    pending = new AbortController();
    const { signal } = pending;
    selection = query;
    title.textContent = ["Samples", query.day, query.source].filter(Boolean).join(" · ");
    body.textContent = "Loading samples…";
    refresh.disabled = true;
    panel.hidden = false;
    try {
      const res = await fetch("/api/samples?" + new URLSearchParams(query), { cache: "no-store", signal });
      if (!res.ok) throw new Error("Sample request failed");
      const records = await res.json();
      if (signal.aborted) return;
      body.replaceChildren();
      for (const type of Object.keys(columns)) {
        const rows = records.filter(r => r.type === type);
        if (rows.length) body.append(tableFor(type, rows));
      }
      if (!records.length) body.textContent = "No matching records.";
    } catch {
      if (!signal.aborted) body.textContent = "Could not load samples. Select Refresh to try again.";
    } finally {
      if (!signal.aborted) {
        refresh.disabled = false;
        const top = panel.getBoundingClientRect().top;
        if (scroll && (top < 0 || top > window.innerHeight - 340)) {
          panel.scrollIntoView({ block: "start" });
        }
      }
    }
  }
  refresh.addEventListener("click", () => show(selection, false));
  document.getElementById("close-samples").addEventListener("click", close);
  return { show, close };
}
