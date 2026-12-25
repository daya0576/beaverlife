// Only aggregate counts cross into this page. Detail rows are authored here,
// including the fields displayed when a visitor expands a row as JSON.
const { today, catalog, months } = JSON.parse(document.getElementById("demo-data").textContent);
const daily = {};
const totals = {};
for (const { source, l1_by_type } of catalog.sources) {
  totals[source] = l1_by_type;
  daily[source] = {};
  for (const [type, series] of Object.entries(months[source])) {
    const days = daily[source][type] = {};
    for (const [month, counts] of Object.entries(series)) {
      counts.forEach((count, i) => {
        if (count) days[`${month}-${String(i + 1).padStart(2, "0")}`] = count;
      });
    }
  }
}

export function prompt(src, setup) {
  const source = catalog.sources.find(s => s.source === src.source);
  const action = setup?.prompt || "Check for existing connections first.";
  return `Help me explore ${source.title} in my local Beaverlife installation. Read beaverlife welcome first. ${action} Confirm the scope with me before importing anything. Never ask for credentials in chat.`;
}

export function read(path) {
  const [route, query] = path.split("?");
  const params = new URLSearchParams(query);
  const pipe = catalog.pipelines.find(p => p.pipeline_id === params.get("pipeline") && p.platform === params.get("platform"));
  switch (route) {
    case "/api/sources": return catalog;
    case "/api/statistics": {
      const select = data => !pipe ? data : pipe.flow ? { [pipe.source]: data[pipe.source] } : {};
      return { today, dayLabel: "Snapshot day", daily: select(daily), totals: select(totals) };
    }
    case "/api/statistics/connections":
      return catalog.pipelines.filter(p => p.flow).map(({ source, platform, pipeline_id }) => ({
        platform, pipeline_id,
        counts: Object.fromEntries(Object.entries(daily[source]).map(([kind, days]) => [kind, days[params.get("day")] || 0]))
      }));
    case "/api/flow": return examples(params.get("type"), pipe?.source || params.get("source"));
    default: throw new Error("Unknown demo view");
  }
}

const names = ["Mira Vale", "Theo Moss", "Pia Lake", "Jon Reed", "Kit Snow", "Aya Hill", "Sam Pine", "Eli Day", "Noa Park", "Ren West"];
const notes = [
  ["The blue ferry", "The first boat leaves at nine. Meet by the blue gate?"],
  ["A pocket atlas", "I marked the quieter route on the foldout map."],
  ["Morning riders", "Two bikes are waiting at the north entrance."],
  ["Light on water", "The reflections came out beautifully on film."],
  ["The old pier", "They reopened the walkway this morning."],
  ["A borrowed lens", "I put the lens cap in the front pocket."],
  ["Sunday market", "The stall near the clock has fresh peaches."],
  ["A red kite", "We found a patch of grass above the dunes."],
  ["Contact sheets", "The first set of prints is ready to collect."],
  ["The last crossing", "Saved two seats on the upper deck."]
];
const archiveKinds = { "apple-mail": "mail", imessage: "chat_db", immich: "metadata", rss: "feed", wechat: "ios_manifest_zip" };

function examples(type, filter) {
  const inputs = catalog.sources.filter(s => (!filter || s.source === filter) && (type === "Archive" || s.l1_by_type[type]));
  const rows = [];
  for (let i = 0; i < notes.length && inputs.length; i++) {
    const input = inputs[i % inputs.length];
    const { source } = input;
    const time = new Date(Date.parse(today) - (i + 1) * 3750000).toISOString().replace(".000Z", "Z");
    const id = `demo-${source}-${i + 1}`;
    const name = names[i];
    const [title, text] = notes[i];
    if (type === "Archive") {
      if (i >= input.l0_count) break;
      const size = Math.floor(input.l0_bytes / input.l0_count);
      rows.push({ captured_at: time, kind: archiveKinds[source], size_bytes: size + (i ? 0 : input.l0_bytes % input.l0_count), ref: `l0:${id}` });
    } else if (type === "Message") {
      rows.push({ time, source, sender: name, thread: title, body: text });
    } else if (type === "Document") {
      rows.push({ time, source, title, text });
    } else if (type === "Media") {
      rows.push({ time, source, mime_type: i % 4 === 2 ? "video/mp4" : "image/jpeg", caption: title, external_ref: id });
    } else if (type === "Entity") {
      rows.push({ source, kind: "person", name, account: id, aliases: [name.split(" ")[0]] });
    }
  }
  return rows;
}
