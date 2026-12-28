import { test } from "node:test";
import assert from "node:assert/strict";

import { betweenOwnPlaces, betweenOwnPlacesLine, explanationFigures, placeChange, placeDetail, sourceDidNotAnswer, tradingSummary, unansweredFlows, unpricedFlows, uncostedBtc, walletChange } from "./places.ts";
import type { PlaceProfit, WalletCost } from "./types.ts";

const OKX: PlaceProfit = {
  key: "okx", name: "OKX", trading: false, since: "2024-02-27", worth_chf: 20, put_in_chf: 150, deposited_chf: 150,
  withdrawn_chf: 0, profit_chf: -130, profit_at_least_chf: null, from_other_places_chf: 150, unpriced: [], unanswered: [],
  explanation: null, explanation_unanswered: false,
};
const BLOFIN: PlaceProfit = {
  ...OKX, key: "blofin", name: "BloFin", since: "2024-04-03", worth_chf: 60, put_in_chf: null, deposited_chf: 300,
  withdrawn_chf: 200, profit_chf: null, profit_at_least_chf: -40, from_other_places_chf: 80,
  unpriced: [{ coin: "OBSCURE", amount: -500, day: "2024-10-08" }],
};

test("an exchange's change is its profit, worth less what was put in", () => {
  assert.deepEqual(placeChange(OKX), { kind: "profit", amount: -130, tone: "down" });
  assert.deepEqual(placeChange({ ...OKX, profit_chf: 40 }), { kind: "profit", amount: 40, tone: "up" });
  assert.deepEqual(placeChange({ ...OKX, profit_chf: 0.2 }), { kind: "profit", amount: 0.2, tone: "flat" });
});

test("an unknown put in is never shown as zero: a floor when only a withdrawal is unpriced, otherwise unknown", () => {
  assert.deepEqual(placeChange(BLOFIN), { kind: "at_least", amount: -40, tone: "down" });
  assert.deepEqual(placeChange({ ...BLOFIN, profit_at_least_chf: null }), { kind: "unknown", tone: "flat" });
});

test("a flow no market prices is named with its direction, whatever its sign", () => {
  assert.deepEqual(unpricedFlows(BLOFIN), [{ coin: "OBSCURE", quantity: 500, direction: "withdrawn", day: "2024-10-08" }]);
  assert.deepEqual(unpricedFlows({ ...BLOFIN, unpriced: [{ coin: "ABC", amount: 5, day: "2024-10-09" }] }), [
    { coin: "ABC", quantity: 5, direction: "deposited", day: "2024-10-09" },
  ]);
  assert.deepEqual(unpricedFlows(OKX), []);
});

test("a flow a price source did not answer for is named apart from one no market prices", () => {
  const place = { ...BLOFIN, unanswered: [{ coin: "USDT", amount: 40, day: "2024-04-09" }] };
  assert.deepEqual(unansweredFlows(place), [{ coin: "USDT", quantity: 40, direction: "deposited", day: "2024-04-09" }]);
  assert.deepEqual(unpricedFlows(place).map((flow) => flow.coin), ["OBSCURE"]);
});

test("money that moved between the owner's own places is told apart", () => {
  assert.deepEqual(betweenOwnPlaces(OKX), { amount: 150, direction: "from" });
  assert.deepEqual(betweenOwnPlaces({ ...OKX, from_other_places_chf: -50 }), { amount: 50, direction: "to" });
  assert.equal(betweenOwnPlaces({ ...OKX, from_other_places_chf: 0.2 }), null);
  assert.equal(betweenOwnPlaces({ ...OKX, from_other_places_chf: null }), null);
});

test("what moved between the owner's own accounts is said to be unknown while it has no price", () => {
  const line = (moved: number | null) => betweenOwnPlacesLine({ ...OKX, from_other_places_chf: moved }, (amount) => `CHF ${amount}`);
  assert.equal(line(null), "How much of it moved between your own accounts is unknown.");
  assert.equal(line(150), "CHF 150 of it came from your other accounts.");
  assert.equal(line(-50), "CHF 50 of it went to your other accounts.");
  assert.equal(line(0), null);
});

