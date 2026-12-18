import { test } from "node:test";
import assert from "node:assert/strict";

import {
  dealNotes,
  dealsLine,
  formatShare,
  instrumentLine,
  instrumentParts,
  partLines,
  putInBars,
  resultCurve,
  resultShare,
  toneOf,
  winRate,
} from "./trading.ts";
import type { InstrumentResult, TradingAnalytics } from "./types.ts";

const change = (amount: number) => `${amount > 0 ? "+" : ""}${amount.toFixed(2)}`;

const CAPITAL_COM: TradingAnalytics = {
  currency: "USD",
  first_day: "2022-08-05",
  last_day: "2025-05-01",
  deposited: 250,
  withdrawn: 0,
  put_in: 250,
  result: -237.46,
  left: 12.54,
  parts: [
    { part: "trades", amount: -226.31, items: [{ type: "TRADE", amount: -226.31, count: 59 }] },
    { part: "fees", amount: 0.03, items: [{ type: "REBATE", amount: 0.03, count: 3 }] },
    { part: "funding", amount: -42.73, items: [{ type: "SWAP", amount: -42.73, count: 1 }] },
    {
      part: "other",
      amount: 31.55,
      items: [
        { type: "CORPORATE_ACTION", amount: 31.25, count: 1 },
        { type: "TRADE_CORRECTION", amount: 0.3, count: 1 },
      ],
    },
  ],
  months: [
    { month: "2022-08", result: -10, result_so_far: -10, put_in_so_far: 250 },
    { month: "2022-09", result: 0, result_so_far: -10, put_in_so_far: 250 },
  ],
  deals: {
    deals: 57,
    wins: 25,
    losses: 29,
    closed_out: 5,
    result: -226.31,
    biggest_win: { amount: 35.73, symbol: "US100", day: "2023-01-20" },
    biggest_loss: { amount: -50.1, symbol: "BTCUSD", day: "2022-11-30" },
    left_out: 0,
  },
  instruments: [],
};

const GOLD: InstrumentResult = {
  symbol: "GOLD",
  name: "Gold",
  deals: 14,
  wins: 5,
  losses: 9,
  closed_out: 1,
  result: -97.25,
  biggest_win: { amount: 26.85, symbol: "GOLD", day: "2024-06-01" },
  biggest_loss: { amount: -30.45, symbol: "GOLD", day: "2026-04-14" },
  swaps: -24.15,
  dividends: 0,
  net: -121.4,
};

test("an amount's tone is read to the cent", () => {
  assert.equal(toneOf(0.01), "up");
  assert.equal(toneOf(-0.01), "down");
  assert.equal(toneOf(0.004), "flat");
});

test("each part of the result says what is in it, with a bar against the largest part", () => {
  const lines = partLines(CAPITAL_COM.parts, change);

  assert.deepEqual(
    lines.map((line) => [line.label, line.detail, line.tone]),
    [
      ["Trades", "59 deal closes", "down"],
      ["Fees", "3 rebates", "up"],
      ["Swaps and funding", "1 overnight swap", "down"],
      ["Other", "1 dividend adjustment +31.25 · 1 correction +0.30", "up"],
    ]
  );
  assert.equal(lines[0].width, 100);
  assert.equal(Math.round(lines[2].width), 19);
});

test("an empty part says so, a type the page does not know keeps its name, and no part has no bar", () => {
  const lines = partLines(
    [
      { part: "fees", amount: 0, items: [] },
      { part: "other", amount: 0, items: [{ type: "NEW_KIND", amount: 0, count: 2 }] },
    ],
    change
  );

  assert.deepEqual(
    lines.map((line) => [line.detail, line.width]),
    [
      ["None", 0],
      ["2 new kind", 0],
    ]
  );
});

test("the result is a share of what was put in, unknown when nothing was", () => {
  assert.equal(formatShare(resultShare(CAPITAL_COM) ?? 0), "−95%");
  assert.equal(formatShare(0.123), "+12%");
  assert.equal(formatShare(0.001), "0%");
  assert.equal(resultShare({ result: 5, put_in: 0 }), null);
});

test("put in and what is left are drawn against the larger of the two", () => {
  assert.deepEqual(putInBars({ put_in: 250, left: 12.5 }), { putIn: 100, left: 5 });
  assert.deepEqual(putInBars({ put_in: 100, left: 200 }), { putIn: 50, left: 100 });
  assert.deepEqual(putInBars({ put_in: -50, left: 10 }), { putIn: 0, left: 100 });
  assert.equal(putInBars({ put_in: 0, left: 0 }), null);
});

test("the win rate is the deals won among the deals closed", () => {
  assert.equal(winRate({ wins: 1, deals: 4 }), 0.25);
  assert.equal(winRate({ wins: 0, deals: 0 }), null);
});

test("a deal at zero is neither won nor lost", () => {
  assert.equal(dealsLine(CAPITAL_COM.deals), "57 deals · 25 won · 29 lost · 3 even");
  assert.equal(dealsLine({ ...CAPITAL_COM.deals, deals: 1, wins: 1, losses: 0 }), "1 deal · 1 won · 0 lost");
});

test("the page says when deals were left out or the trades history does not match the ledger", () => {
  assert.deepEqual(dealNotes(CAPITAL_COM, change), []);
  assert.deepEqual(dealNotes({ ...CAPITAL_COM, deals: { ...CAPITAL_COM.deals, left_out: 1 } }, change), [
    "1 row of the trades history has no amount and is left out of the deals and instruments.",
  ]);
  assert.deepEqual(dealNotes({ ...CAPITAL_COM, deals: { ...CAPITAL_COM.deals, left_out: 2, result: -200 } }, change), [
    "2 rows of the trades history have no amount and are left out of the deals and instruments.",
    "The deals of the trades history add up to -200.00, the ledger's deal closes to -226.31: the two files do not cover the same deals.",
  ]);
  assert.deepEqual(dealNotes({ ...CAPITAL_COM, parts: [], deals: { ...CAPITAL_COM.deals, result: 0 } }, change), []);
});

test("an instrument's line gives its deals, win rate, best and worst, and what its net is made of", () => {
  assert.equal(instrumentLine(GOLD, change), "14 deals · 36% won · best +26.85 · worst -30.45");
  assert.equal(instrumentParts(GOLD, change), "Deals -97.25 · Swaps -24.15");
  const allLost = { ...GOLD, deals: 1, wins: 0, losses: 1, biggest_win: null };
  assert.equal(instrumentLine(allLost, change), "1 deal · 0% won · worst -30.45");
  const allWon = { ...GOLD, deals: 1, wins: 1, losses: 0, biggest_loss: null };
  assert.equal(instrumentLine(allWon, change), "1 deal · 100% won · best +26.85");
});

test("an instrument only charged swaps or paid dividends has no closed deal", () => {
  const held = { ...GOLD, deals: 0, wins: 0, losses: 0, result: 0, biggest_win: null, biggest_loss: null, dividends: 3 };

  assert.equal(instrumentLine(held, change), "No closed deal");
  assert.equal(instrumentParts(held, change), "Swaps -24.15 · Dividends +3.00");
});

test("each month is placed at its last day", () => {
  const curve = resultCurve(CAPITAL_COM.months);

  assert.equal(new Date(curve[0].at).toISOString().slice(0, 10), "2022-08-31");
  assert.equal(new Date(curve[1].at).toISOString().slice(0, 10), "2022-09-30");
  assert.equal(curve[1].result_so_far, -10);
});
