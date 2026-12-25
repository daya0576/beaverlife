import { countHtml, esc, recordNames } from "./format.js";

// Dates are server-local calendar labels, not browser-local instants.
function shiftDay(day, offset) {
  const date = new Date(day + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() + offset);
  return date.toISOString().slice(0, 10);
}

export function activityCalendar(icons, getJson) {
  const tab = document.getElementById("tab-statistics");
  const dateInput = document.getElementById("stats-date");
  const today = document.getElementById("stats-today");
  const metrics = document.getElementById("stats-grid");
  const connections = document.getElementById("day-summary");
  const dayTitle = document.getElementById("day-title");
  const history = document.getElementById("history-summary");
  const heading = document.getElementById("history-title");
  const source = document.getElementById("activity-source");
  const grid = document.getElementById("calendar");
  const year = document.getElementById("activity-year");
  const summary = document.getElementById("activity-summary");
  const buttons = [...document.querySelectorAll(".activity-types button")];
  const types = buttons.slice(1).map(btn => btn.value);
  let stats, signature;
  let request = 0;
  let filter = "All";
  let names = new Map();
  let data = {};
  let overview = "";

  function reset() {
    stats = signature = undefined;
    tab.setAttribute("aria-busy", "true");
    source.value = "";
    filter = "All";
    request++;
    dayTitle.textContent = "Connections";
    for (const node of [grid, connections, history, metrics, summary]) node.replaceChildren();
    heading.textContent = "On this day";
  }

  function update(next, { sources, pipelines }) {
    const key = JSON.stringify([next.today, next.daily, sources.map(s => [s.source, s.title]),
      pipelines.map(p => [p.pipeline_id, p.updated_at, p.l0_count, p.state])]);
    if (signature === key) return;
    const selected = !stats || !dateInput.validity.valid || dateInput.value === stats.today ? next.today : dateInput.value;
    const previousSource = source.value;
    names = new Map(sources.map(s => [s.source, s.title]));
    for (const id of Object.keys(next.daily)) if (!names.has(id)) names.set(id, id);
    source.replaceChildren(new Option("All sources", ""), ...[...names].map(([id, title]) => new Option(title, id)));
    if (names.has(previousSource)) source.value = previousSource;
    stats = next;
    dateInput.max = stats.today;
    const years = new Set([stats.today.slice(0, 4)]);
    for (const series of Object.values(stats.daily)) {
      for (const type of types) {
        for (const date of Object.keys(series[type] || {})) if (date <= stats.today) years.add(date.slice(0, 4));
      }
    }
    year.replaceChildren(...[...years].sort().reverse().map(y => new Option(y, y)));
    tab.setAttribute("aria-busy", "false");
    select(selected);
    signature = key;
  }

  function select(date, reveal = false) {
    const y = date.slice(0, 4);
    if (![...year.options].some(option => option.value === y)) year.add(new Option(y, y));
    year.value = y;
    dateInput.value = date;
    today.disabled = date === stats.today;
    data = Object.fromEntries(types.map(type => [type, {}]));
    const byDate = new Map();
    const columns = new Set();
    for (const [id, series] of Object.entries(stats.daily)) {
      if (source.value && source.value !== id) continue;
      for (const type of types) {
        for (const [day, count] of Object.entries(series[type] || {})) {
          if (day > stats.today) continue;
          data[type][day] = (data[type][day] || 0) + count;
          if (day.slice(5) !== date.slice(5)) continue;
          if (!byDate.has(day)) byDate.set(day, new Map());
          const row = byDate.get(day);
          row.set(id, (row.get(id) || 0) + count);
          columns.add(id);
        }
      }
    }

    // Count backwards through year boundaries, ending on the selected date.
    let streak = 0;
    for (let day = date; types.some(type => data[type][day]); day = shiftDay(day, -1)) streak++;
    metrics.innerHTML = types.map(type => `
      <div class="metric">
        <div class="metric-k prim-label">${icons[type]}${recordNames[type]}</div>
        <div class="metric-v">${countHtml(data[type][date])}</div>
      </div>`).join("") + `
      <div class="metric" title="Consecutive active days ending on ${date}">
        <div class="metric-k">Streak</div>
        <div class="metric-v">${countHtml(streak)} <small>${streak === 1 ? "day" : "days"}</small></div>
      </div>`;
    drawCalendar();
    revealDate();
    drawConnections(date, reveal);
    drawHistory(date, byDate, [...columns].sort());
  }

  async function drawConnections(date, reveal) {
    const token = ++request;
    const label = new Date(date).toLocaleDateString("en-US", { dateStyle: "long", timeZone: "UTC" });
    dayTitle.textContent = "Connections · " + label;
    connections.textContent = "Loading counts…";
    try {
      const rows = await getJson("/api/statistics/connections?day=" + date);
      if (token !== request) return;
      const visible = rows.filter(row => !source.value || row.source === source.value);
      if (!visible.length) {
        connections.textContent = "No connections yet.";
        return;
      }
      const columns = types.map(type => `<th scope="col" title="${recordNames[type]}" aria-label="${recordNames[type]}">
        ${icons[type]}<span class="type-label">${recordNames[type]}</span></th>`);
      const body = visible.map(row => {
        const name = names.get(row.source) || row.source;
        const title = row.title && row.title !== name ? name + " · " + row.title : name;
        const platform = row.platform ? `<span class="platform-tag">${esc(row.platform)}</span>` : "";
        const counts = types.map(type => row.counts[type] || 0);
        return `<tr><th scope="row">${esc(title)}${platform}</th>
          ${counts.map(n => `<td>${countHtml(n)}</td>`).join("")}
          <td>${countHtml(counts.reduce((a, b) => a + b, 0))}</td></tr>`;
      });
      connections.innerHTML = `<table aria-labelledby="day-title"><thead><tr>
        <th scope="col">Connection</th>${columns.join("")}<th scope="col">Total</th>
        </tr></thead><tbody>${body.join("")}</tbody></table>`;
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

  function drawHistory(date, byDate, ids) {
    const label = new Date(date).toLocaleDateString("en-US", {month: "long", day: "numeric", timeZone: "UTC"});
    heading.textContent = "On this day · " + label;
    if (!byDate.size) {
      history.textContent = "No activity on this date in any year.";
      return;
    }
    const rows = [...byDate.keys()].sort().reverse().map(day => {
      const counts = byDate.get(day);
      const total = [...counts.values()].reduce((a, b) => a + b, 0);
      return `<tr${date === day ? ' aria-current="date"' : ""}>
        <th scope="row"><button type="button" data-date="${day}" aria-label="Select ${day}">${day.slice(0, 4)}</button></th>
        ${ids.map(id => `<td>${countHtml(counts.get(id))}</td>`).join("")}
        ${ids.length > 1 ? `<td>${countHtml(total)}</td>` : ""}
      </tr>`;
    });
    history.innerHTML = `<table aria-labelledby="history-title"><thead><tr><th scope="col">Year</th>
      ${ids.map(id => `<th scope="col">${esc(names.get(id))}</th>`).join("")}
      ${ids.length > 1 ? '<th scope="col">Total</th>' : ""}
      </tr></thead><tbody>${rows.join("")}</tbody></table>`;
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
    const cursor = focused?.startsWith(year.value) ? focused : dateInput.value;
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
    const target = grid.querySelector('[aria-pressed="true"]');
    if (!target) return;
    const cell = target.getBoundingClientRect();
    const bounds = scroll.getBoundingClientRect();
    if (cell.right > bounds.right || cell.left < bounds.left + 36) {
      scroll.scrollLeft += cell.left - bounds.left - scroll.clientWidth / 2;
    }
  }

  new ResizeObserver(revealDate).observe(grid.parentElement);
  dateInput.addEventListener("change", () => {
    if (dateInput.validity.valid) select(dateInput.value);
    else dateInput.value = grid.querySelector('[aria-pressed="true"]').dataset.date;
  });
  today.addEventListener("click", () => select(stats.today));
  year.addEventListener("change", () => {
    let date = year.value + dateInput.value.slice(4);
    if (new Date(date).toISOString().slice(0, 10) !== date) date = year.value + "-02-28";
    select(date > stats.today ? stats.today : date);
  });
  source.addEventListener("change", () => select(dateInput.value));
  buttons.forEach(btn => btn.addEventListener("click", () => {
    filter = btn.value;
    drawCalendar();
  }));
  for (const root of [grid, history]) root.addEventListener("click", event => {
    const day = event.target.dataset.date;
    if (day) select(day, true);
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
  return { update, reset, revealDate };
}
