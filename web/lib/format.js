// Number, time and date formatting for the dashboard.
// Pure functions with no DOM access, so the same file is unit-tested under Node (tests/js).

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const UNITS = [[1e9, "B"], [1e6, "M"], [1e3, "K"]];
export const MISSING = "–";

export function formatInt(value) {
  return Math.round(Number(value) || 0).toLocaleString("en-US");
}

// In full below 10,000; compact from there (12.9K, 4.2M), so a tile never overflows.
export function formatCount(value) {
  const n = Number(value) || 0;
  if (Math.abs(n) < 10_000) return formatInt(n);
  for (let i = 0; i < UNITS.length; i += 1) {
    const [size, suffix] = UNITS[i];
    if (Math.abs(n) < size) continue;
    const scaled = n / size;
    const rounded = Math.abs(scaled) >= 100 ? Math.round(scaled) : Math.round(scaled * 10) / 10;
    if (Math.abs(rounded) >= 1000 && i > 0) return `${Math.sign(n)}${UNITS[i - 1][1]}`; // 999,950 is 1M, not 1000K
    return `${rounded}${suffix}`;
  }
  return formatInt(n);
}

export function formatDuration(ms) {
  if (ms === null || ms === undefined || Number.isNaN(Number(ms))) return MISSING;
  const value = Number(ms);
  if (value > 0 && value < 0.5) return "<1 ms"; // a step that ran is never shown as taking no time
  if (value < 999.5) return `${Math.round(value)} ms`;
  if (value < 9950) return `${(value / 1000).toFixed(1)} s`;
  const seconds = Math.round(value / 1000);
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return rest ? `${minutes} min ${rest} s` : `${minutes} min`;
}

// A share as a whole percentage. Never rounds a real part down to 0% or up to 100%.
export function formatPercent(part, whole) {
  if (!whole) return MISSING;
  const percent = (Number(part) / Number(whole)) * 100;
  if (part > 0 && percent < 0.5) return "<1%";
  if (part < whole && percent >= 99.5) return ">99%";
  return `${Math.round(percent)}%`;
}

function parts(isoDay) {
  const [year, month, day] = String(isoDay).slice(0, 10).split("-").map(Number);
  return { year, month, day };
}

// "2026-12-15" -> "Dec 15". Works on the text, so the viewer's time zone cannot shift the day.
export function formatDay(isoDay) {
  const { month, day } = parts(isoDay);
  return `${MONTHS[month - 1]} ${day}`;
}

// "2026-12-15" -> "Tue, Dec 15, 2026"
export function formatDayLong(isoDay) {
  const { year, month, day } = parts(isoDay);
  const weekday = WEEKDAYS[new Date(Date.UTC(year, month - 1, day)).getUTCDay()];
  return `${weekday}, ${MONTHS[month - 1]} ${day}, ${year}`;
}

// "2026-12-15T14:02:09.120+00:00" -> "Dec 15, 14:02 UTC"
export function formatDateTime(isoTimestamp) {
  const date = new Date(isoTimestamp);
  if (Number.isNaN(date.getTime())) return MISSING;
  const two = (n) => String(n).padStart(2, "0");
  return `${MONTHS[date.getUTCMonth()]} ${date.getUTCDate()}, ${two(date.getUTCHours())}:${two(date.getUTCMinutes())} UTC`;
}

export function plural(count, one, many) {
  return `${formatInt(count)} ${Number(count) === 1 ? one : many || `${one}s`}`;
}
