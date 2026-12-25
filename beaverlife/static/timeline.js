import { countHtml, esc } from "./format.js";

// A leap-year anchor keeps February 29 selectable even in non-leap years.
const anchor = (month, day) => new Date(Date.UTC(2000, month - 1, day));
const monthName = new Intl.DateTimeFormat("en", { month: "long", timeZone: "UTC" });
const weekday = new Intl.DateTimeFormat("en", { weekday: "long", timeZone: "UTC" });
const pad = value => String(value).padStart(2, "0");

export function timeline(getJson, icons) {
  const control = id => document.getElementById("timeline-" + id);
  const month = control("month"), day = control("day"), today = control("today");
  const source = control("source"), type = control("type"), years = control("years");
  const names = new Map();
  let stats, signature;
  const selected = () => `${month.value}-${day.value}`;
  for (let i = 1; i <= 12; i++) month.add(new Option(monthName.format(anchor(i, 1)), pad(i)));

  function choose(mmdd) {
    month.value = mmdd.slice(0, 2);
    const last = anchor(Number(month.value) + 1, 0).getUTCDate();
    day.replaceChildren();
    for (let i = 1; i <= last; i++) day.add(new Option(i, pad(i)));
    day.value = pad(Math.min(last, Number(mmdd.slice(3))));
    render();
  }

  function shift(delta) {
    choose(anchor(Number(month.value), Number(day.value) + delta).toISOString().slice(5, 10));
  }
  month.onchange = () => choose(selected());
  day.onchange = source.onchange = type.onchange = render;
  control("prev").onclick = () => shift(-1);
  control("next").onclick = () => shift(1);
  today.onclick = () => choose(stats.today.slice(5));

  function row(item) {
    const image = item.source === "immich" && item.type === "Media"
      ? `<img loading="lazy" src="/api/thumbnail?id=${encodeURIComponent(item.id)}" alt="" width="88" height="68">` : "";
    return `<li class="moment">
      <time>${esc(item.time)}</time>
      ${image}
      <div class="moment-body">
        <div class="moment-meta">${icons[item.type]}${esc(names.get(item.source) || item.source)}</div>
        <strong>${esc(item.title || item.type)}</strong>
        ${item.text ? `<p>${esc(item.text)}</p>` : ""}
      </div>
    </li>`;
  }

  async function load(group) {
    const list = group.querySelector("ol");
    const more = group.querySelector("button");
    const params = new URLSearchParams({ day: group.dataset.day, source: source.value,
      type: type.value, offset: list.childElementCount });
    more.disabled = true;
    more.textContent = "Loading…";
    try {
      const items = await getJson("/api/timeline?" + params);
      if (!group.isConnected) return;
      list.insertAdjacentHTML("beforeend", items.map(row).join(""));
      more.hidden = !items.length || list.childElementCount >= Number(group.dataset.count);
      more.textContent = "Show more";
    } catch {
      more.textContent = "Could not load records. Retry";
    } finally {
      more.disabled = false;
    }
  }

  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting || !entry.target.isConnected) continue;
      observer.unobserve(entry.target);
      load(entry.target);
    }
  }, { rootMargin: "300px" });
  years.addEventListener("click", event => {
    if (event.target.matches("button")) load(event.target.closest("section"));
  });
  years.addEventListener("error", event => {
    if (event.target.matches("img")) event.target.remove();
  }, true);

  function render() {
    if (!stats) return;
    today.disabled = selected() === stats.today.slice(5);
    const days = new Map();
    let total = 0;
    for (const [id, series] of Object.entries(stats.daily)) {
      if (source.value && id !== source.value) continue;
      for (const [kind, counts] of Object.entries(series)) {
        if (kind === "Entity" || (type.value && kind !== type.value)) continue;
        for (const [date, count] of Object.entries(counts)) {
          if (date.slice(5) !== selected() || date > stats.today) continue;
          days.set(date, (days.get(date) || 0) + count);
          total += count;
        }
      }
    }
    observer.disconnect();
    control("count").innerHTML = `${countHtml(total)} ${total === 1 ? "record" : "records"} · ` +
      `${countHtml(days.size)} ${days.size === 1 ? "year" : "years"}`;
    years.setAttribute("aria-busy", "false");
    years.innerHTML = [...days.keys()].sort().reverse().map(date => `
      <section class="year-group" data-day="${date}" data-count="${days.get(date)}">
        <header><h2>${date.slice(0, 4)}</h2><span>${weekday.format(new Date(date))}</span></header>
        <div class="moments">
          <ol></ol>
          <button type="button" disabled>Loading…</button>
        </div>
      </section>`).join("") || '<p class="timeline-empty">No records for this day. Try another date or filter.</p>';
    for (const group of years.querySelectorAll("section")) observer.observe(group);
  }

  function reset() {
    stats = signature = undefined;
    observer.disconnect();
    years.setAttribute("aria-busy", "true");
    years.textContent = "Loading timeline…";
    control("count").textContent = "";
    source.value = type.value = "";
    for (const el of document.querySelectorAll(".timeline-controls > *")) el.disabled = true;
  }
  reset();
  return {
    reset,
    update(next, sources) {
      const key = JSON.stringify([next, sources.map(s => [s.source, s.title, s.l0_count])]);
      if (key === signature) return;
      const followToday = !stats || selected() === stats.today.slice(5);
      stats = next;
      signature = key;
      const previous = source.value;
      names.clear();
      source.replaceChildren(new Option("All sources", ""));
      for (const s of sources) names.set(s.source, s.title);
      for (const id of Object.keys(stats.daily)) source.add(new Option(names.get(id) || id, id));
      if (stats.daily[previous]) source.value = previous;
      for (const el of document.querySelectorAll(".timeline-controls > *")) el.disabled = false;
      choose(followToday ? stats.today.slice(5) : selected());
    },
  };
}
