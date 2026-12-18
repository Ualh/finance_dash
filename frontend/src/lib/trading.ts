import type { DealFigures, InstrumentResult, TradingAnalytics, TradingMonth, TradingPart } from "./types";

/** How an amount reads: above zero, below, or nothing to the cent. */
export type Tone = "up" | "down" | "flat";

/** An amount in whole cents, as a statement gives it. */
function cents(amount: number): number {
  return Math.round(amount * 100);
}

export function toneOf(amount: number): Tone {
  const rounded = cents(amount);
  return rounded > 0 ? "up" : rounded < 0 ? "down" : "flat";
}

/** The parts that are there, joined as one line: "a · b". */
function joinParts(parts: Array<string | null>): string {
  return parts.filter((part) => part !== null).join(" · ");
}

const PART_LABELS: Record<TradingPart["part"], string> = {
  trades: "Trades",
  fees: "Fees",
  funding: "Swaps and funding",
  other: "Other",
};

/** A ledger movement type in words, one and many; a type the page does not know keeps its own name. */
const MOVEMENTS: Record<string, [string, string]> = {
  TRADE: ["deal close", "deal closes"],
  REBATE: ["rebate", "rebates"],
  SWAP: ["overnight swap", "overnight swaps"],
  CORPORATE_ACTION: ["dividend adjustment", "dividend adjustments"],
  TRADE_CORRECTION: ["correction", "corrections"],
};

function counted(count: number, [one, many]: [string, string]): string {
  return `${count} ${count === 1 ? one : many}`;
}

function movementPhrase(type: string, count: number): string {
  const name = type.toLowerCase().replace(/_/g, " ");
  return counted(count, MOVEMENTS[type] ?? [name, name]);
}

/** One line of where the result came from: the part, what is in it, its amount and its bar's share of the largest. */
export interface PartLine {
  label: string;
  detail: string;
  amount: number;
  tone: Tone;
  /** Percent of the widest bar: the part with the largest amount either way. */
  width: number;
}

export function partLines(parts: TradingPart[], change: (amount: number) => string): PartLine[] {
  const largest = Math.max(0, ...parts.map((part) => Math.abs(part.amount)));
  return parts.map((part) => ({
    label: PART_LABELS[part.part] ?? part.part,
    detail:
      part.items.length === 0
        ? "None"
        : part.items.length === 1
          ? movementPhrase(part.items[0].type, part.items[0].count)
          : part.items.map((item) => `${movementPhrase(item.type, item.count)} ${change(item.amount)}`).join(" · "),
    amount: part.amount,
    tone: toneOf(part.amount),
    width: largest === 0 ? 0 : (Math.abs(part.amount) / largest) * 100,
  }));
}

/** The result as a share of what was put in (−0.95 is 95% of it lost); null when nothing was put in. */
export function resultShare(analytics: Pick<TradingAnalytics, "result" | "put_in">): number | null {
  return analytics.put_in > 0 ? analytics.result / analytics.put_in : null;
}

/** "−95%", "+12%", "0%". */
export function formatShare(ratio: number): string {
  const percent = Math.round(ratio * 100);
  return `${percent > 0 ? "+" : percent < 0 ? "−" : ""}${Math.abs(percent)}%`;
}

/** The widths of the put in and left bars, in percent of the larger; null when neither is above zero. */
export function putInBars(analytics: Pick<TradingAnalytics, "put_in" | "left">): { putIn: number; left: number } | null {
  const scale = Math.max(analytics.put_in, analytics.left);
  if (scale <= 0) return null;
  const width = (amount: number) => (Math.max(0, amount) / scale) * 100;
  return { putIn: width(analytics.put_in), left: width(analytics.left) };
}

/** The share of the closed deals that were won; null without one. */
export function winRate(figures: Pick<DealFigures, "wins" | "deals">): number | null {
  return figures.deals > 0 ? figures.wins / figures.deals : null;
}

/** "57 deals · 25 won · 29 lost · 3 even": a deal at exactly zero is neither won nor lost. */
export function dealsLine(figures: DealFigures): string {
  const even = figures.deals - figures.wins - figures.losses;
  return joinParts([counted(figures.deals, ["deal", "deals"]), `${figures.wins} won`, `${figures.losses} lost`, even > 0 ? `${even} even` : null]);
}

/** What the page says about deals it could not count or that the ledger does not match. */
export function dealNotes(analytics: TradingAnalytics, change: (amount: number) => string): string[] {
  const notes: string[] = [];
  const leftOut = analytics.deals.left_out;
  if (leftOut > 0) {
    const one = leftOut === 1;
    notes.push(
      `${counted(leftOut, ["row", "rows"])} of the trades history ${one ? "has" : "have"} no amount and ${one ? "is" : "are"} left out of the deals and instruments.`
    );
  }
  const ledger = analytics.parts.find((part) => part.part === "trades")?.amount ?? 0;
  if (cents(ledger) !== cents(analytics.deals.result)) {
    notes.push(
      `The deals of the trades history add up to ${change(analytics.deals.result)}, the ledger's deal closes to ${change(ledger)}: the two files do not cover the same deals.`
    );
  }
  return notes;
}

/** "14 deals · 36% won · best +$ 26.85 · worst −$ 30.45"; an instrument only charged swaps has no closed deal. */
export function instrumentLine(instrument: InstrumentResult, change: (amount: number) => string): string {
  const rate = winRate(instrument);
  if (rate === null) return "No closed deal";
  return joinParts([
    counted(instrument.deals, ["deal", "deals"]),
    `${Math.round(rate * 100)}% won`,
    instrument.biggest_win ? `best ${change(instrument.biggest_win.amount)}` : null,
    instrument.biggest_loss ? `worst ${change(instrument.biggest_loss.amount)}` : null,
  ]);
}

/** "Deals −$ 97.25 · Swaps −$ 24.15 · Dividends +$ 31.25": what its net is made of, leaving out what is nothing. */
export function instrumentParts(instrument: InstrumentResult, change: (amount: number) => string): string {
  return joinParts([
    instrument.deals > 0 ? `Deals ${change(instrument.result)}` : null,
    toneOf(instrument.swaps) !== "flat" ? `Swaps ${change(instrument.swaps)}` : null,
    toneOf(instrument.dividends) !== "flat" ? `Dividends ${change(instrument.dividends)}` : null,
  ]);
}

/** A month placed at its last day on a time axis. */
export interface TradingCurvePoint extends TradingMonth {
  /** The month's last day as a UTC timestamp (ms). */
  at: number;
}

export function resultCurve(months: TradingMonth[]): TradingCurvePoint[] {
  return months.map((month) => {
    const [year, mon] = month.month.split("-").map(Number);
    return { ...month, at: Date.UTC(year, mon, 0) };
  });
}
