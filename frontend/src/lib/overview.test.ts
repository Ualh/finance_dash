import { test } from "node:test";
import assert from "node:assert/strict";

import { costsFigure, coverage, formatPct, holdingLine, incomeBasis, incomeFigure, incomeLines, spendingFigure, unreadNotice } from "./overview.ts";
import type { OverviewAsset, OverviewResponse } from "./types.ts";

function overview(patch: Partial<OverviewResponse> = {}): OverviewResponse {
  return {
    as_of: "2026-12-14",
    total_chf: 0,
    assets_chf: 0,
    debts_chf: 0,
    assets: [],
    not_connected: [],
    liabilities: { debts: [] },
    expenses: { items: [], per_month_chf: null },
    passive_income: { per_month_chf: null, complete: false, left_out: [] },
    spending: { per_month_chf: null, month: null },
    coverage: { pct: null, gap_chf: null },
    ...patch,
  };
}

test("income nobody reads is unknown, not zero", () => {
  assert.deepEqual(incomeFigure(overview()), { kind: "unknown", why: "No income is read yet." });
});

test("income is a floor while something is left out, exact once nothing is", () => {
  const partial = overview({ passive_income: { per_month_chf: 12, complete: false, left_out: ["Wise"] } });
  const whole = overview({ passive_income: { per_month_chf: 12, complete: true, left_out: [] } });
  assert.deepEqual(incomeFigure(partial), { kind: "at_least", amount: 12 });
  assert.deepEqual(incomeFigure(whole), { kind: "exact", amount: 12 });
});

test("spending without a bank statement for last month is unknown", () => {
  assert.equal(spendingFigure(overview()).kind, "unknown");
  assert.deepEqual(spendingFigure(overview({ spending: { per_month_chf: 0, month: "2026-11" } })), { kind: "exact", amount: 0 });
});

test("coverage is unknown when income is, and says which side is missing", () => {
  const noIncome = coverage(overview({ spending: { per_month_chf: 2000, month: "2026-11" } }));
  assert.equal(noIncome.figure.kind, "unknown");
  assert.equal(noIncome.gap_chf, null);
  const noSpending = coverage(overview({ passive_income: { per_month_chf: 12, complete: false, left_out: [] } }));
  assert.deepEqual(noSpending.figure, { kind: "unknown", why: "No bank statement line is stored for last month." });
});

test("coverage with no spending recorded cannot be a share", () => {
  const result = coverage(
    overview({
      passive_income: { per_month_chf: 12, complete: false, left_out: [] },
      spending: { per_month_chf: 0, month: "2026-11" },
      coverage: { pct: null, gap_chf: 0 },
    })
  );
  assert.deepEqual(result.figure, { kind: "unknown", why: "No spending was recorded last month." });
});

test("a share of spending covered is at least that much while income is a floor, and its bar stops at full", () => {
  const behind = coverage(
    overview({
      passive_income: { per_month_chf: 200, complete: false, left_out: ["Wise"] },
      spending: { per_month_chf: 800, month: "2026-11" },
      coverage: { pct: 25, gap_chf: 600 },
    })
  );
  assert.deepEqual(behind, { figure: { kind: "at_least", amount: 25 }, bar: 25, covered: false, gap_chf: 600 });
  const ahead = coverage(
    overview({
      passive_income: { per_month_chf: 2000, complete: true, left_out: [] },
      spending: { per_month_chf: 800, month: "2026-11" },
      coverage: { pct: 250, gap_chf: 0 },
    })
  );
  assert.deepEqual(ahead, { figure: { kind: "exact", amount: 250 }, bar: 100, covered: true, gap_chf: 0 });
});

test("a share shows a decimal only under 10 percent", () => {
  assert.equal(formatPct(0.44), "0.4%");
  assert.equal(formatPct(9.96), "10%");
  assert.equal(formatPct(25.4), "25%");
});

test("the basis of an income says what it is and how many months it averages", () => {
  assert.equal(incomeBasis({ per_month_chf: 5, months: 1, what: "interest", note: null }), "interest, average of 1 month");
  assert.equal(incomeBasis({ per_month_chf: 5, months: 3, what: "interest", note: null }), "interest, average of 3 months");
});

test("holdings not connected are said once, in the right number", () => {
  assert.equal(unreadNotice(overview()), null);
  const one = { key: "a", label: "A", kind: "fund", what_fills_it: "", note: null };
  assert.match(unreadNotice(overview({ not_connected: [one] })) ?? "", /^1 holding is not connected/);
  assert.match(unreadNotice(overview({ not_connected: [one, one] })) ?? "", /^2 holdings are not connected/);
});

test("a wallet's line names it and gives its amount to the satoshi", () => {
  assert.equal(holdingLine({ label: "Hardware wallet", amount: 0.01234567, currency: "BTC" }), "Hardware wallet · 0.01234567 BTC");
  assert.equal(holdingLine({ label: "Hardware wallet", amount: 2, currency: "BTC" }), "Hardware wallet · 2 BTC");
});

const enteredCosts = (total: number) => ({
  items: [{ id: 1, name: "Rent", per_month_chf: total }],
  per_month_chf: total,
});

test("costs the owner entered stand in for spending, even when no bank feeds last month", () => {
  assert.deepEqual(costsFigure(overview({ expenses: enteredCosts(1250) })), { kind: "exact", amount: 1250 });
});

test("without entered costs the costs are last month's measured spending", () => {
  assert.equal(costsFigure(overview()).kind, "unknown");
  assert.deepEqual(costsFigure(overview({ spending: { per_month_chf: 800, month: "2026-11" } })), { kind: "exact", amount: 800 });
});

test("entered costs beat measured spending", () => {
  const both = overview({ expenses: enteredCosts(1250), spending: { per_month_chf: 800, month: "2026-11" } });
  assert.deepEqual(costsFigure(both), { kind: "exact", amount: 1250 });
});

test("coverage against entered costs shows the share and the monthly gap", () => {
  const result = coverage(
    overview({
      expenses: enteredCosts(1000),
      passive_income: { per_month_chf: 200, complete: true, left_out: [] },
      coverage: { pct: 20, gap_chf: 800 },
    })
  );
  assert.deepEqual(result.figure, { kind: "exact", amount: 20 });
  assert.equal(result.gap_chf, 800);
  assert.equal(result.covered, false);
});

const asset = (source: string, perMonth: number | null): OverviewAsset => ({
  source,
  label: source.toUpperCase(),
  asset_class: "cash",
  value_chf: 100,
  as_of: "2026-12-14",
  stale: false,
  income: perMonth === null ? null : { per_month_chf: perMonth, months: 3, what: "interest", note: null },
  income_note: perMonth === null ? "Not known." : null,
  holdings: [],
  note: null,
});

test("the income statement lists the sources whose income is known, the biggest first", () => {
  const lines = incomeLines(overview({ assets: [asset("wise", null), asset("binance", 4), asset("ibkr", 30)] }));
  assert.deepEqual(lines.map((line) => [line.source, line.income.per_month_chf]), [["ibkr", 30], ["binance", 4]]);
});

test("no income is listed when no source's is known", () => {
  assert.deepEqual(incomeLines(overview({ assets: [asset("wise", null)] })), []);
});
