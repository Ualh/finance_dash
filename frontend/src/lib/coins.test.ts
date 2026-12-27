import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";

import {
  SMALL_COIN_CHF,
  CRYPTO_VIEWS,
  COIN_ORDERS,
  knownProfit,
  orderCoins,
  orderedChange,
  readCoinOrder,
  coinAtPlaceLine,
  costedPartLine,
  heldDetail,
  knownChange,
  notSplitDetail,
  placeCoinsDetail,
  placeCostLine,
  withPlacesOfFlows,
  readCryptoView,
  sameTickerNote,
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
import { formatChange, formatMoney } from "./format.ts";
import type { CoinAtPlace, CoinPosition, CryptoPlace, HeldCoin, NotSplit, PlaceProfit } from "./types.ts";

const coin = (over: Partial<CoinPosition>): CoinPosition => ({
  asset: "BTC",
  quantity: 1,
  worth_chf: 100,
  cost_chf: 80,
  flows: {},
  unrecorded: 0,
  ...over,
});

/** Amounts as the page prints them: a no-break space after the currency. */
const nb = (text: string): string => text.replace(/CHF /g, "CHF\u00a0");

const at = (over: Partial<CoinAtPlace>): CoinAtPlace => ({
  ticker: "BTC",
  place: "binance",
  place_name: "Binance",
  quantity: 0.002,
  worth_chf: 80,
  cost_chf: null,
  costed_quantity: 0,
  costed_worth_chf: null,
  ...over,
});

const held = (over: Partial<HeldCoin>): HeldCoin => ({
  key: "BTC",
  ticker: "BTC",
  quantity: 0.002,
  worth_chf: 80,
  cost: null,
  places: [at({})],
  story: null,
  same_ticker_elsewhere: [],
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
    held({ ticker: "AAA", worth_chf: 120.5 }),
    held({ ticker: "BBB", worth_chf: SMALL_COIN_CHF }),
    held({ ticker: "CCC", worth_chf: 0.5 }),
    held({ ticker: "DDD", worth_chf: 0.25 }),
    held({ ticker: "EEE", worth_chf: null }),
  ];
  const { shown, small } = splitSmall(coins);
  assert.deepEqual(shown.map((c) => c.ticker), ["AAA", "BBB"]);
  assert.deepEqual(small, { count: 3, tickers: ["CCC", "DDD", "EEE"], worth_chf: 0.75 });
  assert.equal(splitSmall(coins.slice(0, 2)).small, null);
});

test("totals compare worth and cost only over the parts whose cost is known", () => {
  const totals = coinTotals([
    held({ worth_chf: 120.5, cost: { cost_chf: 40.25, worth_chf: 120.5, quantity: 1, whole: true } }),
    held({ worth_chf: 2480, cost: { cost_chf: 200, worth_chf: 240, quantity: 0.0039, whole: false } }),
    held({ worth_chf: 60.1, cost: null }),
  ]);
  assert.equal(totals.worth_chf, 2660.6);
  assert.equal(totals.cost_chf, 240.25);
  assert.equal(totals.change_chf, 120.25);
});

