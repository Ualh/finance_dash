import { test } from "node:test";
import assert from "node:assert/strict";

import { accountProfit, shownCash } from "./stocks.ts";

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
