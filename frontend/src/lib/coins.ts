import type { CoinAtPlace, CoinPosition, CryptoPlace, HeldCoin, KnownCost, NotSplit, PlaceProfit, PnlPoint } from "./types";

const LOCALE = "de-CH";

/** How a coin got to what is held, in the order a story is told. */
const KINDS: Array<[keyof CoinPosition["flows"], string]> = [
  ["bought", "Bought"],
  ["converted", "Converted"],
  ["deposited", "Deposited"],
  ["rewards", "Rewards"],
  ["withdrawn", "Withdrawn"],
  ["sold", "Sold"],
];

/** Coins worth less than this are folded into one line. */
export const SMALL_COIN_CHF = 1;

/** "0.00196", "39.05", "17’441’762": four significant digits below one, two decimals above. */
export function formatQuantity(quantity: number): string {
  const abs = Math.abs(quantity);
  const options: Intl.NumberFormatOptions =
    abs > 0 && abs < 1 ? { maximumSignificantDigits: 4 } : { maximumFractionDigits: 2 };
  return new Intl.NumberFormat(LOCALE, options).format(quantity).replace("-", "−");
}

/** An IBKR stock's line under its ticker: "29.76 shares · ETF", "1 share · Stock". */
export function stockDetail(quantity: number, category: string): string {
  const shares = `${formatQuantity(quantity)} ${quantity === 1 ? "share" : "shares"}`;
  return category ? `${shares} · ${category}` : shares;
}

function signed(quantity: number): string {
  return quantity > 0 ? `+${formatQuantity(quantity)}` : formatQuantity(quantity);
}

/** "Bought +0.25 · Converted +0.375 · Withdrawn −0.5 · Not in history +0.02". */
export function storyLine(coin: Pick<CoinPosition, "flows" | "unrecorded">): string {
  const parts = KINDS.filter(([kind]) => coin.flows[kind]).map(([kind, label]) => `${label} ${signed(coin.flows[kind]!)}`);
  if (coin.unrecorded !== 0) parts.push(`Not in history ${signed(coin.unrecorded)}`);
  return parts.join(" · ");
}

const cents = (amount: number): number => Math.round(amount * 100) / 100;

export interface SmallCoins {
  count: number;
  tickers: string[];
  worth_chf: number;
}

/** Coins worth at least {@link SMALL_COIN_CHF} one by one; the rest (and coins no market prices) as one line. */
export function splitSmall(coins: HeldCoin[]): { shown: HeldCoin[]; small: SmallCoins | null } {
  const shown = coins.filter((c) => c.worth_chf !== null && c.worth_chf >= SMALL_COIN_CHF);
  const rest = coins.filter((c) => !shown.includes(c));
  if (rest.length === 0) return { shown, small: null };
  return {
    shown,
    small: {
      count: rest.length,
      tickers: rest.map((c) => c.ticker),
      worth_chf: cents(rest.reduce((sum, c) => sum + (c.worth_chf ?? 0), 0)),
    },
  };
}

export interface CoinLook {
  /** "Bitcoin"; the symbol itself when the icon set does not name it. */
  name: string;
  /** The bundled icon's URL, or null when the set has none. */
  icon: string | null;
  /** Shown in a plain disc when there is no icon. */
  letter: string;
}

/** The bundled icon files by lowercase symbol: "../assets/coins/btc.svg" → "btc". */
export function iconsBySymbol(files: Record<string, string>): Map<string, string> {
  return new Map(Object.entries(files).map(([path, url]) => [path.slice(path.lastIndexOf("/") + 1, -".svg".length), url]));
}

/** How a coin shows in the list: its name and icon from the bundled set, else its symbol and first letter. */
export function coinLook(asset: string, icons: Map<string, string>, names: Map<string, string>): CoinLook {
  return { name: names.get(asset) ?? asset, icon: icons.get(asset.toLowerCase()) ?? null, letter: asset.charAt(0) };
}

