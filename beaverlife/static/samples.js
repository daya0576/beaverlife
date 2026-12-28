import { fmtBytes } from "./format.js";

const columns = {
  Reference: { host: "Host", path: "Path" },
  Archive: { captured_at: "Captured", kind: "Type", size_bytes: "Size", ref: "Reference" },
  Message: { time: "Time", source: "Source", sender: "Sender", thread: "Thread", body: "Message" },
  Document: { time: "Time", source: "Source", title: "Title", text: "Text" },
  Media: { time: "Time", source: "Source", mime_type: "MIME type", caption: "Caption", external_ref: "Reference" },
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

export function tableFor(type, records) {
  const fields = type === "Reference" && records.some(row => row.device)
    ? { device: "Device", ...columns.Reference } : columns[type];
  const wrapper = document.createElement("div");
  wrapper.className = "sample-scroll";
  const table = document.createElement("table");
  table.className = "samples";
  wrapper.append(table);
  table.dataset.type = type;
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
      const cell = row.insertCell();
      if (type === "Reference") cell.dataset.label = fields[key];
      cell.append(label);
    }
    const detail = body.insertRow();
    detail.hidden = true;
    const cell = detail.insertCell();
    cell.colSpan = header.cells.length;
    // Keep paths selectable without toggling the record details.
    const trigger = type === "Reference" ? toggle : row;
    trigger.addEventListener("click", () => {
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
