// Chart geometry and data shaping for the dashboard.
// Pure functions: they turn numbers into positions and never touch the page, so they are
// unit-tested under Node (tests/js). web/dashboard.js draws what they return.

const DAY_MS = 86_400_000;
export const SEGMENT_GAP = 2; // px of surface between stacked segments
export const MAX_BAR = 24; // px; a bar never fills its slot

function toUtc(isoDay) {
  const [year, month, day] = isoDay.split("-").map(Number);
  return Date.UTC(year, month - 1, day);
}

export function addDays(isoDay, count) {
  return new Date(toUtc(isoDay) + count * DAY_MS).toISOString().slice(0, 10);
}

// The API returns only days that have runs. A time axis needs every day, so the gaps become zeros.
export function fillDays(rows, since, until, keys) {
  const byDay = new Map(rows.map((row) => [row.day, row]));
  const days = [];
  for (let day = since; day <= until; day = addDays(day, 1)) {
    const row = byDay.get(day) || {};
    const filled = { day };
    for (const key of keys) filled[key] = Number(row[key]) || 0;
    days.push(filled);
  }
  return days;
}

// An axis from 0 to a round maximum with at most `maxTicks` steps of 1, 2 or 5 times a power of ten.
// Counts cannot be fractional, so the step is never below 1.
export function niceScale(maxValue, maxTicks = 4) {
  const top = Math.max(1, Number(maxValue) || 0);
  let step = 1;
  for (let power = 1; ; power *= 10) {
    const found = [1, 2, 5].map((m) => m * power).find((candidate) => Math.ceil(top / candidate) <= maxTicks);
    if (found) {
      step = found;
      break;
    }
  }
  const max = step * Math.ceil(top / step);
  const ticks = [];
  for (let tick = 0; tick <= max; tick += step) ticks.push(tick);
  return { max, step, ticks };
}

// Which columns get a date label so that labels of `labelWidth` px never touch.
// Counted back from the last column, so the most recent day is always labelled.
export function labelledColumns(count, bandWidth, labelWidth = 52) {
  const every = Math.max(1, Math.ceil(labelWidth / bandWidth));
  const chosen = [];
  for (let index = count - 1; index >= 0; index -= every) chosen.unshift(index);
  return chosen;
}

// Positions for a stacked column chart: one column per day, one segment per series.
// box = { width, height, left, right, top, bottom } in px (the last four are margins).
export function stackColumns(days, keys, box) {
  const plotWidth = box.width - box.left - box.right;
  const plotHeight = box.height - box.top - box.bottom;
  const totals = days.map((day) => keys.reduce((sum, key) => sum + day[key], 0));
  const scale = niceScale(Math.max(0, ...totals));
  const band = plotWidth / Math.max(1, days.length);
  const barWidth = Math.max(2, Math.min(MAX_BAR, Math.floor(band * 0.62)));
  const yOf = (value) => box.top + plotHeight * (1 - value / scale.max);

  const columns = days.map((day, index) => {
    const x = box.left + band * index + (band - barWidth) / 2;
    const segments = [];
    let below = 0;
    for (const key of keys) {
      const value = day[key];
      if (value > 0) {
        const bottom = yOf(below);
        const top = yOf(below + value);
        // Every segment but the lowest gives up 2px at its foot: the surface shows through
        // and separates it from its neighbour. The lowest one sits square on the baseline.
        const gap = segments.length ? Math.min(SEGMENT_GAP, Math.max(0, bottom - top - 1)) : 0;
        segments.push({ key, value, x, y: top, width: barWidth, height: bottom - top - gap });
        below += value;
      }
    }
    if (segments.length) segments[segments.length - 1].cap = true; // the data-end gets the rounded corners
    return { day: day.day, index, total: totals[index], bandX: box.left + band * index, bandWidth: band,
             x, width: barWidth, top: yOf(totals[index]), segments };
  });

  return {
    scale,
    columns,
    plot: { x: box.left, y: box.top, width: plotWidth, height: plotHeight, baseline: box.top + plotHeight },
    ticks: scale.ticks.map((value) => ({ value, y: yOf(value) })),
    labels: labelledColumns(days.length, band),
  };
}

// The tallest column, the latest one on a tie; -1 when every column is empty.
export function tallestColumn(columns) {
  let best = -1;
  columns.forEach((column, index) => {
    if (column.total > 0 && (best === -1 || column.total >= columns[best].total)) best = index;
  });
  return best;
}

// SVG path for a bar with rounded top corners and a square foot.
export function roundedTop(x, y, width, height, radius = 4) {
  const r = Math.max(0, Math.min(radius, width / 2, height));
  const f = (n) => Math.round(n * 100) / 100;
  return `M${f(x)} ${f(y + height)}V${f(y + r)}Q${f(x)} ${f(y)} ${f(x + r)} ${f(y)}H${f(x + width - r)}` +
         `Q${f(x + width)} ${f(y)} ${f(x + width)} ${f(y + r)}V${f(y + height)}Z`;
}

// Ranked bars: largest first, each with its length as a share of the largest (0 to 1).
export function rankedBars(rows, valueOf, { keepOrder = false } = {}) {
  const items = rows.map((row) => ({ row, value: Number(valueOf(row)) || 0 }));
  if (!keepOrder) items.sort((a, b) => b.value - a.value);
  const max = Math.max(0, ...items.map((item) => item.value));
  return items.map((item) => ({ ...item, share: max > 0 ? item.value / max : 0 }));
}

// Each step's place on one shared time line, laid end to end in the order they ran.
// Steps without a duration (checks, bookkeeping) take no time and sit where the previous one ended.
export function timeline(events) {
  const total = events.reduce((sum, event) => sum + (Number(event.duration_ms) || 0), 0);
  let elapsed = 0;
  return events.map((event) => {
    const duration = Number(event.duration_ms) || 0;
    const placed = { event, start: total ? elapsed / total : 0, length: total ? duration / total : 0 };
    elapsed += duration;
    return placed;
  });
}
