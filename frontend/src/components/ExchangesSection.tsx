import React, { useEffect, useState } from "react";
import { Link } from "react-router";

import { useApiClient } from "@/hooks/useApiClient";
import { TRADING_PAGE } from "@/lib/assetClasses";
import { Change, Mark, Row } from "@/components/PnlList";
import { formatQuantity, knownChange, placeCoinsDetail, placeCostLine, withPlacesOfFlows, type CoinChange } from "@/lib/coins";
import { formatChange, formatDay, formatMoney, formatMoneyExact, formatMonthYear } from "@/lib/format";
import { betweenOwnPlaces, explanationFigures, placeChange, placeDetail, tradingSummary, unansweredFlows, unpricedFlows } from "@/lib/places";
import type { CryptoPlace, PlaceProfit, PlacesProfitResponse } from "@/lib/types";

/** The profit against what was put in, where the place's flows are stored; else the change since the cost known of its coins. */
function change(place: CryptoPlace, profit: PlaceProfit | undefined): CoinChange | undefined {
  if (profit) {
    const found = placeChange(profit);
    if (found.kind === "profit") return { text: formatChange(found.amount), tone: found.tone };
    if (found.kind === "at_least") return { text: `at least ${formatChange(found.amount)}`, tone: found.tone };
    return { text: "Put in unknown", tone: "flat" };
  }
  return place.cost ? knownChange(place.worth_chf, place.cost, formatChange) : undefined;
}

const moneyOrUnknown = (amount: number | null): string => (amount === null ? "unknown" : formatMoney(amount));

/** What went in and what is left: put in, worth, the difference; the flows that have no price; the trading's part of it. */
const PlaceDetails: React.FC<{ place: PlaceProfit }> = ({ place }) => {
  const between = betweenOwnPlaces(place);
  const currentYear = new Date().getUTCFullYear();
  const unanswered = unansweredFlows(place);
  return (
    <>
      <p>
        Put in {moneyOrUnknown(place.put_in_chf)} · Worth {moneyOrUnknown(place.worth_chf)}
        {place.profit_chf !== null && (
          <>
            {" "}
            · <Change amount={place.profit_chf} />
          </>
        )}
      </p>
      <p>
        Deposited {moneyOrUnknown(place.deposited_chf)} · Withdrawn {moneyOrUnknown(place.withdrawn_chf)}
        {place.put_in_chf === null && " (without the flows below)"}
      </p>
      {unpricedFlows(place).map((flow) => (
        <p key={`${flow.coin}-${flow.day}`}>
          No market prices {formatQuantity(flow.quantity)} {flow.coin} {flow.direction} on {formatDay(flow.day, currentYear)}, so
          what was put in is unknown.
        </p>
      ))}
      {unanswered.length > 0 && (
        <p>
          A price source did not answer, so what was put in is unknown: try again later. Without a price:{" "}
          {unanswered
            .map((flow) => `${formatQuantity(flow.quantity)} ${flow.coin} ${flow.direction} on ${formatDay(flow.day, currentYear)}`)
            .join(", ")}
          .
        </p>
      )}
      {place.from_other_places_chf === null && <p>How much of it moved between your own accounts is unknown.</p>}
      {between && (
        <p>
          {formatMoney(between.amount)} of it {between.direction === "from" ? "came from" : "went to"} your other accounts.
        </p>
      )}
      {place.explanation && (
        <div className="pt-2">
          <p className="text-slate-700 dark:text-slate-300">What the trading made · {tradingSummary(place.explanation)}</p>
          {explanationFigures(place.explanation).map((figure) => (
            <p key={figure.label}>
              {figure.label} {figure.amount === null ? "unknown" : <Change amount={figure.amount} />}
            </p>
          ))}
          {place.explanation.rate_unanswered && (
            <p>A price source did not answer for the figures shown as unknown: try again later.</p>
          )}
          <p>Already inside the profit, not added to it.</p>
        </div>
      )}
      {place.trading && (
        <p className="pt-2">
          <Link to={TRADING_PAGE} className="font-medium text-blue-600 hover:underline dark:text-blue-400">
            Trading analytics ›
          </Link>
        </p>
      )}
    </>
  );
};

/** An exchange: its worth and change, and what was put in where that is known; a tap shows each coin it holds. */
const ExchangeRow: React.FC<{ place: CryptoPlace; profit: PlaceProfit | undefined }> = ({ place, profit }) => (
  <Row
    mark={<Mark icon={null} letter={place.name.charAt(0)} />}
    name={place.name}
    detail={profit ? placeDetail(profit, formatMoney, formatMonthYear) : placeCoinsDetail(place, formatMoneyExact)}
    worth={place.worth_chf}
    change={change(place, profit)}
    more={
      <>
        {place.coins.map((coin) => (
          <p key={coin.ticker}>
            {formatQuantity(coin.quantity)} {coin.ticker} · {coin.worth_chf === null ? "No price" : formatMoney(coin.worth_chf)}
          </p>
        ))}
        {!profit && place.cost && (
          <p className="pt-2">
            {placeCostLine(place.cost, formatMoney)} ·{" "}
            <Change amount={place.cost.worth_chf - place.cost.cost_chf} />
          </p>
        )}
        {profit && (
          <div className="pt-2">
            <PlaceDetails place={profit} />
          </div>
        )}
      </>
    }
  />
);

/** Every exchange and account holding crypto, largest first: what it is worth, what it holds, and what it made. */
export const ExchangesSection: React.FC<{ places: CryptoPlace[] }> = ({ places }) => {
  const api = useApiClient();
  const [profits, setProfits] = useState<PlacesProfitResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.getPlacesProfit().then(setProfits, (e: Error) => setError(e.message));
  }, [api]);

  const shown = withPlacesOfFlows(places, profits?.places ?? []);
  if (shown.length === 0) return <p className="text-sm text-slate-500 dark:text-slate-400">No exchange yet.</p>;
  const byKey = new Map((profits?.places ?? []).map((profit) => [profit.key, profit]));
  return (
    <section>
      {shown.map((place) => (
        <ExchangeRow key={place.key} place={place} profit={byKey.get(place.key)} />
      ))}
      {error && <p className="mt-2 text-xs text-red-600 dark:text-red-400">{error}</p>}
      {profits && profits.external_put_in_chf !== null && (
        <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
          {formatMoney(profits.external_put_in_chf)} came from outside your accounts; a transfer between two of them counts once.
        </p>
      )}
      {profits && profits.places.length > 0 && profits.external_put_in_chf === null && (
        <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
          How much came from outside your accounts is unknown: a deposit or withdrawal has no price.
        </p>
      )}
    </section>
  );
};
