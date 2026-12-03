import type { CoinPosition } from "./types";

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

function signed(quantity: number): string {
  return quantity > 0 ? `+${formatQuantity(quantity)}` : formatQuantity(quantity);
}

/** "Bought +0.25 · Converted +0.375 · Withdrawn −0.5 · Not in history +0.02". */
export function storyLine(coin: CoinPosition): string {
  const parts = KINDS.filter(([kind]) => coin.flows[kind]).map(([kind, label]) => `${label} ${signed(coin.flows[kind]!)}`);
  if (coin.unrecorded !== 0) parts.push(`Not in history ${signed(coin.unrecorded)}`);
  return parts.join(" · ");
}

const cents = (amount: number): number => Math.round(amount * 100) / 100;

export interface SmallCoins {
  count: number;
  assets: string[];
  worth_chf: number;
  cost_chf: number;
}

/** Coins worth at least {@link SMALL_COIN_CHF} one by one; the rest (and coins no market prices) as one line. */
export function splitSmall(coins: CoinPosition[]): { shown: CoinPosition[]; small: SmallCoins | null } {
  const shown = coins.filter((c) => c.worth_chf !== null && c.worth_chf >= SMALL_COIN_CHF);
  const rest = coins.filter((c) => !shown.includes(c));
  if (rest.length === 0) return { shown, small: null };
  return {
    shown,
    small: {
      count: rest.length,
      assets: rest.map((c) => c.asset),
      worth_chf: cents(rest.reduce((sum, c) => sum + (c.worth_chf ?? 0), 0)),
      cost_chf: cents(rest.reduce((sum, c) => sum + (c.cost_chf ?? 0), 0)),
    },
  };
}

export interface CoinTotals {
  worth_chf: number;
  /** What the coins with a known cost cost. */
  cost_chf: number;
  /** Their worth minus that cost: coins whose cost is unknown are left out of both. */
  change_chf: number;
}

export function coinTotals(coins: CoinPosition[]): CoinTotals {
  const costed = coins.filter((c) => c.cost_chf !== null);
  const cost = costed.reduce((sum, c) => sum + c.cost_chf!, 0);
  return {
    worth_chf: cents(coins.reduce((sum, c) => sum + (c.worth_chf ?? 0), 0)),
    cost_chf: cents(cost),
    change_chf: cents(costed.reduce((sum, c) => sum + (c.worth_chf ?? 0), 0) - cost),
  };
}
