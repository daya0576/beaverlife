import { countHtml } from "./format.js";

// Dates are server-local calendar labels, not browser-local instants.
function shiftDay(day, offset) {
  const date = new Date(day + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() + offset);
  return date.toISOString().slice(0, 10);
}

function dateRange(period, today) {
  switch (period) {
    case "yesterday": return [shiftDay(today, -1), shiftDay(today, -1)];
    case "week": return [shiftDay(today, -6), today];
    case "month": return [shiftDay(today, -29), today];
    case "mtd": return [today.slice(0, 8) + "01", today];
    case "ytd": return [today.slice(0, 4) + "-01-01", today];
    case "all": return ["", ""];
    default: return [today, today];
  }
}

export function activityCalendar(samples, renderStats) {
  const period = document.getElementById("stats-period");
  const custom = document.getElementById("stats-custom");
  const start = document.getElementById("stats-from");
  const end = document.getElementById("stats-to");
  const dates = document.getElementById("stats-dates");
  const note = document.getElementById("stats-note");
  const source = document.getElementById("activity-source");
  const grid = document.getElementById("calendar");
  const year = document.getElementById("activity-year");
  const summary = document.getElementById("activity-summary");
  const buttons = [...document.querySelectorAll(".activity-types button")];
  const types = buttons.slice(1).map(btn => btn.textContent);
  const params = new URLSearchParams(location.search);
  let filter = types.includes(params.get("type")) ? params.get("type") : "All";
  let stats;
  let from, to;
  let selectedDay = "";
  let data = {};
  let overview = "";

  function draw() {
    custom.hidden = period.value !== "custom";
    dates.hidden = !custom.hidden;
    dates.textContent = !from ? "All dates" : from === to ? from : `${from} – ${to}`;
    const totals = {};
    data = {};
    for (const [id, counts] of Object.entries(stats.totals)) {
      if (source.value && source.value !== id) continue;
      for (const [type, total] of Object.entries(counts)) {
        const series = data[type] ??= {};
        if (!from) totals[type] = (totals[type] || 0) + total;
        for (const [day, count] of Object.entries(stats.daily[id]?.[type] || {})) {
          series[day] = (series[day] || 0) + count;
          if (from && day >= from && day <= to) totals[type] = (totals[type] || 0) + count;
        }
      }
    }
    renderStats(totals);
    note.textContent = from ? "Choose All time to include undated records." : "Includes records without an event date.";
    drawCalendar();
  }

  function drawCalendar() {
    buttons.forEach(btn => btn.setAttribute("aria-pressed", btn.textContent === filter));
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
    const cursor = focused || (to?.startsWith(year.value) ? to : days[0].key);
    const partial = from && (from > days[0].key || to < days.at(-1).key);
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
      const highlight = key === from && key === to ? " in-range single-day"
        : partial && key >= from && key <= to ? " in-range" : "";
      html += `<button type="button" class="day${highlight}" data-date="${key}" aria-pressed="${key === selectedDay}" data-level="${level}" style="grid-area:${row}/${col}" tabindex="${key === cursor ? 0 : -1}" title="${label}" aria-label="${label}"></button>`;
    });
    grid.innerHTML = html;
    overview = total ? `${year.value} · ${countHtml(total)} ${total === 1 ? "record" : "records"} · ${active.length} active ${active.length === 1 ? "day" : "days"}` : `No activity in ${year.value}`;
    summary.innerHTML = overview;
    if (focused) grid.querySelector('[tabindex="0"]')?.focus({ preventScroll: true });
  }

  function revealDate() {
    const scroll = grid.parentElement;
    if (!scroll.clientWidth || !stats) return;
    const target = [...grid.querySelectorAll(".in-range")].at(-1) ||
      grid.querySelector(`[data-date="${stats.today}"]`) ||
      [...grid.querySelectorAll('.day:not([data-level="0"])')].at(-1);
    if (!target) return;
    const right = target.getBoundingClientRect().right - scroll.getBoundingClientRect().right;
    if (right > 0 || right < -scroll.clientWidth + 54) scroll.scrollLeft += right + 30;
  }

  function setRange(first, last) {
    from = first;
    to = last;
    start.value = from || stats.today;
    end.value = to || stats.today;
    const target = (to || stats.today).slice(0, 4);
    if (![...year.options].some(option => option.value === target)) year.add(new Option(target, target));
    year.value = target;
  }

  function update(next, sources) {
    const first = !stats;
    const dayChanged = stats?.today !== next.today;
    const previousSource = first ? params.get("source") : source.value;
    const previousYear = year.value || params.get("year");
    stats = next;
    start.max = end.max = stats.today;
    const names = new Map(sources.map(item => [item.source, item.title]));
    for (const id of Object.keys(stats.totals)) if (!names.has(id)) names.set(id, id);
    source.replaceChildren(new Option("All sources", ""), ...[...names].map(([id, title]) => new Option(title, id)));
    if (names.has(previousSource)) source.value = previousSource;
    const available = new Set([stats.today.slice(0, 4)]);
    for (const series of Object.values(stats.daily)) {
      for (const days of Object.values(series)) {
        for (const day of Object.keys(days)) if (day <= stats.today) available.add(day.slice(0,4));
      }
    }
    year.replaceChildren(...[...available].sort().reverse().map(y => new Option(y, y)));
    if (first) {
      period.value = params.get("period") || "today";
      if (!period.value) period.value = "today";
      if (period.value === "custom") {
        start.value = params.get("from") || "";
        end.value = params.get("to") || "";
        if (start.validity.valid && end.validity.valid && start.value <= end.value) {
          from = start.value;
          to = end.value;
        } else period.value = "today";
      } else if (!params.has("period") && available.has(previousYear)) {
        period.value = stats.today.startsWith(previousYear) ? "ytd" : "custom";
        from = previousYear + "-01-01";
        to = previousYear + "-12-31";
      }
    }
    if (period.value === "custom") setRange(from, to);
    else setRange(...dateRange(period.value, stats.today));
    if (!to && available.has(previousYear)) year.value = previousYear;
    draw();
    if (dayChanged || previousYear !== year.value) revealDate();
    // Only open on entry or follow an open selection across midnight.
    if (first && document.documentElement.dataset.tab === "statistics") showSelection();
    else if (selectedDay && (selectedDay !== from || from !== to)) showSelection();
  }

  function enter() {
    if (!stats) return;
    revealDate();
    showSelection();
  }

  function applyFilters(scroll = false) {
    const url = new URL(location.href);
    url.searchParams.set("year", year.value);
    url.searchParams.set("period", period.value);
    for (const [key, value] of [["from", from], ["to", to]]) {
      if (period.value === "custom") url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    if (filter === "All") url.searchParams.delete("type");
    else url.searchParams.set("type", filter);
    if (source.value) url.searchParams.set("source", source.value);
    else url.searchParams.delete("source");
    history.replaceState(null, "", url);
    draw();
    revealDate();
    showSelection(scroll);
  }
  period.addEventListener("change", () => {
    if (period.value === "custom") setRange(from || stats.today, to || stats.today);
    else setRange(...dateRange(period.value, stats.today));
    applyFilters();
  });
  custom.addEventListener("change", event => {
    if (!event.target.validity.valid) {
      event.target.value = event.target === start ? from : to;
      return;
    }
    if (start.value > end.value) {
      if (event.target === start) end.value = start.value;
      else start.value = end.value;
    }
    setRange(start.value, end.value);
    applyFilters();
  });
  year.addEventListener("change", () => {
    if (stats.today.startsWith(year.value)) {
      period.value = "ytd";
      setRange(...dateRange("ytd", stats.today));
    } else {
      period.value = "custom";
      setRange(year.value + "-01-01", year.value + "-12-31");
    }
    applyFilters();
  });
  source.addEventListener("change", () => applyFilters());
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

  function showSelection(scroll = false) {
    clearDay();
    if (!from || from !== to) {
      samples.close();
      return;
    }
    selectedDay = from;
    grid.querySelector('[data-date="' + from + '"]')?.setAttribute("aria-pressed", "true");
    const query = { day: from };
    if (filter !== "All") query.type = filter;
    if (source.value) query.source = source.value;
    samples.show(query, scroll);
  }
  grid.addEventListener("click", event => {
    const day = event.target.dataset.date;
    if (!day) return;
    period.value = day === stats.today ? "today" : "custom";
    setRange(day, day);
    applyFilters(true);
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
  return { update, clearDay, enter };
}
