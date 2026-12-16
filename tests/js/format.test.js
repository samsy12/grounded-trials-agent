import assert from "node:assert/strict";
import { test } from "node:test";

import {
  MISSING, formatCount, formatDateTime, formatDay, formatDayLong, formatDuration, formatInt, formatPercent, plural,
} from "../../web/lib/format.js";

test("counts are written in full below 10,000 and compactly above", () => {
  assert.equal(formatCount(0), "0");
  assert.equal(formatCount(1284), "1,284");
  assert.equal(formatCount(9999), "9,999");
  assert.equal(formatCount(10_000), "10K");
  assert.equal(formatCount(12_940), "12.9K");
  assert.equal(formatCount(254_600), "255K");
  assert.equal(formatCount(4_230_000), "4.2M");
  assert.equal(formatCount(3_100_000_000), "3.1B");
  assert.equal(formatInt(1234567.4), "1,234,567");
});

test("a count that rounds up to the next unit uses that unit", () => {
  assert.equal(formatCount(999_950), "1M");
  assert.equal(formatCount(999_499), "999K");
  assert.equal(formatCount(999_950_000), "1B");
});

test("missing or unusable numbers do not print NaN", () => {
  assert.equal(formatCount(undefined), "0");
  assert.equal(formatCount("abc"), "0");
  assert.equal(formatDuration(null), MISSING);
  assert.equal(formatDuration(undefined), MISSING);
  assert.equal(formatDuration("abc"), MISSING);
  assert.equal(formatDateTime("not a date"), MISSING);
});

test("durations pick the unit a person would say", () => {
  assert.equal(formatDuration(0), "0 ms");
  assert.equal(formatDuration(0.2), "<1 ms");
  assert.equal(formatDuration(0.5), "1 ms");
  assert.equal(formatDuration(12.4), "12 ms");
  assert.equal(formatDuration(999.4), "999 ms");
  assert.equal(formatDuration(999.6), "1.0 s");
  assert.equal(formatDuration(4210), "4.2 s");
  assert.equal(formatDuration(9949), "9.9 s");
  assert.equal(formatDuration(9960), "10 s");
  assert.equal(formatDuration(59_400), "59 s");
  assert.equal(formatDuration(59_600), "1 min");
  assert.equal(formatDuration(65_000), "1 min 5 s");
  assert.equal(formatDuration(180_000), "3 min");
});

test("a share is never rounded to 0% or 100% unless it is exactly that", () => {
  assert.equal(formatPercent(0, 50), "0%");
  assert.equal(formatPercent(50, 50), "100%");
  assert.equal(formatPercent(31, 50), "62%");
  assert.equal(formatPercent(1, 1000), "<1%");
  assert.equal(formatPercent(999, 1000), ">99%");
  assert.equal(formatPercent(1, 3), "33%");
  assert.equal(formatPercent(5, 0), MISSING);
});

test("days are read from the text, so the viewer's time zone cannot move them", () => {
  assert.equal(formatDay("2026-12-15"), "Dec 15");
  assert.equal(formatDay("2026-01-01"), "Jan 1");
  assert.equal(formatDayLong("2026-12-15"), "Tue, Dec 15, 2026");
  assert.equal(formatDayLong("2024-02-29"), "Thu, Feb 29, 2024");
});

test("timestamps are shown in UTC whatever offset they arrive with", () => {
  assert.equal(formatDateTime("2026-12-15T14:02:09.120+00:00"), "Dec 15, 14:02 UTC");
  assert.equal(formatDateTime("2026-12-15T23:30:00.000-08:00"), "Dec 16, 07:30 UTC");
});

test("plural picks the right word", () => {
  assert.equal(plural(1, "question"), "1 question");
  assert.equal(plural(0, "question"), "0 questions");
  assert.equal(plural(1200, "reply", "replies"), "1,200 replies");
});
