import type { ClassView, DashboardResponse, MonthChange, SourceInfo } from "./types";

const LABELS: Record<string, string> = {
  cash: "Cash",
  crypto: "Crypto",
  stock: "Stocks",
  etf: "ETFs",
  pension: "Pension",
  real_estate: "Real estate",
  loan: "Loans",
  other: "Other",
};

/** The page of every trading account: what was put in, what its trading made and how. */
export const TRADING_PAGE = "/trading";

/** The page listing what an account holds or made: coins, stocks, a trading account's trading. */
export const ACCOUNT_PAGE: Record<string, string> = { binance: "/crypto", ibkr: "/stocks", capital_com: TRADING_PAGE };

/** "crypto" → "Crypto"; a class the app does not know keeps its own name. */
export function classLabel(assetClass: string): string {
  return LABELS[assetClass] ?? assetClass;
}

/** What the dashboard shows: the whole of it, or one asset class on its own. */
export interface DashboardView extends Omit<ClassView, "asset_class"> {
  /** The class shown, or null for every account. */
  assetClass: string | null;
  sources: SourceInfo[];
}

/** The dashboard narrowed to `assetClass`, or whole when it is null or no shown account holds it. */
export function dashboardView(data: DashboardResponse, assetClass: string | null): DashboardView {
  const sources = Object.values(data.sources);
  const chosen = data.classes.find((view) => view.asset_class === assetClass);
  if (!chosen) {
    const { total_chf, change_since_last_month, history, history_gaps } = data;
    return { assetClass: null, total_chf, change_since_last_month, history, history_gaps, sources };
  }
  const { asset_class, ...view } = chosen;
  return { ...view, assetClass: asset_class, sources: sources.filter((info) => info.asset_class === asset_class) };
}

/** A class's share of the total in whole percent; null when a share means nothing (nothing in total, or a debt). */
export function classShare(part: number, total: number): number | null {
  if (total <= 0 || part < 0) return null;
  return Math.round((part / total) * 100);
}

/** "Bitget, Bybit and MEXC": the accounts the change since last month leaves out; null when it leaves none. */
export function leftOutNames(change: MonthChange, sources: Record<string, SourceInfo>): string | null {
  const names = change.left_out.map((source) => sources[source]?.label ?? source);
  if (names.length <= 1) return names[0] ?? null;
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}
