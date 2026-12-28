import type { PnlResponse, StocksResponse } from "./types";

export interface AccountProfit {
  /** Money deposited less money taken out. */
  put_in_chf: number;
  /** What the account is worth beyond that: a deposit is never part of it. */
  profit_chf: number;
}

/** The account's worth less what was put in; null when either is unknown. */
export function accountProfit(account: StocksResponse["account"]): AccountProfit | null {
  if (account.worth_chf === null || account.put_in_chf === null) return null;
  return { put_in_chf: account.put_in_chf, profit_chf: Math.round((account.worth_chf - account.put_in_chf) * 100) / 100 };
}

/** Cash worth less than this is not shown as its own line. */
export const SMALL_CASH_CHF = 1;

/** The account's cash, when there is enough of it (either way) to show. */
export function shownCash(account: StocksResponse["account"]): number | null {
  return account.cash_chf !== null && Math.abs(account.cash_chf) >= SMALL_CASH_CHF ? account.cash_chf : null;
}

/** Says which figures are unknown because a price source did not answer; null when none of those shown is. */
export function unansweredNote(data: StocksResponse): string | null {
  if (!data.unanswered) return null;
  const missing = [
    data.account.put_in_chf === null ? "what was put in" : null,
    data.stocks.some((stock) => stock.cost_chf === null) ? "what some stocks cost" : null,
  ].filter((figure) => figure !== null);
  if (missing.length === 0) return null;
  return `A price source did not answer, so ${missing.join(" and ")} ${missing.length === 1 ? "is" : "are"} unknown: try again later.`;
}

/** Says why a profit and loss line is missing or short when a price source did not answer; null when it did, or none is the reason. */
export function unansweredLineNote(pnl: PnlResponse): string | null {
  if (!pnl.unanswered || pnl.status === "no_price") return null;
  return pnl.status === "ok"
    ? "A price source did not answer, so some months are left out of the line: try again later."
    : "No profit and loss line: a price source did not answer for a figure it needs: try again later.";
}
