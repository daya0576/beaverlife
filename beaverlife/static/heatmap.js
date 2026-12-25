import { countHtml } from "./format.js";

export function activityCalendar(samples) {
  const source = document.getElementById("activity-source");
  const grid = document.getElementById("calendar");
  const year = document.getElementById("activity-year");
  const summary = document.getElementById("activity-summary");
  const buttons = [...document.querySelectorAll(".activity-types button")];
  const types = buttons.slice(1).map(btn => btn.textContent);
  const params = new URLSearchParams(location.search);
  let filter = types.includes(params.get("type")) ? params.get("type") : "All";
  let records = {};
  let selectedDay = "";
  let data = {};
  let overview = "";

  function draw() {
    buttons.forEach(btn => btn.setAttribute("aria-pressed", btn.textContent === filter));
    data = {};
    for (const [id, series] of Object.entries(records)) {
      if (source.value && source.value !== id) continue;
      for (const type of types) {
        const totals = data[type] ??= {};
        for (const [day, count] of Object.entries(series[type] || {})) {
          totals[day] = (totals[day] || 0) + count;
        }
      }
    }
    const selected = filter === "All" ? types : [filter];
    // The server has already assigned local calendar dates. Use UTC arithmetic
    // here so the browser's time zone and daylight saving cannot shift a cell.
    const first = new Date(year.value + "-01-01T00:00:00Z");
    const offset = (first.getUTCDay() + 6) % 7;
    const days = [];
    for (const date = new Date(first); date.getUTCFullYear() === first.getUTCFullYear(); date.setUTCDate(date.getUTCDate() + 1)) {
      const key = date.toISOString().slice(0, 10);
      const count = selected.reduce((sum, type) => sum + (data[type]?.[key] || 0), 0);
      days.push({ key, count });
    }
    const active = days.map(d => d.count).filter(Boolean).sort((a,b) => a-b);
    const total = active.reduce((a,b) => a+b, 0);
    // Rank non-empty days within this selection so a single spike cannot wash out the year.
    const breaks = [1,2,3,4].map(i => active[Math.floor((active.length - 1) * i / 5)]);
    const uniform = active[0] === active.at(-1);
    grid.style.setProperty("--weeks", Math.ceil((days.length + offset) / 7));
    const months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
    let html = ["Mon", "Wed", "Fri"].map((label, i) =>
      `<span style="grid-area:${2+i*2}/1">${label}</span>`).join("");
    days.forEach(({key, count}, i) => {
      const col = 2 + Math.floor((offset + i) / 7);
      const row = 2 + (offset + i) % 7;
      if (key.endsWith("-01")) {
        html += `<span style="grid-area:1/${col}/auto/span 3">${months[Number(key.slice(5,7))-1]}</span>`;
      }
      const level = !count ? 0 : uniform ? 3 : 1 + breaks.filter(b => count > b).length;
      const label = `${key}: ${count.toLocaleString("en-US")} ${count === 1 ? "record" : "records"}`;
      html += `<button type="button" class="day" data-date="${key}" aria-pressed="${key === selectedDay}" data-level="${level}" style="grid-area:${row}/${col}" tabindex="${i ? -1 : 0}" title="${label}" aria-label="${label}"></button>`;
    });
    grid.innerHTML = html;
    overview = total ? `${countHtml(total)} ${total === 1 ? "record" : "records"} · ${active.length} active ${active.length === 1 ? "day" : "days"}` : "No activity for this selection";
    summary.innerHTML = overview;
  }

  function update(next, sources) {
    records = next;
    const previousSource = source.options.length ? source.value : params.get("source");
    const names = new Map(sources.map(item => [item.source, item.title]));
    for (const id of Object.keys(records)) if (!names.has(id)) names.set(id, id);
    source.replaceChildren(new Option("All sources", ""), ...[...names].map(([id, title]) => new Option(title, id)));
    if (names.has(previousSource)) source.value = previousSource;
    const available = new Set();
    for (const series of Object.values(records)) {
      for (const days of Object.values(series)) {
        for (const day of Object.keys(days)) available.add(day.slice(0,4));
      }
    }
    const years = [...available].sort().reverse();
    if (!years.length) years.push(String(new Date().getFullYear()));
    const previous = year.value || params.get("year");
    year.replaceChildren(...years.map(y => new Option(y, y)));
    if (years.includes(previous)) year.value = previous;
    draw();
  }

  function applyFilters() {
    const url = new URL(location.href);
    url.searchParams.set("year", year.value);
    if (filter === "All") url.searchParams.delete("type");
    else url.searchParams.set("type", filter);
    if (source.value) url.searchParams.set("source", source.value);
    else url.searchParams.delete("source");
    history.replaceState(null, "", url);
    if (selectedDay && selectedDay.startsWith(year.value)) {
      showDay(selectedDay, false);
    } else {
      clearDay();
      samples.close();
    }
    draw();
  }
  year.addEventListener("change", applyFilters);
  source.addEventListener("change", applyFilters);
  buttons.forEach(btn => btn.addEventListener("click", () => {
    filter = btn.textContent;
    applyFilters();
  }));

  function detail(event) {
    const day = event.target.dataset.date;
    if (!day) return;
    const selected = filter === "All" ? types : [filter];
    summary.innerHTML = day + " · " + selected.map(type => `${type} ${countHtml(data[type]?.[day])}`).join(" · ");
  }
  grid.addEventListener("pointerover", detail);
  grid.addEventListener("focusin", detail);
  function clearDay() {
    selectedDay = "";
    grid.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
  }

  function showDay(day, scroll) {
    clearDay();
    selectedDay = day;
    grid.querySelector('[data-date="' + day + '"]')?.setAttribute("aria-pressed", "true");
    const query = { day };
    if (filter !== "All") query.type = filter;
    if (source.value) query.source = source.value;
    samples.show(query, scroll);
  }
  grid.addEventListener("click", event => {
    if (event.target.dataset.date) showDay(event.target.dataset.date, true);
  });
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
  return { update, clearDay };
}
