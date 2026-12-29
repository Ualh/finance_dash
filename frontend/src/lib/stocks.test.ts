import { test } from "node:test";
import assert from "node:assert/strict";

import { accountProfit, shownCash, unansweredLineNote, unansweredNote } from "./stocks.ts";
import type { PnlResponse, StocksResponse } from "./types.ts";

test("the account's profit is its worth less the money put in, so a deposit is not profit", () => {
  assert.deepEqual(accountProfit({ worth_chf: 10945.92, put_in_chf: 8444.67, cash_chf: 268 }), {
    put_in_chf: 8444.67,
    profit_chf: 2501.25,
  });
  assert.equal(accountProfit({ worth_chf: 10945.92, put_in_chf: null, cash_chf: 268 }), null);
  assert.equal(accountProfit({ worth_chf: null, put_in_chf: 0, cash_chf: null }), null);
});

test("cash shows only when there is some to speak of", () => {
  assert.equal(shownCash({ worth_chf: 100, put_in_chf: 0, cash_chf: 268.2 }), 268.2);
  assert.equal(shownCash({ worth_chf: 100, put_in_chf: 0, cash_chf: -40 }), -40);
  assert.equal(shownCash({ worth_chf: 100, put_in_chf: 0, cash_chf: 0.4 }), null);
  assert.equal(shownCash({ worth_chf: null, put_in_chf: 0, cash_chf: null }), null);
});

const STOCK = { asset: "VTI", conid: "VTI", name: "VANGUARD TOTAL", category: "ETF", has_logo: false, quantity: 15, worth_chf: 2000, flows: {}, unrecorded: 0 };
const HELD: StocksResponse = {
  account: { worth_chf: 2300, put_in_chf: 2000, cash_chf: 300 },
  stocks: [{ ...STOCK, cost_chf: 1400 }],
  synced_at: "2026-04-15T06:00:00+00:00",
  unanswered: false,
};

test("the page names what is unknown when a price source did not answer", () => {
  const down = { ...HELD, unanswered: true };
  assert.equal(
    unansweredNote({ ...down, account: { ...down.account, put_in_chf: null }, stocks: [{ ...STOCK, cost_chf: null }] }),
    "A price source did not answer, so what was put in and what some stocks cost are unknown: try again later."
  );
  assert.equal(
    unansweredNote({ ...down, account: { ...down.account, put_in_chf: null } }),
    "A price source did not answer, so what was put in is unknown: try again later."
  );
  assert.equal(
    unansweredNote({ ...down, stocks: [{ ...STOCK, cost_chf: null }] }),
    "A price source did not answer, so what some stocks cost is unknown: try again later."
  );
});

test("the page blames no price source when none failed or no figure shown is unknown for it", () => {
  assert.equal(unansweredNote({ ...HELD, account: { ...HELD.account, put_in_chf: null }, stocks: [{ ...STOCK, cost_chf: null }] }), null);
  assert.equal(unansweredNote({ ...HELD, unanswered: true }), null);
});

test("a line says a price source did not answer, whether it is missing or short of months, but not when the stock has no price", () => {
  const line = (status: PnlResponse["status"], unanswered?: boolean): PnlResponse => ({ asset: "VTI", status, points: [], unanswered });
  assert.match(unansweredLineNote(line("cost_unknown", true)) ?? "", /^No profit and loss line: a price source did not answer/);
  assert.match(unansweredLineNote(line("ok", true)) ?? "", /^A price source did not answer, so some months are left out/);
  assert.equal(unansweredLineNote(line("no_price", true)), null);
  assert.equal(unansweredLineNote(line("cost_unknown", false)), null);
  assert.equal(unansweredLineNote(line("cost_unknown")), null);
});
