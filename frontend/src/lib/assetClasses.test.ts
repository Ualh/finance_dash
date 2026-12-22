import { test } from "node:test";
import assert from "node:assert/strict";

import { ACCOUNT_PAGE, classLabel, classShare, dashboardView, leftOutNames } from "./assetClasses.ts";
import type { DashboardResponse, SourceInfo } from "./types.ts";

const source = (name: string, assetClass: string, total: number): SourceInfo => ({
  source: name,
  label: name,
  kind: "automatic",
  as_of: "2026-12-03",
  age_days: 0,
  stale: false,
  action: "",
  total_chf: total,
  last_updated: null,
  last_sync: null,
  sync_error: false,
  sync_message: null,
  note: null,
  asset_class: assetClass,
});

const gap = (name: string) => ({ source: name, label: name, start: null, end: "2024-05-31", reason: "" });

const data: DashboardResponse = {
  total_chf: 3000,
  buckets: { available: 2000, invested: 1000, locked: 0 },
  change_since_last_month: { amount_chf: 40, since: "2026-11-30", pct: 2.7, left_out: [] },
  history: [{ month: "2026-12", date: "2026-12-03", total_chf: 3000, reconstructed: false, missing: [] }],
  history_gaps: [gap("wise")],
  classes: [
    {
      asset_class: "cash",
      total_chf: 2000,
      change_since_last_month: null,
      history: [{ month: "2026-12", date: "2026-12-03", total_chf: 2000, reconstructed: false, missing: [] }],
      history_gaps: [gap("wise")],
    },
    {
      asset_class: "crypto",
      total_chf: 1000,
      change_since_last_month: { amount_chf: -12, since: "2026-11-30", pct: -2.5, left_out: [] },
      history: [{ month: "2026-12", date: "2026-12-03", total_chf: 1000, reconstructed: false, missing: [] }],
      history_gaps: [],
    },
  ],
  spending: [],
  sources: { binance: source("binance", "crypto", 1000), wise: source("wise", "cash", 2000) },
  stale_after_days: 35,
  last_sync_at: null,
};

test("a class view keeps only that class's total, change, curve, gaps and accounts", () => {
  const crypto = dashboardView(data, "crypto");
  assert.equal(crypto.assetClass, "crypto");
  assert.equal(crypto.total_chf, 1000);
  assert.equal(crypto.change_since_last_month?.amount_chf, -12);
  assert.deepEqual(crypto.history.map((p) => p.total_chf), [1000]);
  assert.deepEqual(crypto.history_gaps, []);
  assert.deepEqual(crypto.sources.map((s) => s.source), ["binance"]);
});

test("no class, or one no account holds, shows the whole dashboard", () => {
  for (const choice of [null, "stock"]) {
    const all = dashboardView(data, choice);
    assert.equal(all.assetClass, null);
    assert.equal(all.total_chf, 3000);
    assert.equal(all.change_since_last_month?.amount_chf, 40);
    assert.deepEqual(all.history_gaps.map((g) => g.source), ["wise"]);
    assert.deepEqual(all.sources.map((s) => s.source), ["binance", "wise"]);
  }
});

test("classes read as words, and an unknown one keeps its name", () => {
  assert.equal(classLabel("crypto"), "Crypto");
  assert.equal(classLabel("real_estate"), "Real estate");
  assert.equal(classLabel("art"), "art");
});

test("a share is a whole percent, and none when it means nothing", () => {
  assert.equal(classShare(1000, 3000), 33);
  assert.equal(classShare(0, 3000), 0);
  assert.equal(classShare(100, 0), null);
  assert.equal(classShare(-200, 1000), null);
});

test("an account opens the page of what it holds or made: a trading account its trading page", () => {
  assert.deepEqual(ACCOUNT_PAGE, { binance: "/crypto", ibkr: "/stocks", capital_com: "/trading" });
});

test("the change names the accounts it leaves out by their labels", () => {
  const change = (leftOut: string[]) => ({ amount_chf: -5, since: "2026-11-30", pct: -1, left_out: leftOut });
  const sources = { bitget: { ...source("bitget", "crypto", 40), label: "Bitget" }, mexc: { ...source("mexc", "crypto", 15), label: "MEXC" },
    bybit: { ...source("bybit", "crypto", 30), label: "Bybit" } };
  assert.equal(leftOutNames(change([]), sources), null);
  assert.equal(leftOutNames(change(["mexc"]), sources), "MEXC");
  assert.equal(leftOutNames(change(["bitget", "mexc"]), sources), "Bitget and MEXC");
  assert.equal(leftOutNames(change(["bitget", "bybit", "mexc"]), sources), "Bitget, Bybit and MEXC");
  assert.equal(leftOutNames(change(["kraken"]), sources), "kraken");
});
