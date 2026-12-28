import React, { useEffect, useId, useState } from "react";
import clsx from "clsx";
import { Area, AreaChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { toPnlCurve, zeroOffset, type CoinChange, type PnlCurvePoint } from "@/lib/coins";
import { curveAxis } from "@/lib/curve";
import { formatChange, formatMoney, formatMonthLong, formatMonthShort, formatYear } from "@/lib/format";
import { unansweredLineNote } from "@/lib/stocks";
import type { PnlResponse } from "@/lib/types";

/** The pieces the Crypto and Stocks pages share: a coin's or stock's row, its mark, and its profit-and-loss line. */

export const TONE: Record<CoinChange["tone"], string> = {
  up: "text-green-600 dark:text-green-400",
  down: "text-red-600 dark:text-red-400",
  flat: "text-slate-500 dark:text-slate-400",
};

export const Change: React.FC<{ amount: number }> = ({ amount }) => (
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

/** The coin's or stock's icon, or its letter in a plain disc. */
export const Mark: React.FC<{ icon: string | null; letter: string }> = ({ icon, letter }) =>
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
export const Row: React.FC<{
  mark: React.ReactNode;
  name: string;
  detail: string;
  worth: number | null;
  change?: CoinChange;
  more?: React.ReactNode;
}> = ({ mark, name, detail, worth, change, more }) => {
  // What opens underneath is only built once it is open, so a graph loads when asked for.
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

/**
 * A value over time, at each point's moment: a line green above zero and red below, shaded towards zero, with a
 * dashed zero line and a tooltip for the hovered point.
 */
export function ZeroSplitCurve<P extends { at: number }>({
  points,
  value,
  tooltip,
  className,
}: {
  points: P[];
  value: (point: P) => number;
  tooltip: (point: P | undefined) => React.ReactNode;
  className: string;
}): React.ReactElement {
  const fill = `curve${useId().replace(/:/g, "")}`;
  const axis = curveAxis(points);
  const split = zeroOffset(points.map(value));
  return (
    <div className={className}>
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart data={points.map((point) => ({ point, at: point.at, value: value(point) }))} margin={{ top: 8, right: 0, bottom: 0, left: 0 }}>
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
          <Tooltip content={({ payload }) => tooltip((payload?.[0]?.payload as { point: P } | undefined)?.point)} />
          <Area
            type="monotone"
            dataKey="value"
            baseValue={0}
            stroke={`url(#${fill}-line)`}
            strokeWidth={2}
            fill={`url(#${fill}-area)`}
            isAnimationActive={false}
          />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}

/** The hovered point: when, the profit or loss then, and the worth and cost behind it. */
const PnlTooltip: React.FC<{ point?: PnlCurvePoint; costLabel: string }> = ({ point, costLabel }) => {
  if (!point) return null;
  return (
    <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-[13px] shadow-sm dark:border-slate-700 dark:bg-slate-900">
      <p className="text-slate-500 dark:text-slate-400">{point.now ? "Now" : `End of ${formatMonthLong(point.date.slice(0, 7))}`}</p>
      <p className="font-medium tabular-nums text-slate-900 dark:text-slate-50">
        <Change amount={point.pnl_chf} />
      </p>
      <p className="text-xs tabular-nums text-slate-500 dark:text-slate-400">
        Worth {formatMoney(point.worth_chf)} · {costLabel} {formatMoney(point.cost_chf)}
      </p>
    </div>
  );
};

/**
 * What a coin or a stock was worth minus what it cost (the account: minus what was put in), at each month end of
 * its history and now: green above zero, red below. Loaded when shown. `noLine` says why there is no line, by status.
 */
export const PnlGraph: React.FC<{
  label: string;
  load: () => Promise<PnlResponse>;
  noLine: Record<Exclude<PnlResponse["status"], "ok">, string>;
  costLabel?: string;
}> = ({ label, load, noLine, costLabel = "Cost" }) => {
  const [pnl, setPnl] = useState<PnlResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    load().then(setPnl, (e: Error) => setError(e.message));
  }, [load]);

  const note = "pb-2 text-xs text-slate-500 dark:text-slate-400";
  if (error) return <p className={clsx(note, "text-red-600 dark:text-red-400")}>{error}</p>;
  if (!pnl) return <div className="mb-2 h-36 animate-pulse rounded-lg bg-slate-100 dark:bg-slate-900" aria-label="Loading graph" />;
  const unanswered = unansweredLineNote(pnl);
  if (pnl.status !== "ok") return <p className={note}>{unanswered ?? noLine[pnl.status]}</p>;
  if (pnl.points.length < 2) return <p className={note}>{unanswered ?? "Too little history for a line yet."}</p>;

  const points = toPnlCurve(pnl.points);
  return (
    <figure className="pb-2" aria-label={`${label} profit and loss over time`}>
      <figcaption className="text-slate-500 dark:text-slate-400">
        Profit and loss since {formatMonthLong(points[0].date.slice(0, 7))}
      </figcaption>
      <ZeroSplitCurve
        points={points}
        value={(point) => point.pnl_chf}
        tooltip={(point) => <PnlTooltip point={point} costLabel={costLabel} />}
        className="h-36 w-full"
      />
      {unanswered && <p className={note}>{unanswered}</p>}
    </figure>
  );
};
