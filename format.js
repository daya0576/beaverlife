export const recordNames = { Message: "Messages", Document: "Documents", Media: "Media", Entity: "Entities" };

export function esc(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

export function countHtml(value) {
  const count = Number(value || 0);
  if (count < 1000) return String(count);
  const [unit, suffix] = count >= 999950 ? [1000000, "m"] : [1000, "k"];
  const label = Math.round(count * 10 / unit) / 10 + suffix;
  return '<span title="' + count.toLocaleString("en-US") + '">' + label + "</span>";
}

export function fmtBytes(bytes) {
  const b = Number(bytes || 0);
  if (b <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(units.length - 1, Math.floor(Math.log(b) / Math.log(1024)));
  const val = b / Math.pow(1024, i);
  return (i === 0 ? val.toFixed(0) : val.toFixed(val >= 10 ? 1 : 2)) + " " + units[i];
}
