import type { AssetHolding, AssetIncome, OverviewResponse } from "./types";

/** A figure the data backs exactly, backs as a floor ("at least"), or does not back at all. */
export type Figure = { kind: "exact" | "at_least"; amount: number } | { kind: "unknown"; why: string };

export function incomeFigure(overview: OverviewResponse): Figure {
  const { per_month_chf, complete } = overview.passive_income;
  if (per_month_chf === null) return { kind: "unknown", why: "No income is read yet." };
  return { kind: complete ? "exact" : "at_least", amount: per_month_chf };
}

export function spendingFigure(overview: OverviewResponse): Figure {
  const { per_month_chf } = overview.spending;
  if (per_month_chf === null) return { kind: "unknown", why: "No bank statement line is stored for last month." };
  return { kind: "exact", amount: per_month_chf };
}

/** What passive income is set against: the costs the owner entered, else last month's measured spending. */
export function costsFigure(overview: OverviewResponse): Figure {
  const entered = overview.expenses.per_month_chf;
  return entered === null ? spendingFigure(overview) : { kind: "exact", amount: entered };
}

export interface Coverage {
  figure: Figure;
  /** The bar's fill, 0 to 100. */
  bar: number;
  /** Passive income already pays for the spending (a floor is enough to say so). */
  covered: boolean;
  /** What is left to cover; "at most" when the income is a floor. Null when unknown. */
  gap_chf: number | null;
}

/** How far passive income is from covering spending; unknown when either side is. */
export function coverage(overview: OverviewResponse): Coverage {
  const income = incomeFigure(overview);
  const spending = costsFigure(overview);
  const { pct, gap_chf } = overview.coverage;
  if (income.kind === "unknown") return { figure: income, bar: 0, covered: false, gap_chf: null };
  if (spending.kind === "unknown") return { figure: spending, bar: 0, covered: false, gap_chf: null };
  if (pct === null) return { figure: { kind: "unknown", why: "No spending was recorded last month." }, bar: 0, covered: false, gap_chf };
  return { figure: { kind: income.kind, amount: pct }, bar: Math.min(pct, 100), covered: pct >= 100, gap_chf };
}

export interface IncomeLine {
  source: string;
  label: string;
  income: AssetIncome;
}

/** The sources whose income is known, the biggest first: the income side of the income statement. */
export function incomeLines(overview: OverviewResponse): IncomeLine[] {
  return overview.assets
    .flatMap((asset) => (asset.income ? [{ source: asset.source, label: asset.label, income: asset.income }] : []))
    .sort((a, b) => b.income.per_month_chf - a.income.per_month_chf);
}

/** "0.4%", "12%": a decimal only while the share is under 10. */
export function formatPct(pct: number): string {
  return `${pct < 10 ? Math.round(pct * 10) / 10 : Math.round(pct)}%`;
}

/** "Earn and staking rewards, average of 3 months". */
export function incomeBasis(income: AssetIncome): string {
  return `${income.what}, average of ${income.months} ${income.months === 1 ? "month" : "months"}`;
}

/** What the holdings the app does not read mean for the totals, or null when it reads them all. */
export function unreadNotice(overview: OverviewResponse): string | null {
  const count = overview.not_connected.length;
  if (count === 0) return null;
  return `${count} ${count === 1 ? "holding is" : "holdings are"} not connected, so these totals are not the whole picture.`;
}

const AMOUNT = new Intl.NumberFormat("de-CH", { maximumFractionDigits: 8 });

/** "Hardware wallet · 0.01234567 BTC": the wallet and what the chain holds for it, to the satoshi. */
export function holdingLine(holding: AssetHolding): string {
  return `${holding.label} · ${AMOUNT.format(holding.amount)} ${holding.currency}`;
}
