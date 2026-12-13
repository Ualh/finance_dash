import { test } from "node:test";
import assert from "node:assert/strict";

import {
  SMALL_COIN_CHF,
  changeSinceCost,
  coinLook,
  coinTotals,
  formatPercentChange,
  formatQuantity,
  stockDetail,
  iconsBySymbol,
  splitSmall,
  storyLine,
  toPnlCurve,
  zeroOffset,
} from "./coins.ts";
import type { CoinPosition } from "./types.ts";

const coin = (over: Partial<CoinPosition>): CoinPosition => ({
  asset: "BTC",
  quantity: 1,
  worth_chf: 100,
  cost_chf: 80,
  flows: {},
  unrecorded: 0,
  ...over,
});

test("quantities keep four significant digits below one and two decimals above", () => {
  assert.equal(formatQuantity(0.00195508), "0.001955");
  assert.equal(formatQuantity(39.048491), "39.05");
  assert.equal(formatQuantity(17441762), new Intl.NumberFormat("de-CH").format(17441762));
  assert.equal(formatQuantity(-0.04321), "−0.04321");
  assert.equal(formatQuantity(0), "0");
});

test("the story tells each way a coin moved, in order, then what the history misses", () => {
  const btc = coin({
    flows: { withdrawn: -0.5, rewards: 0.0001, bought: 0.25, deposited: 0.125, converted: 0.375 },
    unrecorded: 0.02,
  });
  assert.equal(
    storyLine(btc),
    "Bought +0.25 · Converted +0.375 · Deposited +0.125 · Rewards +0.0001 · Withdrawn −0.5 · Not in history +0.02"
  );
  assert.equal(storyLine(coin({ flows: { sold: -2 }, unrecorded: -1.5 })), "Sold −2 · Not in history −1.5");
  assert.equal(storyLine(coin({})), "");
});

test("coins under the threshold and coins without a price fold into one line", () => {
  const coins = [
    coin({ asset: "AAA", worth_chf: 120.5, cost_chf: 40 }),
    coin({ asset: "BBB", worth_chf: SMALL_COIN_CHF, cost_chf: 12 }),
    coin({ asset: "CCC", worth_chf: 0.5, cost_chf: null }),
    coin({ asset: "DDD", worth_chf: 0.25, cost_chf: 30.5 }),
    coin({ asset: "EEE", worth_chf: null, cost_chf: null }),
  ];
  const { shown, small } = splitSmall(coins);
  assert.deepEqual(shown.map((c) => c.asset), ["AAA", "BBB"]);
  assert.deepEqual(small, { count: 3, assets: ["CCC", "DDD", "EEE"], worth_chf: 0.75, cost_chf: 30.5 });
  assert.equal(splitSmall(coins.slice(0, 2)).small, null);
});

test("totals compare worth and cost only over coins whose cost is known", () => {
  const totals = coinTotals([
    coin({ worth_chf: 120.5, cost_chf: 40.25 }),
    coin({ worth_chf: 60.1, cost_chf: null }),
    coin({ worth_chf: null, cost_chf: 0 }),
  ]);
  assert.equal(totals.worth_chf, 180.6);
  assert.equal(totals.cost_chf, 40.25);
  assert.equal(totals.change_chf, 80.25);
});

test("bundled icons are found by lowercase symbol, whatever folder they sit in", () => {
  const icons = iconsBySymbol({ "../assets/coins/btc.svg": "/assets/btc-1a2b.svg", "../assets/coins/$pac.svg": "/assets/_pac.svg" });
  assert.deepEqual([...icons], [["btc", "/assets/btc-1a2b.svg"], ["$pac", "/assets/_pac.svg"]]);
});

test("a coin shows its name and icon from the set, else its symbol and first letter", () => {
  const icons = new Map([["btc", "/assets/btc.svg"]]);
  const names = new Map([["BTC", "Bitcoin"]]);
  assert.deepEqual(coinLook("BTC", icons, names), { name: "Bitcoin", icon: "/assets/btc.svg", letter: "B" });
  assert.deepEqual(coinLook("RENDER", icons, names), { name: "RENDER", icon: null, letter: "R" });
  assert.deepEqual(coinLook("CONSTRUCTOR", icons, names), { name: "CONSTRUCTOR", icon: null, letter: "C" });
});

test("percent changes keep one decimal below ten percent and a true minus sign", () => {
  assert.equal(formatPercentChange(0.651), "+65%");
  assert.equal(formatPercentChange(0.0423), "+4.2%");
  assert.equal(formatPercentChange(-0.4837), "−48%");
  assert.equal(formatPercentChange(-0.0035), "−0.4%");
  assert.equal(formatPercentChange(0.00004), "0%");
  assert.equal(formatPercentChange(0), "0%");
});

test("the change since cost is coloured by its sign, or says why there is none", () => {
  assert.deepEqual(changeSinceCost(3120.4, 1890), { text: "+65%", tone: "up" });
  assert.deepEqual(changeSinceCost(2104.75, 2390.5), { text: "−12%", tone: "down" });
  assert.deepEqual(changeSinceCost(56.9, 56.9), { text: "0%", tone: "flat" });
  assert.deepEqual(changeSinceCost(244.2, null), { text: "Cost unknown", tone: "flat" });
  assert.deepEqual(changeSinceCost(309.85, 0), { text: "No cost", tone: "flat" });
  assert.deepEqual(changeSinceCost(null, 12), { text: "No price", tone: "flat" });
});

test("profit-and-loss points sit at their month end, the last one at the sync", () => {
  const point = { worth_chf: 1, cost_chf: 1, pnl_chf: 0 };
  const curve = toPnlCurve([
    { ...point, date: "2025-10-31", now: false },
    { ...point, date: "2026-01-05T06:00:00+00:00", now: true },
  ]);
  assert.deepEqual(
    curve.map((p) => p.at),
    [Date.UTC(2025, 9, 31), Date.UTC(2026, 0, 5, 6)]
  );
  assert.equal(curve[1].now, true);
});

test("zero splits the graph where gains turn into losses", () => {
  assert.equal(zeroOffset([30, -10]), 0.75);
  assert.equal(zeroOffset([5, 0, 10]), 1);
  assert.equal(zeroOffset([-5, -1]), 0);
  assert.equal(zeroOffset([0, 0]), 0);
});

test("an IBKR stock says how many shares and what kind", () => {
  assert.equal(stockDetail(29.7572, "ETF"), "29.76 shares · ETF");
  assert.equal(stockDetail(1, "Stock"), "1 share · Stock");
  assert.equal(stockDetail(0.3102, ""), "0.3102 shares");
});
