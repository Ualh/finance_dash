import React, { useEffect, useState } from "react";
import clsx from "clsx";

import { useApiClient } from "@/hooks/useApiClient";
import { DataState } from "@/components/DataState";
import { coinTotals, formatQuantity, splitSmall, storyLine } from "@/lib/coins";
import { formatChange, formatMoment, formatMoney } from "@/lib/format";
import type { CoinPosition, CoinsResponse } from "@/lib/types";

const Change: React.FC<{ amount: number }> = ({ amount }) => (
  <span
    className={clsx(
      Math.round(amount) > 0 && "text-green-600 dark:text-green-400",
      Math.round(amount) < 0 && "text-red-600 dark:text-red-400"
    )}
  >
    {formatChange(amount)}
  </span>
);

/** What a coin cost and, next to it, how far its worth has moved from that. */
const Cost: React.FC<{ worth: number | null; cost: number | null }> = ({ worth, cost }) =>
  cost === null ? (
    <>Cost unknown</>
  ) : (
    <>
      Cost {formatMoney(cost)}
      {worth !== null && (
        <>
          {" · "}
          <Change amount={worth - cost} />
        </>
      )}
    </>
  );

const Row: React.FC<{ title: React.ReactNode; worth: number | null; cost: number | null; story: string }> = ({
  title,
  worth,
  cost,
  story,
}) => (
  <div className="flex items-start justify-between gap-4 py-3">
    <div className="min-w-0">
      <p className="text-sm text-slate-800 dark:text-slate-100">{title}</p>
      {story && <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">{story}</p>}
    </div>
    <div className="shrink-0 text-right">
      <p className="text-sm font-semibold tabular-nums text-slate-800 dark:text-slate-100">
        {worth === null ? "—" : formatMoney(worth)}
      </p>
      <p className="mt-0.5 text-xs tabular-nums text-slate-500 dark:text-slate-400">
        <Cost worth={worth} cost={cost} />
      </p>
    </div>
  </div>
);

const CoinRow: React.FC<{ coin: CoinPosition }> = ({ coin }) => (
  <Row
    title={
      <>
        <span className="font-medium">{coin.asset}</span>{" "}
        <span className="tabular-nums text-slate-500 dark:text-slate-400">{formatQuantity(coin.quantity)}</span>
      </>
    }
    worth={coin.worth_chf}
    cost={coin.cost_chf}
    story={storyLine(coin)}
  />
);

/** Every Binance coin held: what it is worth, what it cost, and how it got there. */
const CryptoPage: React.FC = () => {
  const api = useApiClient();
  const [data, setData] = useState<CoinsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.getCoins().then(setData, (e: Error) => setError(e.message));
  }, [api]);

  const { shown, small } = splitSmall(data?.coins ?? []);
  const totals = coinTotals(data?.coins ?? []);

  return (
    <div className="mx-auto max-w-xl space-y-8">
      <h2 className="text-sm font-medium text-slate-500 dark:text-slate-400">Crypto</h2>

      <DataState
        loading={!data && !error}
        error={error}
        empty={data !== null && data.coins.length === 0}
        emptyMessage="No coins yet: they appear after the next sync."
      >
        {data && (
          <>
            <section>
              <p className="text-4xl font-semibold tracking-tight tabular-nums text-slate-900 dark:text-slate-50">
                {formatMoney(totals.worth_chf)}
              </p>
              <p className="mt-1 text-sm font-medium tabular-nums text-slate-500 dark:text-slate-400">
                Cost {formatMoney(totals.cost_chf)} · <Change amount={totals.change_chf} />
              </p>
              {data.synced_at && (
                <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                  Synced {formatMoment(data.synced_at, new Date())}
                </p>
              )}
            </section>

            <section className="divide-y divide-slate-200 dark:divide-slate-800">
              {shown.map((coin) => (
                <CoinRow key={coin.asset} coin={coin} />
              ))}
              {small && (
                <Row
                  title={`${small.count} small coins`}
                  worth={small.worth_chf}
                  cost={small.cost_chf}
                  story={small.assets.join(", ")}
                />
              )}
            </section>
          </>
        )}
      </DataState>
    </div>
  );
};

export default CryptoPage;