test("every bundled icon declares its size, so a phone browser draws it rather than an empty disc", () => {
  // Regression: Bitcoin's icon, the one shown without a width and height, drew as an empty disc on the phone.
  const folder = new URL("../assets/coins/", import.meta.url);
  const root = (file: string): string => /^<svg\b[^>]*>/.exec(readFileSync(new URL(file, folder), "utf8"))?.[0] ?? "";
  const unsized = readdirSync(folder)
    .filter((file) => file.endsWith(".svg"))
    .filter((file) => !/\swidth="\d/.test(root(file)) || !/\sheight="\d/.test(root(file)));
  assert.deepEqual(unsized, []);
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

test("the page opens on the coins, and on the view chosen last when one was kept", () => {
  assert.deepEqual(CRYPTO_VIEWS.map((view) => view.label), ["Coins", "Exchanges", "Wallets"]);
  assert.equal(readCryptoView(null), "coins");
  assert.equal(readCryptoView("wallets"), "wallets");
  assert.equal(readCryptoView("exchanges"), "exchanges");
  assert.equal(readCryptoView("binance"), "coins");
});

test("a coin whose whole cost is known changes in percent since that cost", () => {
  const change = knownChange(125, { cost_chf: 100, worth_chf: 125, quantity: 1, whole: true }, formatChange);
  assert.deepEqual(change, { text: "+25%", tone: "up" });
});

test("a coin whose cost is known for part of it shows that part's profit in CHF, never a percentage", () => {
  assert.deepEqual(knownChange(2480, { cost_chf: 200, worth_chf: 240, quantity: 0.0039, whole: false }, formatChange), {
    text: nb("Part +CHF 40"),
    tone: "up",
  });
  assert.deepEqual(knownChange(150, { cost_chf: 60, worth_chf: 50, quantity: 1, whole: false }, formatChange), {
    text: nb("Part −CHF 10"),
    tone: "down",
  });
});

test("a coin with no known cost or no price says so", () => {
  assert.deepEqual(knownChange(80, null, formatChange), { text: "Cost unknown", tone: "flat" });
  assert.deepEqual(knownChange(null, null, formatChange), { text: "No price", tone: "flat" });
});

test("a coin's line says how much is held and where: the place, or how many places", () => {
  assert.equal(heldDetail(held({})), "0.002 BTC · Binance");
  const three = held({ quantity: 0.062, places: [at({}), at({ place_name: "SwissBorg" }), at({ place_name: "Ledger" })] });
  assert.equal(heldDetail(three), "0.062 BTC · 3 places");
});

test("an opened coin lists each place with its quantity, worth and the cost known there", () => {
  assert.equal(coinAtPlaceLine(at({ cost_chf: 40, costed_quantity: 0.002, costed_worth_chf: 80 }), formatMoney), nb("Binance · 0.002 BTC · CHF 80 · Cost CHF 40"));
  assert.equal(coinAtPlaceLine(at({ place_name: "SwissBorg", worth_chf: null }), formatMoney), "SwissBorg · 0.002 BTC · No price · Cost unknown");
  assert.equal(
    coinAtPlaceLine(at({ place_name: "Ledger", quantity: 0.05, worth_chf: 2000, cost_chf: 50, costed_quantity: 0.0009, costed_worth_chf: 36 }), formatMoney),
    nb("Ledger · 0.05 BTC · CHF 2'000 · Cost CHF 50 of 0.0009 BTC")
  );
});

test("an opened coin with a partly known cost says which part it is", () => {
  const coin = held({ quantity: 0.062, cost: { cost_chf: 200, worth_chf: 240, quantity: 0.0039, whole: false } });
  assert.equal(costedPartLine(coin, formatMoney), nb("Cost known for 0.0039 of 0.062 BTC: Cost CHF 200 · Worth CHF 240"));
  assert.equal(costedPartLine(held({ cost: { cost_chf: 40, worth_chf: 80, quantity: 0.002, whole: true } }), formatMoney), nb("Cost CHF 40"));
  assert.equal(costedPartLine(held({}), formatMoney), null);
});

test("a ticker kept apart names where the other coin under it is held", () => {
  assert.equal(sameTickerNote(held({ ticker: "SUI", same_ticker_elsewhere: ["KuCoin"] })), "Not merged with SUI at KuCoin: one ticker can name two coins.");
  assert.equal(sameTickerNote(held({})), null);
});

test("a worth not split by coin says why", () => {
  const line = (over: Partial<NotSplit>): NotSplit => ({ place: "capital_com", name: "Capital.com", worth_chf: 10, why: "total_only", accounts: [], ...over });
  assert.equal(notSplitDetail(line({})), "Only its total");
  assert.equal(notSplitDetail(line({ accounts: ["Futures", "Earn"] })), "Futures, Earn: only their total");
  assert.equal(notSplitDetail(line({ why: "binance_rest" })), "Not split by coin");
});

test("an exchange's line counts its coins, and says when it gives only a total", () => {
  const place = (over: Partial<CryptoPlace>): CryptoPlace => ({
    key: "kucoin",
    name: "KuCoin",
    kind: "exchange",
    worth_chf: 10,
    not_split_chf: null,
    cost: null,
    coins: [at({ ticker: "ORCA" }), at({ ticker: "AKT" })],
    ...over,
  });
  assert.equal(placeCoinsDetail(place({}), formatMoney), "2 coins");
  assert.equal(placeCoinsDetail(place({ coins: [at({})] }), formatMoney), "1 coin");
  assert.equal(placeCoinsDetail(place({ coins: [], not_split_chf: 10 }), formatMoney), "Only its total");
  assert.equal(placeCoinsDetail(place({ coins: [at({})], not_split_chf: 3 }), formatMoney), nb("1 coin · CHF 3 not split by coin"));
});

test("an exchange's cost line says whether it covers all its coins", () => {
  assert.equal(placeCostLine({ cost_chf: 1062, worth_chf: 320, whole: true }, formatMoney), nb("Cost CHF 1'062"));
  assert.equal(placeCostLine({ cost_chf: 1062, worth_chf: 320, whole: false }, formatMoney), nb("Known cost CHF 1'062"));
});

test("an exchange whose flows are stored stays listed after its holdings are gone, at what it is worth", () => {
  const listed: CryptoPlace = { key: "okx", name: "OKX", kind: "exchange", worth_chf: 22, not_split_chf: null, cost: null, coins: [] };
  const profit = (key: string, name: string, worth: number | null) => ({ key, name, worth_chf: worth }) as PlaceProfit;
  const places = withPlacesOfFlows([listed], [profit("okx", "OKX", 22), profit("blofin", "BloFin", null)]);
  assert.deepEqual(places.map((place) => [place.key, place.name, place.worth_chf, place.coins.length]), [
    ["okx", "OKX", 22, 0],
    ["blofin", "BloFin", 0, 0],
  ]);
});

/** A coin worth this, its cost known (of all of it unless `whole` is false) or null. */
const costing = (ticker: string, worth: number | null, cost_chf: number | null, whole = true): HeldCoin =>
  held({
    key: ticker,
    ticker,
    worth_chf: worth,
    cost: cost_chf === null ? null : { cost_chf, worth_chf: worth ?? 0, quantity: 1, whole },
  });

const tickers = (coins: HeldCoin[]): string[] => coins.map((c) => c.ticker);
const byTicker = (c: HeldCoin): string => c.ticker;

test("the profit of a coin is that of the part whose cost is known, in CHF and against that cost", () => {
  assert.deepEqual(knownProfit(150, { cost_chf: 100, worth_chf: 150, quantity: 1, whole: true }), { chf: 50, ratio: 0.5 });
  assert.deepEqual(knownProfit(2480, { cost_chf: 200, worth_chf: 240, quantity: 0.0039, whole: false }), {
    chf: 40,
    ratio: 0.2,
  });
  assert.deepEqual(knownProfit(30, { cost_chf: 0, worth_chf: 30, quantity: 1, whole: true }), { chf: 30, ratio: null });
  assert.equal(knownProfit(80, null), null);
  assert.equal(knownProfit(null, { cost_chf: 10, worth_chf: 0, quantity: 1, whole: true }), null);
});

test("the coin order kept in the browser, or worth when none or an unknown one is kept", () => {
  assert.equal(COIN_ORDERS[0].order, "worth");
  for (const option of COIN_ORDERS) assert.equal(readCoinOrder(option.order), option.order);
  assert.equal(readCoinOrder(null), "worth");
  assert.equal(readCoinOrder("profit"), "worth");
});

const mix = [
  costing("WIN", 200, 100), // +100 CHF, +100%
  costing("BIG", 1000, 900), // +100 CHF, +11%
  costing("LOSS", 50, 150), // −100 CHF, −67%
  costing("DIP", 300, 330), // −30 CHF, −9%
  costing("NONE", 500, null),
  costing("FREE", 40, 0), // +40 CHF, no percent
  costing("ZZZ", null, null),
];

test("worth orders the coins largest first, those no market prices folded last", () => {
  const { shown, small } = orderCoins(mix, "worth", byTicker);
  assert.deepEqual(tickers(shown), ["BIG", "NONE", "DIP", "WIN", "LOSS", "FREE"]);
  assert.deepEqual(small?.tickers, ["ZZZ"]);
});

test("profit in CHF orders the known profits each way, the coins without one after them by worth", () => {
  assert.deepEqual(tickers(orderCoins(mix, "profit_chf_high", byTicker).shown), ["BIG", "WIN", "FREE", "DIP", "LOSS", "NONE"]);
  assert.deepEqual(tickers(orderCoins(mix, "profit_chf_low", byTicker).shown), ["LOSS", "DIP", "FREE", "BIG", "WIN", "NONE"]);
});

test("profit in percent orders the known ratios each way, a coin that cost nothing among those without one", () => {
  assert.deepEqual(tickers(orderCoins(mix, "profit_pct_high", byTicker).shown), ["WIN", "BIG", "DIP", "LOSS", "NONE", "FREE"]);
  assert.deepEqual(tickers(orderCoins(mix, "profit_pct_low", byTicker).shown), ["LOSS", "DIP", "BIG", "WIN", "NONE", "FREE"]);
});

test("name orders the coins by the name they show under", () => {
  const names = new Map([["WIN", "Bitcoin"], ["BIG", "ether"], ["LOSS", "Ålgo"]]);
  const { shown } = orderCoins(mix, "name", (c) => names.get(c.ticker) ?? c.ticker);
  assert.deepEqual(tickers(shown), ["LOSS", "WIN", "DIP", "BIG", "FREE", "NONE"]);
});

test("a small coin stays folded unless the profit order measures it: by a CHF profit or loss reaching the threshold, or by any percent", () => {
  const coins = [costing("BIG", 1000, 900), costing("DUST", 0.5, 0.25), costing("SUNK", 0.4, 400), costing("BARE", 0.3, null)];
  for (const order of ["worth", "name"] as const) {
    const { shown, small } = orderCoins(coins, order, byTicker);
    assert.deepEqual(tickers(shown), ["BIG"]);
    assert.deepEqual(small, { count: 3, tickers: ["DUST", "SUNK", "BARE"], worth_chf: 1.2 });
  }
  const low = orderCoins(coins, "profit_chf_low", byTicker);
  assert.deepEqual(tickers(low.shown), ["SUNK", "BIG"]);
  assert.deepEqual(low.small, { count: 2, tickers: ["DUST", "BARE"], worth_chf: 0.8 });
  assert.deepEqual(tickers(orderCoins(coins, "profit_pct_high", byTicker).shown), ["DUST", "BIG", "SUNK"]);
  assert.deepEqual(orderCoins(coins, "profit_pct_low", byTicker).small?.tickers, ["BARE"]);
  assert.equal(orderCoins(coins.slice(0, 1), "profit_chf_high", byTicker).small, null);
});

test("in a profit order a coin's change shows what it is ordered by, its part named; elsewhere as the list shows it", () => {
  const whole = costing("WIN", 200, 100);
  const part = costing("BTC", 2480, 200, false);
  part.cost = { cost_chf: 200, worth_chf: 240, quantity: 0.0039, whole: false };
  assert.deepEqual(orderedChange(whole, "profit_chf_high", formatChange), { text: nb("+CHF 100"), tone: "up" });
  assert.deepEqual(orderedChange(whole, "profit_pct_low", formatChange), { text: "+100%", tone: "up" });
  assert.deepEqual(orderedChange(part, "profit_chf_low", formatChange), { text: nb("Part +CHF 40"), tone: "up" });
  assert.deepEqual(orderedChange(part, "profit_pct_high", formatChange), { text: "Part +20%", tone: "up" });
  assert.deepEqual(orderedChange(costing("LOSS", 50, 150, false), "profit_pct_high", formatChange), {
    text: "Part −67%",
    tone: "down",
  });
  assert.deepEqual(orderedChange(whole, "worth", formatChange), { text: "+100%", tone: "up" });
  assert.deepEqual(orderedChange(part, "name", formatChange), { text: nb("Part +CHF 40"), tone: "up" });
  assert.deepEqual(orderedChange(costing("NONE", 500, null), "profit_chf_high", formatChange), { text: "Cost unknown", tone: "flat" });
  assert.deepEqual(orderedChange(costing("FREE", 40, 0), "profit_pct_high", formatChange), { text: "No cost", tone: "flat" });
});
