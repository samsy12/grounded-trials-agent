import assert from "node:assert/strict";
import { test } from "node:test";

import {
  MAX_BAR, SEGMENT_GAP, addDays, fillDays, labelledColumns, niceScale, rankedBars, roundedTop, stackColumns,
  tallestColumn, timeline,
} from "../../web/lib/charts.js";

const KEYS = ["answered", "review", "other"];
const BOX = { width: 720, height: 260, left: 40, right: 12, top: 20, bottom: 28 };

test("addDays crosses months, years and leap days", () => {
  assert.equal(addDays("2026-12-31", 1), "2027-01-01");
  assert.equal(addDays("2024-02-28", 1), "2024-02-29");
  assert.equal(addDays("2026-03-01", -1), "2026-02-28");
  assert.equal(addDays("2026-11-01", 30), "2026-12-01"); // no daylight-saving slip: the math is in UTC
});

test("fillDays returns every day of the range, with zeros where the API had no row", () => {
  const rows = [{ day: "2026-12-02", answered: 3, review: 1 }, { day: "2026-12-04", answered: "2" }];
  const days = fillDays(rows, "2026-12-01", "2026-12-05", KEYS);
  assert.deepEqual(days.map((d) => d.day), ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"]);
  assert.deepEqual(days[1], { day: "2026-12-02", answered: 3, review: 1, other: 0 });
  assert.deepEqual(days[2], { day: "2026-12-03", answered: 0, review: 0, other: 0 });
  assert.equal(days[3].answered, 2);
  assert.equal(fillDays([], "2026-12-01", "2026-12-01", KEYS).length, 1);
  assert.equal(fillDays([], "2026-09-17", "2026-12-15", KEYS).length, 90);
});

test("niceScale ends on a round number with at most four whole-number steps", () => {
  assert.deepEqual(niceScale(0), { max: 1, step: 1, ticks: [0, 1] });
  assert.deepEqual(niceScale(3).ticks, [0, 1, 2, 3]);
  assert.deepEqual(niceScale(7).ticks, [0, 2, 4, 6, 8]);
  assert.deepEqual(niceScale(12).ticks, [0, 5, 10, 15]);
  assert.deepEqual(niceScale(43).ticks, [0, 20, 40, 60]);
  assert.deepEqual(niceScale(100).ticks, [0, 50, 100]);
  assert.deepEqual(niceScale(1234).ticks, [0, 500, 1000, 1500]);
  for (let value = 1; value <= 5000; value += 7) {
    const scale = niceScale(value);
    assert.ok(scale.max >= value && scale.ticks.length <= 5 && Number.isInteger(scale.step), `value ${value}`);
    assert.ok(scale.max - value < scale.step, `value ${value} leaves a whole empty step`);
  }
});

test("date labels never overlap and the latest day is always labelled", () => {
  assert.deepEqual(labelledColumns(7, 95), [0, 1, 2, 3, 4, 5, 6]);
  assert.deepEqual(labelledColumns(30, 22), [2, 5, 8, 11, 14, 17, 20, 23, 26, 29]);
  const sparse = labelledColumns(90, 7.4);
  assert.equal(sparse.at(-1), 89);
  for (let i = 1; i < sparse.length; i += 1) assert.ok((sparse[i] - sparse[i - 1]) * 7.4 >= 52);
});

test("stacked columns stay inside the plot, stand on the baseline and add up", () => {
  const days = fillDays([
    { day: "2026-12-01", answered: 4, review: 1, other: 2 },
    { day: "2026-12-02", answered: 0, review: 3, other: 0 },
    { day: "2026-12-03", answered: 9, review: 0, other: 1 },
  ], "2026-12-01", "2026-12-04", KEYS);
  const chart = stackColumns(days, KEYS, BOX);
  assert.equal(chart.scale.max, 10);
  assert.equal(chart.plot.baseline, 232);
  assert.equal(chart.columns.length, 4);

  const first = chart.columns[0];
  assert.deepEqual(first.segments.map((s) => s.key), KEYS);
  assert.equal(first.total, 7);
  assert.equal(first.segments[0].y + first.segments[0].height, chart.plot.baseline); // square on the baseline
  for (let i = 1; i < first.segments.length; i += 1) {
    const lower = first.segments[i - 1];
    const upper = first.segments[i];
    assert.equal(lower.y - (upper.y + upper.height), SEGMENT_GAP); // the surface gap between neighbours
  }
  assert.equal(first.segments.at(-1).y, first.top);
  assert.ok(Math.abs(first.top - (20 + 212 * 0.3)) < 1e-9); // 7 of 10 on a 212px plot
  assert.deepEqual(first.segments.map((s) => Boolean(s.cap)), [false, false, true]);

  assert.deepEqual(chart.columns[1].segments.map((s) => s.key), ["review"]); // zero-valued series draw nothing
  assert.equal(chart.columns[1].segments[0].cap, true);
  assert.deepEqual(chart.columns[3].segments, []);
  for (const column of chart.columns) {
    assert.ok(column.width <= MAX_BAR && column.width < column.bandWidth);
    assert.ok(column.x >= BOX.left && column.x + column.width <= BOX.width - BOX.right);
    assert.ok(column.top >= BOX.top && column.top <= chart.plot.baseline);
  }
});

test("columns stay thin and separate at 90 days on a narrow screen", () => {
  const days = fillDays([{ day: "2026-12-15", answered: 5, review: 5, other: 5 }], "2026-09-17", "2026-12-15", KEYS);
  const chart = stackColumns(days, KEYS, { ...BOX, width: 340 });
  assert.equal(chart.columns.length, 90);
  for (const column of chart.columns) assert.ok(column.width >= 2 && column.width < column.bandWidth);
  const last = chart.columns.at(-1);
  assert.ok(last.segments.every((segment) => segment.height > 0));
});

test("a segment too short for a full gap still shows", () => {
  const days = fillDays([{ day: "2026-12-01", answered: 990, review: 1, other: 1 }], "2026-12-01", "2026-12-01", KEYS);
  const segments = stackColumns(days, KEYS, BOX).columns[0].segments;
  assert.ok(segments.every((segment) => segment.height > 0));
});

test("tallestColumn finds the extreme to label, the latest on a tie, or nothing", () => {
  assert.equal(tallestColumn([{ total: 2 }, { total: 9 }, { total: 4 }]), 1);
  assert.equal(tallestColumn([{ total: 5 }, { total: 1 }, { total: 5 }]), 2);
  assert.equal(tallestColumn([{ total: 0 }, { total: 0 }]), -1);
  assert.equal(tallestColumn([]), -1);
});

test("roundedTop rounds only the data-end and never more than the bar allows", () => {
  assert.equal(roundedTop(10, 20, 16, 30), "M10 50V24Q10 20 14 20H22Q26 20 26 24V50Z");
  assert.equal(roundedTop(0, 0, 4, 30), "M0 30V2Q0 0 2 0H2Q4 0 4 2V30Z"); // radius limited by half the width
  assert.equal(roundedTop(0, 0, 20, 1.5), "M0 1.5V1.5Q0 0 1.5 0H18.5Q20 0 20 1.5V1.5Z"); // and by the height
});

test("rankedBars sorts largest first and measures each against the largest", () => {
  const bars = rankedBars([{ n: 2 }, { n: 8 }, { n: 4 }, { n: 0 }], (row) => row.n);
  assert.deepEqual(bars.map((b) => b.value), [8, 4, 2, 0]);
  assert.deepEqual(bars.map((b) => b.share), [1, 0.5, 0.25, 0]);
  assert.deepEqual(rankedBars([{ n: 1 }, { n: 3 }], (row) => row.n, { keepOrder: true }).map((b) => b.value), [1, 3]);
  assert.deepEqual(rankedBars([{ n: 0 }], (row) => row.n).map((b) => b.share), [0]);
});

test("timeline lays the steps of a run end to end", () => {
  const placed = timeline([{ duration_ms: 100 }, { duration_ms: null }, { duration_ms: 300 }]);
  assert.deepEqual(placed.map((p) => [p.start, p.length]), [[0, 0.25], [0.25, 0], [0.25, 0.75]]);
  assert.deepEqual(timeline([{ duration_ms: null }]).map((p) => [p.start, p.length]), [[0, 0]]);
});
