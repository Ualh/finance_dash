import { test } from "node:test";
import assert from "node:assert/strict";

import { daysAgo, formatCents, formatChange, formatChangeCents, formatDay, formatMoment, formatGap, formatMoneyExact, formatMonthLong, formatMonthShort, formatMonthYear, formatYear } from "./format.ts";

const strip = (s: string) => s.replace(/[\s  ’']/g, "");

test("change always carries its sign", () => {
  assert.equal(strip(formatChange(1500.4)), "+CHF1500");
  assert.equal(strip(formatChange(-200)), "−CHF200");
  assert.equal(strip(formatChange(0.2)), "±CHF0");
});

test("exact money shows centimes only when the amount has them", () => {
  assert.equal(strip(formatMoneyExact(461.45)), "CHF461.45");
  assert.equal(strip(formatMoneyExact(600)), "CHF600");
  assert.equal(strip(formatMoneyExact(1286.45, "USD")), "$1286.45");
});

test("a statement's amounts keep their cents and a change its sign", () => {
  assert.equal(strip(formatCents(12.5, "USD")), "$12.50");
  assert.equal(strip(formatCents(1237.4, "CHF")), "CHF1237.40");
  assert.equal(strip(formatChangeCents(-237.456, "USD")), "−$237.46");
  assert.equal(strip(formatChangeCents(0.03, "USD")), "+$0.03");
  assert.equal(strip(formatChangeCents(-0.004, "USD")), "±$0.00");
});

test("month labels", () => {
  assert.equal(formatMonthShort(Date.UTC(2026, 10, 1)), "Nov");
  assert.equal(formatYear(Date.UTC(2023, 0, 1)), "2023");
  assert.equal(formatMonthLong("2026-01"), "January 2026");
  assert.equal(formatMonthYear("2023-01-15"), "Jan 2023");
  assert.equal(formatMonthYear("2026-11"), "Nov 2026");
});

test("day labels show the year only when it differs", () => {
  assert.equal(formatDay("2026-06-03", 2026), "3 Jun");
  assert.equal(formatDay("2025-12-31T10:00:00+00:00", 2026), "31 Dec 2025");
});

test("moments read as today, yesterday, or a day", () => {
  const now = new Date(2026, 10, 4, 12, 0);
  assert.equal(formatMoment(new Date(2026, 10, 4, 6, 5).toISOString(), now), "today 06:05");
  assert.equal(formatMoment(new Date(2026, 10, 3, 23, 59).toISOString(), now), "yesterday 23:59");
  assert.equal(formatMoment(new Date(2026, 5, 26, 9, 0).toISOString(), now), "26 Jun");
  assert.equal(formatMoment(new Date(2025, 11, 31, 9, 0).toISOString(), now), "31 Dec 2025");
  assert.equal(daysAgo(new Date(2026, 9, 1, 8, 0).toISOString(), now), 34);
});

test("gaps read as month ranges", () => {
  const gap = (start: string | null, end: string | null) => ({ source: "x", label: "Wise", start, end, reason: "" });
  assert.equal(formatGap(gap(null, "2026-04-30")), "Wise until Apr 2026");
  assert.equal(formatGap(gap("2023-01-15", "2024-03-25")), "Wise Jan 2023 – Mar 2024");
  assert.equal(formatGap(gap("2025-12-04", null)), "Wise from Dec 2025");
  assert.equal(formatGap(gap(null, null)), "Wise");
});
