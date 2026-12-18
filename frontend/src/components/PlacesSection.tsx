import React, { useEffect, useState } from "react";
import { Link } from "react-router";

import { useApiClient } from "@/hooks/useApiClient";
import { TRADING_PAGE } from "@/lib/assetClasses";
import { Change, Mark, Row } from "@/components/PnlList";
import { formatQuantity } from "@/lib/coins";
import { formatChange, formatDay, formatMoney, formatMonthYear } from "@/lib/format";
import { betweenOwnPlaces, explanationFigures, placeChange, placeDetail, tradingSummary, unpricedFlows } from "@/lib/places";
import type { PlaceProfit, PlacesProfitResponse } from "@/lib/types";

function changeText(place: PlaceProfit): string {
  const change = placeChange(place);
  if (change.kind === "profit") return formatChange(change.amount);
  if (change.kind === "at_least") return `at least ${formatChange(change.amount)}`;
  return "Put in unknown";
}

/** What went in and what is left: put in, worth, the difference; the flows that have no price; the trading's part of it. */
const PlaceDetails: React.FC<{ place: PlaceProfit }> = ({ place }) => {
  const between = betweenOwnPlaces(place);
  const currentYear = new Date().getUTCFullYear();
  return (
    <>
      <p>
        Put in {place.put_in_chf === null ? "unknown" : formatMoney(place.put_in_chf)} · Worth{" "}
        {place.worth_chf === null ? "unknown" : formatMoney(place.worth_chf)}
        {place.profit_chf !== null && (
          <>
            {" "}
            · <Change amount={place.profit_chf} />
          </>
        )}
      </p>
      <p>
        Deposited {formatMoney(place.deposited_chf)} · Withdrawn {formatMoney(place.withdrawn_chf)}
        {place.put_in_chf === null && " (without the flows below)"}
      </p>
      {unpricedFlows(place).map((flow) => (
        <p key={`${flow.coin}-${flow.day}`}>
          No market prices {formatQuantity(flow.quantity)} {flow.coin} {flow.direction} on {formatDay(flow.day, currentYear)}, so
          what was put in is unknown.
        </p>
      ))}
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

const PlaceRow: React.FC<{ place: PlaceProfit }> = ({ place }) => {
  const change = placeChange(place);
  return (
    <Row
      mark={<Mark icon={null} letter={place.name.charAt(0)} />}
      name={place.name}
      detail={placeDetail(place, formatMoney, formatMonthYear)}
      worth={place.worth_chf}
      change={{ text: changeText(place), tone: change.tone }}
      more={<PlaceDetails place={place} />}
    />
  );
};

/** The exchanges and trading accounts the Binance coins do not cover: what was put in, what each is worth, what it made beyond that. */
export const PlacesSection: React.FC = () => {
  const api = useApiClient();
  const [data, setData] = useState<PlacesProfitResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.getPlacesProfit().then(setData, (e: Error) => setError(e.message));
  }, [api]);

  if (error) return <p className="text-xs text-red-600 dark:text-red-400">{error}</p>;
  if (!data || data.places.length === 0) return null;
  return (
    <section>
      <h3 className="mb-1 text-sm font-medium text-slate-500 dark:text-slate-400">Other exchanges</h3>
      {data.places.map((place) => (
        <PlaceRow key={place.key} place={place} />
      ))}
      {data.external_put_in_chf !== null && (
        <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
          {formatMoney(data.external_put_in_chf)} came from outside your accounts; a transfer between two of them counts once.
        </p>
      )}
    </section>
  );
};
