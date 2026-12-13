import type { StocksResponse } from "./types";

export interface AccountGain {
  /** Money deposited less money taken out. */
  put_in_chf: number;
  /** What the account is worth beyond that: a deposit is never part of it. */
  gain_chf: number;
}

/** The account's worth less what was put in; null when either is unknown. */
export function accountGain(account: StocksResponse["account"]): AccountGain | null {
  if (account.worth_chf === null || account.put_in_chf === null) return null;
  return { put_in_chf: account.put_in_chf, gain_chf: Math.round((account.worth_chf - account.put_in_chf) * 100) / 100 };
}

/** Cash worth less than this is not shown as its own line. */
export const SMALL_CASH_CHF = 1;

/** The account's cash, when there is enough of it (either way) to show. */
export function shownCash(account: StocksResponse["account"]): number | null {
  return account.cash_chf !== null && Math.abs(account.cash_chf) >= SMALL_CASH_CHF ? account.cash_chf : null;
}