test("the page says a price source did not answer when that leaves a figure unknown", () => {
  const down = { ...OKX, unanswered: [{ coin: "USDT", amount: 40, day: "2024-04-09" }] };
  assert.equal(sourceDidNotAnswer([OKX, down]), true);
  assert.equal(sourceDidNotAnswer([{ ...OKX, explanation_unanswered: true }]), true);
});

test("the page does not blame a price source for a coin no market lists", () => {
  assert.equal(sourceDidNotAnswer([OKX, BLOFIN]), false);
  assert.equal(sourceDidNotAnswer([]), false);
});

test("the explanation lists what the trading made and keeps unknown as unknown", () => {
  const figures = explanationFigures({
    realised_pnl_chf: 50, trading_fees_chf: -5, funding_fees_chf: -120, fills: 195,
    closed_positions: 24, liquidated_positions: 6, unexplained_chf: null,
  });
  assert.deepEqual(figures, [
    { label: "Realised profit and loss", amount: 50 },
    { label: "Trading fees", amount: -5 },
    { label: "Funding fees", amount: -120 },
    { label: "Coins still held, tokens withdrawn and exchange rates", amount: null },
  ]);
});

test("the trading summary counts closed positions and the ones liquidated", () => {
  const base = { realised_pnl_chf: 0, trading_fees_chf: 0, funding_fees_chf: 0, fills: 0, unexplained_chf: 0 };
  assert.equal(tradingSummary({ ...base, closed_positions: 24, liquidated_positions: 6 }), "24 closed positions, 6 liquidated");
  assert.equal(tradingSummary({ ...base, closed_positions: 1, liquidated_positions: 0 }), "1 closed position");
});

test("a trading account says so before what was put in and since when", () => {
  const capital: PlaceProfit = { ...OKX, key: "capital_com", name: "Capital.com", trading: true, since: "2022-08-05", put_in_chf: 238.83 };
  const detail = (place: PlaceProfit) => placeDetail(place, (amount) => `CHF ${Math.round(amount)}`, (day) => day.slice(0, 7));
  assert.equal(detail(capital), "Trading account · Put in CHF 239 · since 2022-08");
  assert.equal(detail(OKX), "Put in CHF 150 · since 2024-02");
  assert.equal(detail(BLOFIN), "Put in unknown · since 2024-04");
});

const WALLET: WalletCost = {
  key: "btc-hardware-wallet", name: "Bitcoin hardware wallet", quantity_btc: 0.001, worth_chf: 80, costed_btc: 0.0008,
  costed_worth_chf: 64, cost_chf: 40, profit_chf: 24, not_in_history_btc: 0.0001, elsewhere_btc: 0.0001,
  from_binance: [{ day: "2022-02-01", btc: 0.0009, costed_btc: 0.0008, cost_chf: 40 }],
};

test("a wallet's change is what its costed coins are worth over their cost", () => {
  assert.deepEqual(walletChange(WALLET), { kind: "profit", amount: 24, tone: "up" });
  assert.deepEqual(walletChange({ ...WALLET, profit_chf: -3 }), { kind: "profit", amount: -3, tone: "down" });
});

test("a wallet with no costed coin has an unknown change, never zero", () => {
  assert.deepEqual(walletChange({ ...WALLET, costed_worth_chf: null, cost_chf: null, profit_chf: null }), { kind: "unknown", tone: "flat" });
});

test("the bitcoin with no known cost is named by where it came from, until less than a satoshi of it is left", () => {
  assert.deepEqual(uncostedBtc(WALLET), [{ from: "not_in_history", btc: 0.0001 }, { from: "elsewhere", btc: 0.0001 }]);
  assert.deepEqual(uncostedBtc({ ...WALLET, not_in_history_btc: 0, elsewhere_btc: 0.00000001 }), [{ from: "elsewhere", btc: 0.00000001 }]);
  assert.deepEqual(uncostedBtc({ ...WALLET, not_in_history_btc: 4e-12, elsewhere_btc: 0 }), []);
});
