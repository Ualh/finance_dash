import { test } from "node:test";
import assert from "node:assert/strict";

import { SMALL_COIN_CHF, coinTotals, formatQuantity, splitSmall, storyLine } from "./coins.ts";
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
