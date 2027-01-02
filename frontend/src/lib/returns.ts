import type { AccountReturn, ReturnMoves, TotalReturn } from "./types";

/** How the return is worked out, in one sentence. */
export const METHOD =
  "Return is the gain, the value now less the money put in, divided by the money put in, over the whole time held.";

/** What the yearly rate says, in one sentence. */
export const YEARLY =
  "The percent a year is the one steady rate that would have turned your deposits and withdrawals, each from its own day, into the value now: it says how the past went, not what comes next.";

/** Which rate turns each movement into francs. */
export const RATES =
  "Each deposit and withdrawal counts in CHF by the rule the app already uses: a stablecoin at one dollar and any other coin at the Binance close of its month, through the ECB's dollar rate of its day; other money at the ECB rate of its day, IBKR's too. A move between your accounts counts on the day it left, on both sides."

export type Tone = "up" | "down" | "flat";

export interface ReturnFigure {
  kind: "return" | "taken_out" | "not_known";
  text: string;
  tone: Tone;
}

/** "+20.0%", "−87.9%", "±0.0%". */
export function formatReturn(pct: number): string {
  const tenths = Math.round(pct * 10);
  const sign = tenths > 0 ? "+" : tenths < 0 ? "−" : "±";
  return `${sign}${(Math.abs(tenths) / 10).toFixed(1)}%`;
}

function tone(amount: number): Tone {
  return amount >= 0.5 ? "up" : amount <= -0.5 ? "down" : "flat";
}

/** The return, or why there is none: a put in not known, or no more put in than taken out. Never a zero instead. */
export function returnFigure(figures: Pick<AccountReturn, "put_in_chf" | "gain_chf" | "return_pct">): ReturnFigure {
  if (figures.put_in_chf === null || figures.gain_chf === null) {
    return { kind: "not_known", text: "Put in: not known", tone: "flat" };
  }
  if (figures.return_pct === null) {
    return { kind: "taken_out", text: "More taken out than put in", tone: tone(figures.gain_chf) };
  }
  return { kind: "return", text: formatReturn(figures.return_pct), tone: tone(figures.gain_chf) };
}

/** "+2.3% a year", or why there is none; null where the put in is not known, which the line already says. */
export function yearlyLine(figures: Pick<AccountReturn, "put_in_chf" | "yearly_rate_pct" | "no_yearly_rate">): string | null {
  if (figures.put_in_chf === null) return null;
  return figures.yearly_rate_pct === null ? `No yearly rate: ${figures.no_yearly_rate}` : `${formatReturn(figures.yearly_rate_pct)} a year`;
}

/** "Over 2 of 5 accounts: CHF 1,200 of the CHF 1,600 you hold (75%)." */
export function coverageLine(total: TotalReturn, money: (amount: number) => string): string {
  if (total.counted === 0 || total.value_chf === null) return "No account has a known put in yet.";
  const share = total.value_share_pct === null ? "" : ` (${total.value_share_pct}%)`;
  return `Over ${total.counted} of ${total.accounts} accounts: ${money(total.value_chf)} of the ${money(total.all_value_chf)} you hold${share}.`;
}

/** The counted accounts that rest on something not proven, or null when none does. */
export function assumedLine(total: TotalReturn): string | null {
  return total.assumed.length === 0 ? null : `Partly assumed, not proven: ${total.assumed.join(", ")}. Open an account to see what.`;
}

/** The accounts that can hold something, and those closed or emptied. */
export function splitClosed(accounts: AccountReturn[]): { open: AccountReturn[]; closed: AccountReturn[] } {
  return { open: accounts.filter((account) => !account.closed), closed: accounts.filter((account) => account.closed) };
}

/** What an account's return is made of, the figures that are known; the gain is shown with its sign. */
export function accountParts(account: AccountReturn): { label: string; amount: number; signed: boolean }[] {
  const parts: [string, number | null][] = [
    ["Deposited", account.deposited_chf],
    ["Taken out", account.withdrawn_chf],
    ["Put in", account.put_in_chf],
    ["Value now", account.value_chf],
    ["Gain", account.gain_chf],
  ];
  return parts
    .filter((part): part is [string, number] => part[1] !== null)
    .map(([label, amount]) => ({ label, amount, signed: label === "Gain" }));
}

/** "1 move … counts", "3 moves … count": the sentence for one, or for many. */
function counted(count: number, one: string, many: string): string {
  return count === 1 ? `1 ${one}` : `${count} ${many}`;
}

/** One line for each kind of move there is: between counted accounts, with one left out, and matched to none. */
export function movesLine(moves: ReturnMoves): string[] {
  const lines: string[] = [];
  if (moves.between_counted > 0) {
    lines.push(`${counted(moves.between_counted, "move between these accounts counts", "moves between these accounts count")} once: neither put in nor gain.`);
  }
  if (moves.with_left_out > 0) {
    lines.push(`${counted(moves.with_left_out, "move to or from an account left out counts", "moves to or from an account left out count")} as money taken out of or put into these.`);
  }
  if (moves.unmatched > 0) {
    lines.push(`${counted(moves.unmatched, "other deposit or withdrawal matches", "other deposits and withdrawals match")} none of your other accounts, or more than one: money from or to outside these.`);
  }
  return lines;
}