export interface CoinChange {
  text: string;
  tone: "up" | "down" | "flat";
}

/** "+42%", "−4.2%", "0%": one decimal below ten percent, whole percents above. */
export function formatPercentChange(ratio: number): string {
  return new Intl.NumberFormat(LOCALE, {
    style: "percent",
    signDisplay: "exceptZero",
    maximumFractionDigits: Math.abs(ratio) < 0.1 ? 1 : 0,
  })
    .format(ratio)
    .replace("-", "−");
}

/** What a coin's worth has done since its cost, in percent; or, with nothing to compare, why. */
export function changeSinceCost(worth: number | null, cost: number | null): CoinChange {
  if (worth === null) return { text: "No price", tone: "flat" };
  if (cost === null) return { text: "Cost unknown", tone: "flat" };
  if (cost <= 0) return { text: "No cost", tone: "flat" };
  const text = formatPercentChange((worth - cost) / cost);
  return { text, tone: text.startsWith("+") ? "up" : text.startsWith("−") ? "down" : "flat" };
}

export interface CoinTotals {
  worth_chf: number;
  /** What the parts with a known cost cost. */
  cost_chf: number;
  /** Their worth minus that cost: what has no known cost is left out of both. */
  change_chf: number;
}

export function coinTotals(coins: HeldCoin[]): CoinTotals {
  const known = coins.map((c) => c.cost).filter((cost) => cost !== null);
  return {
    worth_chf: cents(coins.reduce((sum, c) => sum + (c.worth_chf ?? 0), 0)),
    cost_chf: cents(known.reduce((sum, cost) => sum + cost.cost_chf, 0)),
    change_chf: cents(known.reduce((sum, cost) => sum + cost.worth_chf - cost.cost_chf, 0)),
  };
}

/** A profit-and-loss point placed on a time axis. */
export interface PnlCurvePoint extends PnlPoint {
  /** Its moment as a UTC timestamp (ms): a month end at midnight, now at the last sync. */
  at: number;
}

export function toPnlCurve(points: PnlPoint[]): PnlCurvePoint[] {
  return points.map((point) => ({ ...point, at: Date.parse(point.now ? point.date : `${point.date}T00:00:00Z`) }));
}

/**
 * Where zero sits on the graph, as a fraction from its top: 0 when every value is at or below zero, 1
 * when every value is at or above it. The line is green above zero and red below.
 */
export function zeroOffset(values: number[]): number {
  const max = Math.max(...values);
  const min = Math.min(...values);
  if (max <= 0) return 0;
  if (min >= 0) return 1;
  return max / (max - min);
}

export type CryptoView = "coins" | "exchanges" | "wallets";

/** The switch at the top of the Crypto page, in its order; the first is where the page opens. */
export const CRYPTO_VIEWS: { view: CryptoView; label: string }[] = [
  { view: "coins", label: "Coins" },
  { view: "exchanges", label: "Exchanges" },
  { view: "wallets", label: "Wallets" },
];

/** Where the browser keeps the view last chosen, so a reload opens on it. */
export const CRYPTO_VIEW_KEY = "finance-dash:crypto-view";

/** The view kept in the browser, or the coins when none or an unknown one is kept. */
export function readCryptoView(stored: string | null): CryptoView {
  return CRYPTO_VIEWS.find((option) => option.view === stored)?.view ?? "coins";
}

function toneOf(amount: number): CoinChange["tone"] {
  const rounded = Math.round(amount);
  return rounded > 0 ? "up" : rounded < 0 ? "down" : "flat";
}

/** What the worth has done since the known cost: in percent when all of it has a cost, else that part's profit in CHF. */
export function knownChange(
  worth: number | null,
  cost: Omit<KnownCost, "quantity"> | null,
  change: (amount: number) => string
): CoinChange {
  if (worth === null || cost === null || cost.whole) return changeSinceCost(worth, cost?.cost_chf ?? null);
  const profit = cost.worth_chf - cost.cost_chf;
  return { text: `Part ${change(profit)}`, tone: toneOf(profit) };
}

