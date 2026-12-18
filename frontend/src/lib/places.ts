import type { PlaceExplanation, PlaceProfit } from "./types";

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

/** A flow no market prices: how much of which coin went out or came in, on which day. */
export interface UnpricedFlow {
  coin: string;
  quantity: number;
  direction: "withdrawn" | "deposited";
  day: string;
}

export function unpricedFlows(place: PlaceProfit): UnpricedFlow[] {
  return place.unpriced.map((flow) => ({
    coin: flow.coin,
    quantity: Math.abs(flow.amount),
    direction: flow.amount < 0 ? "withdrawn" : "deposited",
    day: flow.day,
  }));
}

/** The part of the put in that moved between the owner's own places, or null when none did. */
export function betweenOwnPlaces(place: PlaceProfit): { amount: number; direction: "from" | "to" } | null {
  const moved = place.from_other_places_chf;
  if (moved === null || Math.round(moved) === 0) return null;
  return { amount: Math.abs(moved), direction: moved > 0 ? "from" : "to" };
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
