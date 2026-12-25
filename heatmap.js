import { countHtml, esc, recordNames } from "./format.js";

// Pipeline IDs can span platforms (for example, a backup and live sync).
const connectionKey = row => new URLSearchParams({
  pipeline: row.pipeline_id, platform: row.platform || ""
}).toString();

export function activityCalendar(icons, getJson, refresh) {
  const tab = document.getElementById("tab-statistics");
  const dateInput = document.getElementById("stats-date");
  const dateToggle = document.getElementById("stats-date-toggle");
  const metrics = document.getElementById("stats-grid");
  const connections = document.getElementById("day-summary");
  const dayTitle = document.getElementById("day-title");
  const connection = document.getElementById("activity-connection");
  const grid = document.getElementById("calendar");
  const year = document.getElementById("activity-year");
  const summary = document.getElementById("activity-summary");
  const buttons = [...document.querySelectorAll(".activity-types button")];
  const types = buttons.slice(1).map(btn => btn.value);
  let stats, signature;
  let request = 0;
  let filter = "All";
  let restoreFocus = "";
  let allDates = [];
  let data = {};
  let overview = "";

  function reset() {
    stats = undefined;
    connection.value = dateInput.value = "";
    year.replaceChildren();
    filter = "All";
    clearResults();
  }

  function clearResults() {
    signature = undefined;
    request++;
    tab.setAttribute("aria-busy", "true");
    for (const node of [grid, connections, metrics, summary, dayTitle]) node.replaceChildren();
  }

  function setConnections(groups, sources) {
    // Use the same groups as Connections. Feed addresses belong in the feed list only.
    allDates = Array.from(groups, ([group, [row]]) => {
      const { source, platform, flow } = row;
      const catalog = sources.get(source);
      const name = catalog?.title || source;
      const grouped = group === source;
      const title = !grouped && row.title && row.title !== name ? name + " · " + row.title : name;
      const key = grouped ? source : connectionKey(row);
      // A flow covering its entire source has no separate per-type counts.
      const counts = grouped ? catalog?.l1_by_type : flow && (flow.l1_by_type ?? catalog?.l1_by_type);
      return { key, source, platform, title, grouped, counts: counts || {} };
    });
    const previous = connection.value;
    connection.replaceChildren(new Option("All connections", ""), ...allDates.map(row =>
      new Option([row.title, row.platform].filter(Boolean).join(" · "), row.key)
    ));
    if (allDates.some(row => row.key === previous)) connection.value = previous;
  }

  function query() {
    const selected = allDates.find(row => row.key === connection.value);
    return selected && !selected.grouped ? "?" + selected.key : "";
  }

  function update(next, { pipelines }) {
    const key = JSON.stringify([connection.value, next, allDates, pipelines.map(p => [p.pipeline_id, p.updated_at, p.l0_count, p.state])]);
    if (signature === key) return;
    const selected = dateInput.value === stats?.today ? next.today : dateInput.value;
    const previousYear = year.value;
    stats = next;
    dateInput.max = stats.today;
    const groupedSource = allDates.find(row => row.key === connection.value && row.grouped)?.source;
    const values = rows => groupedSource ? [rows[groupedSource] || {}] : Object.values(rows);
    const totals = values(stats.totals);
    metrics.innerHTML = Object.keys(recordNames).map(type => `
      <div class="metric">
        <div class="metric-k prim-label">${icons[type]}${recordNames[type]}</div>
        <div class="metric-v">${countHtml(totals.reduce((sum, row) => sum + (row[type] || 0), 0))}</div>
      </div>`).join("");

    const years = new Set([stats.today.slice(0, 4)]);
    data = Object.fromEntries(types.map(type => [type, {}]));
    for (const series of values(stats.daily)) {
      for (const type of types) {
        for (const [day, count] of Object.entries(series[type] || {})) {
          if (day > stats.today) continue;
          years.add(day.slice(0, 4));
          data[type][day] = (data[type][day] || 0) + count;
        }
      }
    }
    year.replaceChildren(...[...years].sort().reverse().map(y => new Option(y, y)));
    if (years.has(previousYear)) year.value = previousYear;
    tab.setAttribute("aria-busy", "false");
    select(selected);
    signature = key;
  }

  function select(date, reveal = false) {
    if (date) {
      const y = date.slice(0, 4);
      if (![...year.options].some(option => option.value === y)) year.add(new Option(y, y));
      year.value = y;
    }
    dateInput.value = date;
    dateToggle.textContent = date ? "All dates" : stats.dayLabel || "Today";
    drawCalendar();
    revealDate();
    drawConnections(date, reveal);
  }

  async function drawConnections(date, reveal) {
    const token = ++request;
    dayTitle.textContent = date
      ? new Date(date).toLocaleDateString("en-US", { dateStyle: "long", timeZone: "UTC" })
      : "All dates";
    if (date) connections.textContent = "Loading counts…";
    try {
      const visible = allDates.filter(row => !connection.value || row.key === connection.value);
      const daily = new Map();
      if (date && visible.some(row => !row.grouped)) {
        const rows = await getJson("/api/statistics/connections?day=" + date);
        if (token !== request) return;
        for (const row of rows) daily.set(connectionKey(row), row.counts);
      }
      if (!visible.length) {
        connections.textContent = "No connections yet.";
        return;
      }
      const kinds = date ? types : Object.keys(recordNames);
      const columns = kinds.map(type => `<th scope="col" title="${recordNames[type]}" aria-label="${recordNames[type]}">
        ${icons[type]}<span class="type-label">${recordNames[type]}</span></th>`);
      const body = visible.map(row => {
        const platform = row.platform ? `<span class="platform-tag">${esc(row.platform)}</span>` : "";
        const counts = kinds.map(type => {
          if (!date) return row.counts[type] || 0;
          if (row.grouped) return stats.daily[row.source]?.[type]?.[date] || 0;
          return daily.get(row.key)?.[type] || 0;
        });
        const active = row.key === connection.value;
        return `<tr data-connection="${esc(row.key)}"><th scope="row">
          <button type="button" aria-pressed="${active}" title="${active ? "Clear connection filter" : "Filter by connection"}">${esc(row.title)}${platform}</button></th>
          ${counts.map(n => `<td>${countHtml(n)}</td>`).join("")}
          <td>${countHtml(counts.reduce((a, b) => a + b, 0))}</td></tr>`;
      });
      connections.innerHTML = `<table aria-labelledby="day-title"><thead><tr>
        <th scope="col">Connection</th>${columns.join("")}<th scope="col">Total</th>
        </tr></thead><tbody>${body.join("")}</tbody></table>`;
      if (restoreFocus) {
        connections.querySelector(`[data-connection="${CSS.escape(restoreFocus)}"] button`)?.focus({ preventScroll: true });
        restoreFocus = "";
      }
    } catch {
      if (token !== request) return;
      connections.textContent = "Could not load connection counts. Retrying…";
      signature = undefined;
    } finally {
      if (reveal && token === request && !tab.hidden) {
        connections.parentElement.scrollIntoView({ block: "nearest" });
      }
    }
  }

  function drawCalendar() {
    buttons.forEach(btn => btn.setAttribute("aria-pressed", btn.value === filter));
    const selected = filter === "All" ? types : [filter];
    // The server has already assigned local calendar dates. Use UTC arithmetic
    // here so the browser's time zone and daylight saving cannot shift a cell.
    const first = new Date(year.value + "-01-01T00:00:00Z");
    const offset = (first.getUTCDay() + 6) % 7;
    const days = [];
    for (const date = new Date(first); date.getUTCFullYear() === first.getUTCFullYear(); date.setUTCDate(date.getUTCDate() + 1)) {
      const key = date.toISOString().slice(0, 10);
      if (key > stats.today) break;
      const count = selected.reduce((sum, type) => sum + (data[type]?.[key] || 0), 0);
      days.push({ key, count });
    }
    const active = days.map(d => d.count).filter(Boolean).sort((a,b) => a-b);
    const total = active.reduce((a,b) => a+b, 0);
    const focused = grid.contains(document.activeElement) ? document.activeElement.dataset.date : null;
    const cursor = focused?.startsWith(year.value) ? focused : dateInput.value || days.at(-1)?.key;
    // Rank non-empty days within this selection so a single spike cannot wash out the year.
    const breaks = [1,2,3,4].map(i => active[Math.floor((active.length - 1) * i / 5)]);
    const uniform = active[0] === active.at(-1);
    const weeks = Math.ceil((days.length + offset) / 7);
    grid.style.setProperty("--weeks", weeks);
    const months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
    let html = ["Mon", "Wed", "Fri"].map((label, i) =>
      `<span class="weekday" style="grid-area:${2+i*2}/1">${label}</span>`).join("");
    days.forEach(({key, count}, i) => {
      const col = 2 + Math.floor((offset + i) / 7);
      const row = 2 + (offset + i) % 7;
      if (key.endsWith("-01")) {
        const position = i && col > weeks - 1 ? `${weeks + 1};justify-self:end` : `${col};justify-self:start`;
        html += `<span style="grid-area:1/${position}">${months[Number(key.slice(5,7))-1]}</span>`;
      }
      const level = !count ? 0 : uniform ? 3 : 1 + breaks.filter(b => count > b).length;
      const label = `${key}: ${count.toLocaleString("en-US")} ${count === 1 ? "record" : "records"}`;
      html += `<button type="button" class="day" data-date="${key}" aria-pressed="${key === dateInput.value}" data-level="${level}" style="grid-area:${row}/${col}" tabindex="${key === cursor ? 0 : -1}" title="${label}" aria-label="${label}"></button>`;
    });
    grid.innerHTML = html;
    overview = total ? `${year.value} · ${countHtml(total)} ${total === 1 ? "record" : "records"} · ${active.length} active ${active.length === 1 ? "day" : "days"}` : `No activity in ${year.value}`;
    summary.innerHTML = overview;
    if (focused) grid.querySelector('[tabindex="0"]')?.focus({ preventScroll: true });
  }

  function revealDate() {
    const scroll = grid.parentElement;
    if (!scroll.clientWidth || !stats) return;
    const target = grid.querySelector('[aria-pressed="true"]') || grid.querySelector('[tabindex="0"]');
    if (!target) return;
    const cell = target.getBoundingClientRect();
    const bounds = scroll.getBoundingClientRect();
    if (cell.right > bounds.right || cell.left < bounds.left + 36) {
      scroll.scrollLeft += cell.left - bounds.left - scroll.clientWidth / 2;
    }
  }

  new ResizeObserver(revealDate).observe(grid.parentElement);
  dateInput.addEventListener("keydown", event => {
    if (dateInput.showPicker && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      dateInput.showPicker();
    }
  });
  dateInput.addEventListener("change", () => {
    if (dateInput.validity.valid) select(dateInput.value);
    else dateInput.value = grid.querySelector('[aria-pressed="true"]')?.dataset.date || "";
  });
  dateToggle.addEventListener("click", () => select(dateInput.value ? "" : stats.today));
  year.addEventListener("change", () => select(""));
  function applyConnection() {
    clearResults();
    refresh();
  }
  connection.addEventListener("change", () => {
    restoreFocus = "";
    applyConnection();
  });
  connections.addEventListener("click", event => {
    const row = event.target.closest("tr[data-connection]");
    if (!row) return;
    const key = row.dataset.connection;
    restoreFocus = event.detail === 0 ? key : "";
    connection.value = connection.value === key ? "" : key;
    applyConnection();
  });
  buttons.forEach(btn => btn.addEventListener("click", () => {
    filter = btn.value;
    drawCalendar();
  }));
  grid.addEventListener("click", event => {
    const day = event.target.dataset.date;
    if (day) select(day === dateInput.value ? "" : day, true);
  });

  function detail(event) {
    const day = event.target.dataset.date;
    if (!day) return;
    const selected = filter === "All" ? types : [filter];
    summary.innerHTML = day + " · " + selected.map(type => `${recordNames[type]} ${countHtml(data[type]?.[day])}`).join(" · ");
  }
  grid.addEventListener("pointerover", detail);
  grid.addEventListener("focusin", detail);
  grid.addEventListener("pointerleave", e => {
    if (e.pointerType === "mouse") summary.innerHTML = overview;
  });
  grid.addEventListener("focusout", () => { summary.innerHTML = overview; });
  grid.addEventListener("keydown", e => {
    const delta = {ArrowUp:-1, ArrowDown:1, ArrowLeft:-7, ArrowRight:7}[e.key];
    if (!delta) return;
    e.preventDefault();
    const days = [...grid.querySelectorAll(".day")];
    const next = days[days.indexOf(e.target) + delta];
    if (next) {
      grid.querySelector('[tabindex="0"]').tabIndex = -1;
      next.tabIndex = 0;
      next.focus();
    }
  });
  return { update, reset, revealDate, setConnections, query };
}
