import { test } from "node:test";
import assert from "node:assert/strict";

import { accountParts, assumedLine, coverageLine, formatReturn, movesLine, returnFigure, splitClosed, yearlyLine } from "./returns.ts";
import type { AccountReturn, ReturnMoves, TotalReturn } from "./types.ts";

const money = (amount: number) => `CHF ${amount}`;

const SHOP: AccountReturn = {
  key: "shop", name: "Shop", value_chf: 1200, put_in_chf: 1000, deposited_chf: 1500, withdrawn_chf: 500,
  from_own_accounts_chf: 0, since: "2018-03-02", gain_chf: 200, return_pct: 20, yearly_rate_pct: 2.3, no_yearly_rate: null, not_known: null,
  assumed: null, closed: false,
};
const TOTAL: TotalReturn = {
  put_in_chf: 1000, value_chf: 1200, gain_chf: 200, return_pct: 20, yearly_rate_pct: 2.3, no_yearly_rate: null,
  counted: 2, accounts: 5, all_value_chf: 1600, value_share_pct: 75, left_out: ["Vault", "Bank", "Fund"], assumed: [],
};

test("a return is signed to one decimal", () => {
  assert.equal(formatReturn(20), "+20.0%");
  assert.equal(formatReturn(-87.94), "−87.9%");
  assert.equal(formatReturn(0), "±0.0%");
});

test("the figure is the percent, or why there is none: never a zero in its place", () => {
  assert.deepEqual(returnFigure(SHOP), { kind: "return", text: "+20.0%", tone: "up" });
  assert.deepEqual(returnFigure({ ...SHOP, gain_chf: -50, return_pct: -5 }), { kind: "return", text: "−5.0%", tone: "down" });
  assert.deepEqual(returnFigure({ ...SHOP, gain_chf: 0, return_pct: 0 }), { kind: "return", text: "±0.0%", tone: "flat" });
  assert.deepEqual(returnFigure({ ...SHOP, put_in_chf: -100, gain_chf: 1300, return_pct: null }), {
    kind: "taken_out", text: "More taken out than put in", tone: "up",
  });
  assert.deepEqual(returnFigure({ ...SHOP, put_in_chf: null, gain_chf: null, return_pct: null, not_known: "no record" }), {
    kind: "not_known", text: "Put in: not known", tone: "flat",
  });
});

test("the total's figure follows the same rules", () => {
  assert.deepEqual(returnFigure(TOTAL), { kind: "return", text: "+20.0%", tone: "up" });
  assert.equal(returnFigure({ ...TOTAL, put_in_chf: null, gain_chf: null, return_pct: null }).kind, "not_known");
});

test("the yearly rate is said as so much a year, or why there is none", () => {
  assert.equal(yearlyLine(SHOP), "+2.3% a year");
  assert.equal(yearlyLine({ ...TOTAL, yearly_rate_pct: -4.06 }), "−4.1% a year");
  assert.equal(yearlyLine({ ...SHOP, yearly_rate_pct: null, no_yearly_rate: "the money was in for less than a year" }),
    "No yearly rate: the money was in for less than a year");
});

test("nothing is said of a yearly rate where the line already says the put in is not known", () => {
  assert.equal(yearlyLine({ ...SHOP, put_in_chf: null, yearly_rate_pct: null, no_yearly_rate: "put in not known" }), null);
});

test("the total says how many accounts and how much of the value it covers", () => {
  assert.equal(coverageLine(TOTAL, money), "Over 2 of 5 accounts: CHF 1200 of the CHF 1600 you hold (75%).");
  assert.equal(coverageLine({ ...TOTAL, counted: 0, value_chf: null, value_share_pct: null }, money),
    "No account has a known put in yet.");
});

test("the total names the accounts that rest on something assumed, and says nothing when none does", () => {
  assert.equal(assumedLine({ ...TOTAL, assumed: ["Shop", "Safe"] }),
    "Partly assumed, not proven: Shop, Safe. Open an account to see what.");
  assert.equal(assumedLine(TOTAL), null);
});

test("the closed accounts are told from the ones that can hold something", () => {
  const old = { ...SHOP, key: "old", closed: true };
  assert.deepEqual(splitClosed([SHOP, old]), { open: [SHOP], closed: [old] });
});

test("an account opens on what its return is made of", () => {
  assert.deepEqual(accountParts(SHOP), [
    { label: "Deposited", amount: 1500, signed: false },
    { label: "Taken out", amount: 500, signed: false },
    { label: "Put in", amount: 1000, signed: false },
    { label: "Value now", amount: 1200, signed: false },
    { label: "Gain", amount: 200, signed: true },
  ]);
  assert.deepEqual(accountParts({ ...SHOP, put_in_chf: null, deposited_chf: null, withdrawn_chf: null, gain_chf: null }), [
    { label: "Value now", amount: 1200, signed: false },
  ]);
});

test("the moves between the owner's accounts are told apart, and nothing is said of none", () => {
  const moves: ReturnMoves = { between_counted: 1, with_left_out: 2, unmatched: 3 };
  assert.deepEqual(movesLine(moves), [
    "1 move between these accounts counts once: neither put in nor gain.",
    "2 moves to or from an account left out count as money taken out of or put into these.",
    "3 other deposits and withdrawals match none of your other accounts, or more than one: money from or to outside these.",
  ]);
  assert.deepEqual(movesLine({ between_counted: 0, with_left_out: 0, unmatched: 1 }), [
    "1 other deposit or withdrawal matches none of your other accounts, or more than one: money from or to outside these.",
  ]);
});
