import React, { useEffect, useId, useState } from "react";
import clsx from "clsx";
import { Area, AreaChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { useApiClient } from "@/hooks/useApiClient";
import { DataState } from "@/components/DataState";
import { zeroOffset } from "@/lib/coins";
import { curveAxis } from "@/lib/curve";
import { formatCents, formatChangeCents, formatDay, formatMonthLong, formatMonthShort, formatMonthYear, formatYear } from "@/lib/format";
import {
  dealNotes,
  dealsLine,
  formatShare,
  instrumentLine,
  instrumentParts,
  partLines,
  putInBars,
  resultCurve,
  resultShare,
  toneOf,
  winRate,
  type Tone,
  type TradingCurvePoint,
} from "@/lib/trading";
import type { DealMark, TradingAnalytics, TradingPlace, TradingResponse } from "@/lib/types";

const MUTED = "text-slate-500 dark:text-slate-400";
const TONE: Record<Tone, string> = {
  up: "text-green-600 dark:text-green-400",
  down: "text-red-600 dark:text-red-400",
  flat: "text-slate-500 dark:text-slate-400",
};
const BAR: Record<Tone, string> = { up: "bg-green-500", down: "bg-red-500", flat: "bg-slate-300 dark:bg-slate-700" };
const GAIN = "#16a34a";
const LOSS = "#dc2626";
const CARD = "rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900 md:p-5";

type Money = (amount: number) => string;

const Signed: React.FC<{ amount: number; change: Money }> = ({ amount, change }) => (
  <span className={TONE[toneOf(amount)]}>{change(amount)}</span>
);

const SectionTitle: React.FC<{ title: string; what?: string }> = ({ title, what }) => (
  <div className="mb-3">
    <h4 className="text-base font-semibold text-slate-900 dark:text-slate-50">{title}</h4>
    {what && <p className={clsx("text-xs", MUTED)}>{what}</p>}
  </div>
);

/** The result in large, what was put in beside what is left, and the two as bars. */
const Headline: React.FC<{ analytics: TradingAnalytics; money: Money; change: Money }> = ({ analytics, money, change }) => {
  const share = resultShare(analytics);
  const bars = putInBars(analytics);
  return (
    <section aria-label="Put in against the result" className={CARD}>
      <p className={clsx("text-xs font-medium uppercase tracking-wide", MUTED)}>Result of the trading</p>
      <p className={clsx("mt-1 text-4xl font-semibold tracking-tight tabular-nums", TONE[toneOf(analytics.result)])}>
        {change(analytics.result)}
      </p>
      {share !== null && <p className={clsx("mt-1 text-sm tabular-nums", MUTED)}>{formatShare(share)} of what was put in</p>}
      {bars && (
        <dl className="mt-4 space-y-2 text-sm tabular-nums">
          {[
            { label: "Put in", amount: analytics.put_in, width: bars.putIn, bar: "bg-slate-400 dark:bg-slate-500" },
            { label: "Left", amount: analytics.left, width: bars.left, bar: BAR[toneOf(analytics.result)] },
          ].map((row) => (
            <div key={row.label} className="grid grid-cols-[3.5rem_minmax(0,1fr)_auto] items-center gap-3">
              <dt className={MUTED}>{row.label}</dt>
              <div className="h-2.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800" aria-hidden>
                <div className={clsx("h-full rounded-full", row.bar)} style={{ width: `${row.width}%` }} />
              </div>
              <dd className="font-medium text-slate-900 dark:text-slate-50">{money(row.amount)}</dd>
            </div>
          ))}
        </dl>
      )}
      {analytics.withdrawn > 0 && (
        <p className={clsx("mt-2 text-xs tabular-nums", MUTED)}>
          Deposited {money(analytics.deposited)} · Withdrawn {money(analytics.withdrawn)}
        </p>
      )}
    </section>
  );
};

/** Trades, fees, swaps and the rest: what each added to the result or took from it. */
const Parts: React.FC<{ analytics: TradingAnalytics; change: Money }> = ({ analytics, change }) => (
  <section aria-label="Where the result came from" className={CARD}>
    <SectionTitle title="Where the result came from" what="Each part of the ledger that is not money put in or taken out." />
    <ul className="divide-y divide-slate-100 dark:divide-slate-800">
      {partLines(analytics.parts, change).map((line) => (
        <li key={line.label} className="py-2.5">
          <div className="flex items-baseline justify-between gap-3">
            <p className="text-sm font-medium text-slate-800 dark:text-slate-100">{line.label}</p>
            <p className={clsx("shrink-0 text-sm font-semibold tabular-nums", TONE[line.tone])}>{change(line.amount)}</p>
          </div>
          <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800" aria-hidden>
            <div className={clsx("h-full rounded-full", BAR[line.tone])} style={{ width: `${line.width}%` }} />
          </div>
          <p className={clsx("mt-1 break-words text-xs tabular-nums", MUTED)}>{line.detail}</p>
        </li>
      ))}
    </ul>
    <p className={clsx("mt-2 text-xs", MUTED)}>A deal's spread is inside its own result, not under fees.</p>
  </section>
);

const CurveTooltip: React.FC<{ point?: TradingCurvePoint; change: Money }> = ({ point, change }) => {
  if (!point) return null;
  return (
    <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-[13px] shadow-sm dark:border-slate-700 dark:bg-slate-900">
      <p className={MUTED}>End of {formatMonthLong(point.month)}</p>
      <p className="font-medium tabular-nums">
        <Signed amount={point.result_so_far} change={change} />
      </p>
      <p className={clsx("text-xs tabular-nums", MUTED)}>That month {change(point.result)}</p>
    </div>
  );
};

/** The result added up month by month: green above zero, red below. */
const ResultOverTime: React.FC<{ analytics: TradingAnalytics; change: Money }> = ({ analytics, change }) => {
  const fill = `trading${useId().replace(/:/g, "")}`;
  const points = resultCurve(analytics.months);
  const split = zeroOffset(points.map((p) => p.result_so_far));
  const axis = curveAxis(points);
  return (
    <section aria-label="Result over time" className={CARD}>
      <SectionTitle
        title="Result over time"
        what={`What the trading made, added up month by month since ${formatMonthLong(analytics.months[0].month)}.`}
      />
      {points.length < 2 ? (
        <p className={clsx("text-xs", MUTED)}>Too little history for a line yet.</p>
      ) : (
        <div className="h-44 w-full md:h-56">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={points} margin={{ top: 8, right: 4, bottom: 0, left: 4 }}>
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
              <Tooltip
                cursor={{ stroke: "#94a3b8", strokeOpacity: 0.6 }}
                content={({ payload }) => <CurveTooltip point={payload?.[0]?.payload as TradingCurvePoint | undefined} change={change} />}
              />
              <Area
                type="linear"
                dataKey="result_so_far"
                baseValue={0}
                stroke={`url(#${fill}-line)`}
                strokeWidth={2}
                fill={`url(#${fill}-area)`}
                isAnimationActive={false}
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      )}
    </section>
  );
};

const Figure: React.FC<{ label: string; children: React.ReactNode; detail?: string }> = ({ label, children, detail }) => (
  <div className="min-w-0">
    <dt className={clsx("text-xs font-medium uppercase tracking-wide", MUTED)}>{label}</dt>
    <dd className="mt-1 text-xl font-semibold tabular-nums text-slate-900 dark:text-slate-50">{children}</dd>
    {detail && <dd className={clsx("mt-0.5 break-words text-xs tabular-nums", MUTED)}>{detail}</dd>}
  </div>
);

function markDetail(mark: DealMark | null, year: number): string | undefined {
  return mark ? `${mark.symbol} · ${formatDay(mark.day, year)}` : undefined;
}

/** The closed deals: how many were won, the biggest win and loss, and what the page could not count. */
const Deals: React.FC<{ analytics: TradingAnalytics; change: Money; providerName: string }> = ({ analytics, change, providerName }) => {
  const { deals } = analytics;
  const rate = winRate(deals);
  const year = new Date().getUTCFullYear();
  return (
    <section aria-label="Deals" className={CARD}>
      <SectionTitle title="Deals" what={dealsLine(deals)} />
      <dl className="grid grid-cols-2 gap-4 md:grid-cols-4">
        <Figure label="Win rate" detail={`${deals.wins} of ${deals.deals} won`}>
          {rate === null ? "—" : `${Math.round(rate * 100)}%`}
        </Figure>
        <Figure label="Deals' result">
          <Signed amount={deals.result} change={change} />
        </Figure>
        <Figure label="Biggest win" detail={markDetail(deals.biggest_win, year)}>
          {deals.biggest_win ? <Signed amount={deals.biggest_win.amount} change={change} /> : "—"}
        </Figure>
        <Figure label="Biggest loss" detail={markDetail(deals.biggest_loss, year)}>
          {deals.biggest_loss ? <Signed amount={deals.biggest_loss.amount} change={change} /> : "—"}
        </Figure>
      </dl>
      {deals.closed_out > 0 && (
        <p className={clsx("mt-3 text-xs", MUTED)}>
          {deals.closed_out} of them closed by {providerName} itself (a margin close-out).
        </p>
      )}
      {dealNotes(analytics, change).map((note) => (
        <p key={note} className="mt-2 text-xs text-amber-700 dark:text-amber-400">
          {note}
        </p>
      ))}
    </section>
  );
};

/** Each instrument: its net result, its deals and win rate, and what the net is made of. */
const Instruments: React.FC<{ analytics: TradingAnalytics; change: Money }> = ({ analytics, change }) => (
  <section aria-label="By instrument" className={CARD}>
    <SectionTitle title="By instrument" what="Deals, swaps and dividends of each, the largest result either way first." />
    {analytics.instruments.length === 0 ? (
      <p className={clsx("text-xs", MUTED)}>No instrument in the trades history.</p>
    ) : (
      <ul className="divide-y divide-slate-100 dark:divide-slate-800">
        {analytics.instruments.map((instrument) => (
          <li key={instrument.symbol} className="py-2.5">
            <div className="flex items-baseline justify-between gap-3">
              <p className="min-w-0 truncate text-sm font-medium text-slate-800 dark:text-slate-100">
                {instrument.name} <span className={clsx("font-normal", MUTED)}>{instrument.symbol}</span>
              </p>
              <p className={clsx("shrink-0 text-sm font-semibold tabular-nums", TONE[toneOf(instrument.net)])}>
                {change(instrument.net)}
              </p>
            </div>
            <p className={clsx("mt-0.5 break-words text-xs tabular-nums", MUTED)}>{instrumentLine(instrument, change)}</p>
            <p className={clsx("break-words text-xs tabular-nums", MUTED)}>{instrumentParts(instrument, change)}</p>
          </li>
        ))}
      </ul>
    )}
  </section>
);

/** One trading account: put in against the result, its parts, the result over time, its deals and instruments. */
const PlaceAnalytics: React.FC<{ place: TradingPlace }> = ({ place }) => {
  const { analytics } = place;
  if (!analytics) {
    return (
      <section aria-label={place.name} className="space-y-1">
        <h3 className="text-lg font-semibold tracking-tight text-slate-900 dark:text-slate-50">{place.name}</h3>
        <p className={clsx("text-sm", MUTED)}>Its records are flagged as trading, but the app does not read them into figures yet.</p>
      </section>
    );
  }
  const money: Money = (amount) => formatCents(amount, analytics.currency);
  const change: Money = (amount) => formatChangeCents(amount, analytics.currency);
  return (
    <section aria-label={place.name} className="space-y-4">
      <div>
        <h3 className="text-lg font-semibold tracking-tight text-slate-900 dark:text-slate-50">{place.name}</h3>
        <p className={clsx("text-xs", MUTED)}>
          {formatMonthYear(analytics.first_day)} – {formatMonthYear(analytics.last_day)} · in {analytics.currency}, the
          account's currency
        </p>
      </div>
      <div className="grid gap-4 md:grid-cols-2 md:items-start">
        <Headline analytics={analytics} money={money} change={change} />
        <Parts analytics={analytics} change={change} />
      </div>
      <ResultOverTime analytics={analytics} change={change} />
      <Deals analytics={analytics} change={change} providerName={place.name} />
      <Instruments analytics={analytics} change={change} />
    </section>
  );
};

/** Every trading account, from the statements loaded: what went in, what the trading made, and how. */
const TradingPage: React.FC = () => {
  const api = useApiClient();
  const [data, setData] = useState<TradingResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.getTrading().then(setData, (e: Error) => setError(e.message));
  }, [api]);

  return (
    <div className="mx-auto max-w-3xl space-y-8">
      <h2 className="text-sm font-medium text-slate-500 dark:text-slate-400">Trading</h2>
      <DataState
        loading={!data && !error}
        error={error}
        empty={data !== null && data.places.length === 0}
        emptyMessage="No trading account yet: it appears once a Capital.com statement is loaded."
      >
        {data?.places.map((place) => <PlaceAnalytics key={place.key} place={place} />)}
      </DataState>
    </div>
  );
};

export default TradingPage;