/** "0.062 BTC · 3 places", "0.002 BTC · Binance". */
export function heldDetail(coin: HeldCoin): string {
  const where = coin.places.length === 1 ? coin.places[0].place_name : `${coin.places.length} places`;
  return `${formatQuantity(coin.quantity)} ${coin.ticker} · ${where}`;
}

/** "Binance · 0.002 BTC · CHF 80 · Cost CHF 40"; the cost names its part when it covers only some of the coin. */
export function coinAtPlaceLine(line: CoinAtPlace, money: (amount: number) => string): string {
  const worth = line.worth_chf === null ? "No price" : money(line.worth_chf);
  let cost = "Cost unknown";
  if (line.cost_chf !== null) {
    cost = `Cost ${money(line.cost_chf)}`;
    if (line.costed_quantity < line.quantity) cost += ` of ${formatQuantity(line.costed_quantity)} ${line.ticker}`;
  }
  return `${line.place_name} · ${formatQuantity(line.quantity)} ${line.ticker} · ${worth} · ${cost}`;
}

/** The cost behind the change: of the whole coin, or of the part it is known for; null with no known cost. */
export function costedPartLine(coin: HeldCoin, money: (amount: number) => string): string | null {
  if (coin.cost === null) return null;
  if (coin.cost.whole) return `Cost ${money(coin.cost.cost_chf)}`;
  return (
    `Cost known for ${formatQuantity(coin.cost.quantity)} of ${formatQuantity(coin.quantity)} ${coin.ticker}: ` +
    `Cost ${money(coin.cost.cost_chf)} · Worth ${money(coin.cost.worth_chf)}`
  );
}

/** Why a coin under the same ticker elsewhere is a line of its own; null when there is none. */
export function sameTickerNote(coin: HeldCoin): string | null {
  if (coin.same_ticker_elsewhere.length === 0) return null;
  return `Not merged with ${coin.ticker} at ${coin.same_ticker_elsewhere.join(", ")}: one ticker can name two coins.`;
}

/** Why a worth is not split by coin. */
export function notSplitDetail(line: NotSplit): string {
  if (line.why === "binance_rest") return "Not split by coin";
  return line.accounts.length === 0 ? "Only its total" : `${line.accounts.join(", ")}: only their total`;
}

/** "2 coins", "1 coin · CHF 3 not split by coin", "Only its total". */
export function placeCoinsDetail(place: CryptoPlace, money: (amount: number) => string): string {
  if (place.coins.length === 0) return "Only its total";
  const coins = `${place.coins.length} ${place.coins.length === 1 ? "coin" : "coins"}`;
  return place.not_split_chf === null ? coins : `${coins} · ${money(place.not_split_chf)} not split by coin`;
}

/** "Cost CHF 1’062" when the cost covers every coin of the place, "Known cost CHF 1’062" when it covers some. */
export function placeCostLine(cost: Omit<KnownCost, "quantity">, money: (amount: number) => string): string {
  return `${cost.whole ? "Cost" : "Known cost"} ${money(cost.cost_chf)}`;
}

/** The places holding crypto, then each exchange whose flows are stored but that holds nothing now, so its put in and
 * profit stay shown; such a place is worth what its holdings say, nothing when it has none. */
export function withPlacesOfFlows(places: CryptoPlace[], profits: PlaceProfit[]): CryptoPlace[] {
  const listed = new Set(places.map((place) => place.key));
  const emptied = profits
    .filter((profit) => !listed.has(profit.key))
    .map((profit): CryptoPlace => ({
      key: profit.key,
      name: profit.name,
      kind: "exchange",
      worth_chf: profit.worth_chf ?? 0,
      not_split_chf: null,
      cost: null,
      coins: [],
    }));
  return [...places, ...emptied];
}
