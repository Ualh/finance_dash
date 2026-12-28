import type { PlaceExplanation, PlaceFlow, PlaceProfit, WalletCost } from "./types";

export type Tone = "up" | "down" | "flat";

function tone(amount: number): Tone {
  const rounded = Math.round(amount);
  return rounded > 0 ? "up" : rounded < 0 ? "down" : "flat";
}

/** The parts of a place's line: what kind of account it is (a trading account says so), what went in, since when. */
export function placeDetail(place: PlaceProfit, money: (amount: number) => string, month: (day: string) => string): string {
  const putIn = place.put_in_chf === null ? "Put in unknown" : `Put in ${money(place.put_in_chf)}`;
  return [place.trading ? "Trading account" : null, putIn, `since ${month(place.since)}`]
    .filter((part) => part !== null)
    .join(" · ");
}

/** What an exchange made: its profit (worth less what was put in), a floor of it, or nothing known. */
export type PlaceChange =
  | { kind: "profit" | "at_least"; amount: number; tone: Tone }
  | { kind: "unknown"; tone: "flat" };

/** The profit; "at least" when only a withdrawn token's price is missing; otherwise unknown. Never zero. */
export function placeChange(place: PlaceProfit): PlaceChange {
  if (place.profit_chf !== null) return { kind: "profit", amount: place.profit_chf, tone: tone(place.profit_chf) };
  if (place.profit_at_least_chf !== null) {
    return { kind: "at_least", amount: place.profit_at_least_chf, tone: tone(place.profit_at_least_chf) };
  }
  return { kind: "unknown", tone: "flat" };
}

/** A flow without a price: how much of which coin went out or came in, on which day. */
export interface UnpricedFlow {
  coin: string;
  quantity: number;
  direction: "withdrawn" | "deposited";
  day: string;
}

function described(flows: PlaceFlow[]): UnpricedFlow[] {
  return flows.map((flow) => ({
    coin: flow.coin,
    quantity: Math.abs(flow.amount),
    direction: flow.amount < 0 ? "withdrawn" : "deposited",
    day: flow.day,
  }));
}

/** The flows no market prices. */
export function unpricedFlows(place: PlaceProfit): UnpricedFlow[] {
  return described(place.unpriced);
}

/** The flows a price source did not answer for: a later load can price them. */
export function unansweredFlows(place: PlaceProfit): UnpricedFlow[] {
  return described(place.unanswered);
}

/** The part of the put in that moved between the owner's own places, or null when none did. */
export function betweenOwnPlaces(place: PlaceProfit): { amount: number; direction: "from" | "to" } | null {
  const moved = place.from_other_places_chf;
  if (moved === null || Math.round(moved) === 0) return null;
  return { amount: Math.abs(moved), direction: moved > 0 ? "from" : "to" };
}

/** The line about money that moved between the owner's own accounts: how much, that it is unknown, or null when none did. */
export function betweenOwnPlacesLine(place: PlaceProfit, money: (amount: number) => string): string | null {
  if (place.from_other_places_chf === null) return "How much of it moved between your own accounts is unknown.";
  const between = betweenOwnPlaces(place);
  return between && `${money(between.amount)} of it ${between.direction === "from" ? "came from" : "went to"} your other accounts.`;
}

/** A figure of some place is unknown because a price source did not answer, so a later load can know it. */
export function sourceDidNotAnswer(places: PlaceProfit[]): boolean {
  return places.some((place) => place.unanswered.length > 0 || place.explanation_unanswered);
}

/** What the trading made, beside the profit and already inside it; null where a day's rate is missing. */
export function explanationFigures(explanation: PlaceExplanation): { label: string; amount: number | null }[] {
  return [
    { label: "Realised profit and loss", amount: explanation.realised_pnl_chf },
    { label: "Trading fees", amount: explanation.trading_fees_chf },
    { label: "Funding fees", amount: explanation.funding_fees_chf },
    { label: "Coins still held, tokens withdrawn and exchange rates", amount: explanation.unexplained_chf },
  ];
}

/** "24 closed positions, 6 liquidated". */
export function tradingSummary(explanation: PlaceExplanation): string {
  const closed = `${explanation.closed_positions} closed ${explanation.closed_positions === 1 ? "position" : "positions"}`;
  return explanation.liquidated_positions > 0 ? `${closed}, ${explanation.liquidated_positions} liquidated` : closed;
}

/** A wallet's change: what its costed coins are worth over their cost; unknown while none has a cost, never zero. */
export function walletChange(wallet: WalletCost): PlaceChange {
  if (wallet.profit_chf === null) return { kind: "unknown", tone: "flat" };
  return { kind: "profit", amount: wallet.profit_chf, tone: tone(wallet.profit_chf) };
}

const SATOSHI = 1e-8;

/** The bitcoin a wallet holds with no known cost, by where it came from; each only while a satoshi or more is left. */
export function uncostedBtc(wallet: WalletCost): { from: "not_in_history" | "elsewhere"; btc: number }[] {
  const parts = [
    { from: "not_in_history" as const, btc: wallet.not_in_history_btc },
    { from: "elsewhere" as const, btc: wallet.elsewhere_btc },
  ];
  return parts.filter((part) => part.btc >= SATOSHI);
}
