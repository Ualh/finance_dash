import React, { useEffect, useId, useState } from "react";
import clsx from "clsx";
import { Area, AreaChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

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
  toPnlCurve,
  zeroOffset,
  type CoinChange,
  type PnlCurvePoint,
} from "@/lib/coins";
import { curveAxis } from "@/lib/curve";
import { formatChange, formatMoment, formatMoney, formatMonthLong, formatMonthShort, formatYear } from "@/lib/format";
import type { CoinPnlResponse, CoinPosition, CoinsResponse } from "@/lib/types";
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
  // What opens underneath is only built once it is open, so a coin's graph loads when asked for.
  const [open, setOpen] = useState(false);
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
    <details onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary
        className={clsx(
          box,
          "cursor-pointer list-none transition-colors hover:bg-slate-100 dark:hover:bg-slate-900 [&::-webkit-details-marker]:hidden"
        )}
      >
        {line}
      </summary>
      {open && <div className="space-y-0.5 pb-3 pl-12 text-xs tabular-nums text-slate-500 dark:text-slate-400">{more}</div>}
    </details>
  );
};

const GAIN = "#16a34a";
const LOSS = "#dc2626";

/** The hovered point: when, the profit or loss then, and the worth and cost behind it. */
const PnlTooltip: React.FC<{ point?: PnlCurvePoint }> = ({ point }) => {
  if (!point) return null;
  return (
    <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-[13px] shadow-sm dark:border-slate-700 dark:bg-slate-900">
      <p className="text-slate-500 dark:text-slate-400">{point.now ? "Now" : `End of ${formatMonthLong(point.date.slice(0, 7))}`}</p>
      <p className="font-medium tabular-nums text-slate-900 dark:text-slate-50">
        <Change amount={point.pnl_chf} />
      </p>
      <p className="text-xs tabular-nums text-slate-500 dark:text-slate-400">
        Worth {formatMoney(point.worth_chf)} · Cost {formatMoney(point.cost_chf)}
      </p>
    </div>
  );
};

/** Why a coin has no line, in the words the page uses elsewhere. */
const NO_LINE: Record<Exclude<CoinPnlResponse["status"], "ok">, string> = {
  cost_unknown: "No profit and loss line: most of this coin is not in the history, so its cost is unknown.",
  no_price: "No profit and loss line: no market prices this coin.",
};

/**
 * What the coin held was worth minus what it cost, at each month end of its history and now: green above
 * zero, red below. Loaded when the coin is opened.
 */
const PnlGraph: React.FC<{ asset: string }> = ({ asset }) => {
  const api = useApiClient();
  const fill = `pnl${useId().replace(/:/g, "")}`;
  const [pnl, setPnl] = useState<CoinPnlResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.getCoinPnl(asset).then(setPnl, (e: Error) => setError(e.message));
  }, [api, asset]);

  const note = "pb-2 text-xs text-slate-500 dark:text-slate-400";
  if (error) return <p className={clsx(note, "text-red-600 dark:text-red-400")}>{error}</p>;
  if (!pnl) return <div className="mb-2 h-36 animate-pulse rounded-lg bg-slate-100 dark:bg-slate-900" aria-label="Loading graph" />;
  if (pnl.status !== "ok") return <p className={note}>{NO_LINE[pnl.status]}</p>;
  if (pnl.points.length < 2) return <p className={note}>Too little history for a line yet.</p>;

  const points = toPnlCurve(pnl.points);
  const axis = curveAxis(points);
  const split = zeroOffset(points.map((p) => p.pnl_chf));
  return (
    <figure className="pb-2" aria-label={`${asset} profit and loss over time`}>
      <figcaption className="text-slate-500 dark:text-slate-400">
        Profit and loss since {formatMonthLong(points[0].date.slice(0, 7))}
      </figcaption>
      <div className="h-36 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={points} margin={{ top: 8, right: 0, bottom: 0, left: 0 }}>
            <defs>
              <linearGradient id={`${fill}-line`} x1="0" y1="0" x2="0" y2="1">
                <stop offset={split} stopColor={GAIN} />
                <stop offset={split} stopColor={LOSS} />
              </linearGradient>
              <linearGradient id={`${fill}-area`} x1="0" y1="0" x2="0" y2="1">
                <stop offset={0} stopColor={GAIN} stopOpacity={0.2} />
                <stop offset={split} stopColor={GAIN} stopOpacity={0.02} />
                <stop offset={split} stopColor={LOSS} stopOpacity={0.02} />
                <stop offset={1} stopColor={LOSS} stopOpacity={0.2} />
              </linearGradient>
            </defs>
            <XAxis
              dataKey="at"
              type="number"
              scale="time"
              domain={["dataMin", "dataMax"]}
              ticks={axis.ticks}
              tickFormatter={axis.byYear ? formatYear : formatMonthShort}
              tickLine={false}
              axisLine={false}
              tick={{ fontSize: 11, fill: "#94a3b8" }}
            />
            <YAxis hide domain={["dataMin", "dataMax"]} />
            <ReferenceLine y={0} stroke="#94a3b8" strokeOpacity={0.5} strokeDasharray="3 3" />
            <Tooltip content={({ payload }) => <PnlTooltip point={payload?.[0]?.payload as PnlCurvePoint | undefined} />} />
            <Area
              type="monotone"
              dataKey="pnl_chf"
              baseValue={0}
              stroke={`url(#${fill}-line)`}
              strokeWidth={2}
              fill={`url(#${fill}-area)`}
              isAnimationActive={false}
            />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </figure>
  );
};

/** A coin: what it is, how much is held, its worth and its change since cost; a tap shows its profit and loss over time and how it got there. */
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
          <PnlGraph asset={coin.asset} />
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
