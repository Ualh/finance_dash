import React, { useEffect, useState } from "react";
import clsx from "clsx";

import { useApiClient } from "@/hooks/useApiClient";
import { DataState } from "@/components/DataState";
import {
  changeSinceCost,
  coinLook,
  coinTotals,
  formatQuantity,
  iconsBySymbol,
  splitSmall,
  storyLine,
  type CoinChange,
} from "@/lib/coins";
import { formatChange, formatMoment, formatMoney } from "@/lib/format";
import type { CoinPosition, CoinsResponse } from "@/lib/types";
import names from "../assets/coins/names.json";

/** The bundled coin icons (CC0, see assets/coins/LICENSE.md): one file each, loaded only for coins shown. */
const ICONS = iconsBySymbol(
  import.meta.glob<string>("../assets/coins/*.svg", { eager: true, query: "?no-inline", import: "default" })
);
const NAMES = new Map(Object.entries(names));

const TONE: Record<CoinChange["tone"], string> = {
  up: "text-green-600 dark:text-green-400",
  down: "text-red-600 dark:text-red-400",
  flat: "text-slate-500 dark:text-slate-400",
};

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

/** A hairline ring keeps a dark logo visible on the dark page and a pale one on the light page. */
const DISC = "h-9 w-9 shrink-0 rounded-full ring-1 ring-black/5 dark:ring-white/10";

/** The coin's icon, or its letter in a plain disc. */
const Mark: React.FC<{ icon: string | null; letter: string }> = ({ icon, letter }) =>
  icon ? (
    <img src={icon} alt="" width={36} height={36} className={DISC} />
  ) : (
    <span
      aria-hidden
      className={clsx(
        DISC,
        "flex items-center justify-center bg-slate-200 text-sm font-semibold text-slate-600 dark:bg-slate-800 dark:text-slate-300"
      )}
    >
      {letter}
    </span>
  );

/** One line of the list: mark, name over detail, worth over change. With `more`, a tap shows it underneath. */
const Row: React.FC<{
  mark: React.ReactNode;
  name: string;
  detail: string;
  worth: number | null;
  change?: CoinChange;
  more?: React.ReactNode;
}> = ({ mark, name, detail, worth, change, more }) => {
  const line = (
    <>
      {mark}
      <div className="min-w-0 flex-1">
        <p className="truncate text-[15px] font-medium text-slate-900 dark:text-slate-50">{name}</p>
        <p className={clsx("text-xs tabular-nums text-slate-500 dark:text-slate-400", more ? "truncate" : "break-words")}>
          {detail}
        </p>
      </div>
      <div className="shrink-0 text-right">
        <p className="text-[15px] font-semibold tabular-nums text-slate-900 dark:text-slate-50">{worth === null ? "—" : formatMoney(worth)}</p>
        {change && <p className={clsx("text-xs font-medium tabular-nums", TONE[change.tone])}>{change.text}</p>}
      </div>
    </>
  );
  const box = "-mx-3 flex items-center gap-3 rounded-xl px-3 py-2.5";
  if (!more) return <div className={box}>{line}</div>;
  return (
    <details>
      <summary
        className={clsx(
          box,
          "cursor-pointer list-none transition-colors hover:bg-slate-100 dark:hover:bg-slate-900 [&::-webkit-details-marker]:hidden"
        )}
      >
        {line}
      </summary>
      <div className="space-y-0.5 pb-3 pl-12 text-xs tabular-nums text-slate-500 dark:text-slate-400">{more}</div>
    </details>
  );
};

/** A coin: what it is, how much is held, its worth and its change since cost; a tap tells how it got there. */
const CoinRow: React.FC<{ coin: CoinPosition }> = ({ coin }) => {
  const look = coinLook(coin.asset, ICONS, NAMES);
  const story = storyLine(coin);
  return (
    <Row
      mark={<Mark icon={look.icon} letter={look.letter} />}
      name={look.name}
      detail={`${formatQuantity(coin.quantity)} ${coin.asset}`}
      worth={coin.worth_chf}
      change={changeSinceCost(coin.worth_chf, coin.cost_chf)}
      more={
        <>
          {coin.cost_chf !== null && coin.worth_chf !== null && (
            <p>
              Cost {formatMoney(coin.cost_chf)} · <Change amount={coin.worth_chf - coin.cost_chf} />
            </p>
          )}
          {story && <p>{story}</p>}
        </>
      }
    />
  );
};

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

            <section>
              {shown.map((coin) => (
                <CoinRow key={coin.asset} coin={coin} />
              ))}
              {small && (
                <Row
                  mark={<Mark icon={null} letter={String(small.count)} />}
                  name="Small coins"
                  detail={small.assets.join(", ")}
                  worth={small.worth_chf}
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
