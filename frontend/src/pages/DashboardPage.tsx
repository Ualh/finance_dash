import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import clsx from "clsx";
import { Area, AreaChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { useApiClient } from "@/hooks/useApiClient";
import { useDisplayCurrency } from "@/context/DisplayCurrencyContext";
import { CurrencyToggle } from "@/components/CurrencyToggle";
import { DataState } from "@/components/DataState";
import { ACCOUNT_PAGE, classLabel, classShare, dashboardView, leftOutNames } from "@/lib/assetClasses";
import { curveAxis, gapsSince, missingLabels, partlyUnexplainedLabels, toCurvePoints, type CurvePoint } from "@/lib/curve";
import {
  formatChange,
  formatDay,
  formatGap,
  formatMoney,
  formatMonthLong,
  formatMonthShort,
  formatYear,
  syncStatus,
} from "@/lib/format";
import type { ClassView, DashboardResponse, HistoryGap, MonthPoint, SourceInfo } from "@/lib/types";

/**
 * The hovered month: its value (or that it is unknown), whether it was rebuilt, which accounts it leaves out and
 * which it counts without wholly explaining them.
 */
const CurveTooltip: React.FC<{ point?: CurvePoint; gaps: HistoryGap[]; currency: string }> = ({ point, gaps, currency }) => {
  if (!point) return null;
  const missing = missingLabels(point, gaps);
  const unexplained = partlyUnexplainedLabels(point, gaps);
  return (
    <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-[13px] shadow-sm dark:border-slate-700 dark:bg-slate-900">
      <p className="text-slate-500 dark:text-slate-400">{formatMonthLong(point.month)}</p>
      <p className="font-medium tabular-nums text-slate-900 dark:text-slate-50">
        {point.total_chf === null ? "Unknown" : formatMoney(point.total_chf, currency)}
      </p>
      {point.reconstructed && <p className="text-xs text-slate-500 dark:text-slate-400">Rebuilt from past activity</p>}
      {missing.length > 0 && <p className="text-xs text-amber-600 dark:text-amber-400">Without {missing.join(", ")}</p>}
      {unexplained.length > 0 && (
        <p className="text-xs text-amber-600 dark:text-amber-400">Partly unexplained: {unexplained.join(", ")}</p>
      )}
    </div>
  );
};

/** "Not counted: Neon until Apr 2026 · Wise from Dec 2025. ", each gap's reason on hover; nothing when there is none. */
const GapList: React.FC<{ title: string; gaps: HistoryGap[] }> = ({ title, gaps }) =>
  gaps.length === 0 ? null : (
    <>
      {title}:{" "}
      {gaps.map((gap, i) => (
        <span key={`${gap.source}-${gap.start}`} title={gap.reason}>
          {i > 0 && " · "}
          {formatGap(gap)}
        </span>
      ))}
      .{" "}
    </>
  );

/**
 * Net worth since the earliest month any account can be rebuilt for, on a time axis so months without data keep
 * their width. Rebuilt months are dashed; months nothing is known for leave a hole. Under it, the accounts left out
 * of some months, and those counted in some months without being wholly explained.
 */
const Curve: React.FC<{ history: MonthPoint[]; gaps: HistoryGap[]; currency: string }> = ({ history, gaps, currency }) => {
  const points = toCurvePoints(history);
  const axis = curveAxis(points);
  const rebuilt = points.some((p) => p.reconstructed);
  const notCounted = gapsSince(gaps, points[0].date);
  const partlyUnexplained = gapsSince(gaps, points[0].date, "partly_unexplained");
  return (
    <div>
      <p className="mb-1 text-xs text-slate-500 dark:text-slate-400">Since {formatMonthLong(points[0].month)}</p>
      <div className="h-44 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={points} margin={{ top: 8, right: 4, bottom: 0, left: 4 }}>
            <defs>
              <linearGradient id="nw-fill" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#2563eb" stopOpacity={0.25} />
                <stop offset="100%" stopColor="#2563eb" stopOpacity={0} />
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
              tick={{ fontSize: 12, fill: "#94a3b8" }}
            />
            <YAxis hide domain={["dataMin", "dataMax"]} />
            <Tooltip
              filterNull={false}
              content={({ payload }) => (
                <CurveTooltip point={payload?.[0]?.payload as CurvePoint | undefined} gaps={gaps} currency={currency} />
              )}
            />
            <Area type="monotone" dataKey="dashed" stroke="#2563eb" strokeWidth={2} strokeDasharray="4 4" fill="url(#nw-fill)" />
            <Area type="monotone" dataKey="solid" stroke="#2563eb" strokeWidth={2} fill="url(#nw-fill)" />
          </AreaChart>
        </ResponsiveContainer>
      </div>
      {(rebuilt || notCounted.length > 0 || partlyUnexplained.length > 0) && (
        <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
          {rebuilt && "Dashed: rebuilt from past activity. "}
          <GapList title="Not counted" gaps={notCounted} />
          <GapList title="Partly unexplained" gaps={partlyUnexplained} />
        </p>
      )}
    </div>
  );
};

/** The page an asset class opens from its view, and what the link says. */
const CLASS_PAGE: Record<string, { to: string; label: string }> = {
  crypto: { to: "/crypto", label: "Coins" },
  stock: { to: "/stocks", label: "Stocks" },
};

const SourceRow: React.FC<{ info: SourceInfo; currency: string; year: number }> = ({ info, currency, year }) => {
  const date = info.as_of ? formatDay(info.as_of, year) : "Never";
  // Binance opens its coins (Crypto page), IBKR its stocks (Stocks page); a stale manual source is fixed on the Update page.
  const to = ACCOUNT_PAGE[info.source] ?? (info.stale && info.kind === "manual" ? "/update" : null);
  const row = (
    <div className="flex items-center justify-between gap-3 py-3">
      <div className="min-w-0">
        <p className="flex items-center gap-2 text-sm font-medium text-slate-800 dark:text-slate-100">
          {info.label}
          {info.sync_error && (
            <span className="h-2 w-2 rounded-full bg-red-500" title={`Last sync failed: ${info.sync_message ?? "no reason given"}`} />
          )}
        </p>
        <p
          className={clsx(
            "text-xs",
            info.stale ? "font-medium text-amber-600 dark:text-amber-400" : "text-slate-500 dark:text-slate-400"
          )}
          title={info.stale ? info.action : undefined}
        >
          {date}
        </p>
        {info.note && <p className="text-xs text-slate-400 dark:text-slate-500">{info.note}</p>}
      </div>
      <p className="text-sm font-semibold tabular-nums text-slate-800 dark:text-slate-100">
        {info.total_chf == null ? "—" : formatMoney(info.total_chf, currency)}
        {to && <span className="ml-1.5 font-normal text-slate-400 dark:text-slate-500">›</span>}
      </p>
    </div>
  );
  return to ? <Link to={to}>{row}</Link> : row;
};

/** All accounts, or one asset class on its own, with each class's share of the total. */
const ClassSwitch: React.FC<{ classes: ClassView[]; total: number; chosen: string | null; onChoose: (c: string | null) => void }> = ({
  classes,
  total,
  chosen,
  onChoose,
}) => {
  const options = [
    { value: null, label: "All", share: null },
    ...classes.map((c) => ({ value: c.asset_class, label: classLabel(c.asset_class), share: classShare(c.total_chf, total) })),
  ];
  return (
    <div role="group" aria-label="Asset class" className="flex flex-wrap gap-1.5">
      {options.map((option) => {
        const active = option.value === chosen;
        return (
          <button
            key={option.value ?? "all"}
            type="button"
            aria-pressed={active}
            onClick={() => onChoose(option.value)}
            className={clsx(
              "rounded-full px-3 py-1 text-xs font-medium transition-colors",
              active
                ? "bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-900"
                : "bg-slate-100 text-slate-600 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:hover:bg-slate-700"
            )}
          >
            {option.label}
            {option.share !== null && (
              <>
                {" "}
                <span className={clsx("tabular-nums", !active && "text-slate-400 dark:text-slate-500")}>{option.share}%</span>
              </>
            )}
          </button>
        );
      })}
    </div>
  );
};

/** "Synced today 06:00", orange when the sync never ran or is late; red, with why, when the latest sync failed. */
const SyncLine: React.FC<{ data: DashboardResponse }> = ({ data }) => {
  const status = syncStatus(data, new Date());
  return (
    <div className="text-xs">
      <p
        className={clsx(
          status.tone === "ok" && "text-slate-500 dark:text-slate-400",
          status.tone === "late" && "font-medium text-amber-600 dark:text-amber-400",
          status.tone === "failed" && "font-medium text-red-600 dark:text-red-400"
        )}
        title={data.last_sync_at ? `Last good sync ${new Date(data.last_sync_at).toLocaleString("en-GB")}` : undefined}
      >
        {status.text}
      </p>
      {status.reason && <p className="text-slate-500 dark:text-slate-400">{status.reason}</p>}
    </div>
  );
};

const DashboardPage: React.FC = () => {
  const api = useApiClient();
  const { currency } = useDisplayCurrency();
  const [data, setData] = useState<DashboardResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [params, setParams] = useSearchParams();
  const touchStartY = useRef(0);
  const pulling = useRef(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setData(await api.getDashboard(currency));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [api, currency]);

  useEffect(() => {
    load();
  }, [load]);

  const refresh = useCallback(async () => {
    if (syncing) return;
    setSyncing(true);
    try {
      await api.syncAll();
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSyncing(false);
    }
  }, [api, load, syncing]);

  const onTouchStart = useCallback((e: React.TouchEvent) => {
    touchStartY.current = e.touches[0].clientY;
    pulling.current = true;
  }, []);

  const onTouchEnd = useCallback(
    (e: React.TouchEvent) => {
      if (!pulling.current) return;
      pulling.current = false;
      if (e.changedTouches[0].clientY - touchStartY.current > 100 && window.scrollY === 0) {
        refresh();
      }
    },
    [refresh]
  );

  const cur = data?._fx?.currency ?? "CHF";
  const view = data ? dashboardView(data, params.get("class")) : null;
  const change = view?.change_since_last_month ?? null;
  const leftOut = change && data ? leftOutNames(change, data.sources) : null;
  const classPage = view?.assetClass ? CLASS_PAGE[view.assetClass] : undefined;
  const year = new Date().getFullYear();
  const chooseClass = (assetClass: string | null) => setParams(assetClass ? { class: assetClass } : {}, { replace: true });

  return (
    <div onTouchStart={onTouchStart} onTouchEnd={onTouchEnd} className="mx-auto max-w-xl space-y-8">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-medium text-slate-500 dark:text-slate-400">
          {view?.assetClass ? classLabel(view.assetClass) : "Net worth"}
        </h2>
        <div className="flex items-center gap-2">
          <CurrencyToggle size="sm" />
          <button
            onClick={refresh}
            disabled={syncing}
            aria-label="Sync now"
            title="Sync now"
            className="inline-flex h-8 w-8 items-center justify-center rounded-full text-slate-500 transition-colors hover:bg-slate-200 disabled:opacity-50 dark:text-slate-400 dark:hover:bg-slate-800"
          >
            <svg className={clsx("h-4 w-4", syncing && "animate-spin")} fill="none" viewBox="0 0 24 24" strokeWidth={1.5} stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" d="M16.023 9.348h4.992v-.001M2.985 19.644v-4.992m0 0h4.992m-4.993 0l3.181 3.183a8.25 8.25 0 0013.803-3.7M4.031 9.865a8.25 8.25 0 0113.803-3.7l3.181 3.182" />
            </svg>
          </button>
        </div>
      </div>

      <DataState loading={loading && !data} error={error} empty={!data}>
        {data && view && (
          <>
            {data.classes.length > 1 && (
              <ClassSwitch classes={data.classes} total={data.total_chf} chosen={view.assetClass} onChoose={chooseClass} />
            )}

            <section>
              <p className="text-4xl font-semibold tracking-tight tabular-nums text-slate-900 dark:text-slate-50">
                {formatMoney(view.total_chf, cur)}
              </p>
              {change && (
                <p
                  className={clsx(
                    "mt-1 text-sm font-medium",
                    change.amount_chf > 0 && "text-green-600 dark:text-green-400",
                    change.amount_chf < 0 && "text-red-600 dark:text-red-400",
                    change.amount_chf === 0 && "text-slate-500 dark:text-slate-400"
                  )}
                >
                  {formatChange(change.amount_chf, cur)} since last month
                </p>
              )}
              {leftOut && change && (
                <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                  Without {leftOut}: no figure on {formatDay(change.since, year)}
                </p>
              )}
              {data._fx?.stale && <p className="mt-1 text-xs text-amber-600 dark:text-amber-400">Old exchange rate</p>}
              <div className="mt-2 flex items-baseline justify-between gap-3">
                <SyncLine data={data} />
                {classPage && (
                  <Link to={classPage.to} className="text-xs font-medium text-blue-600 hover:underline dark:text-blue-400">
                    {classPage.label} ›
                  </Link>
                )}
              </div>
              {view.history.length > 1 && (
                <div className="mt-4">
                  <Curve history={view.history} gaps={view.history_gaps} currency={cur} />
                </div>
              )}
            </section>

            <section className="divide-y divide-slate-200 dark:divide-slate-800">
              {view.sources.map((info) => (
                <SourceRow key={info.source} info={info} currency={cur} year={year} />
              ))}
            </section>

            {(view.assetClass === null || view.assetClass === "cash") && data.spending.length > 0 && (
              <section className="space-y-1">
                {data.spending.map((m) => (
                  <div key={m.month} className="flex items-baseline justify-between text-sm">
                    <span className="text-slate-500 dark:text-slate-400">Spent in {formatMonthLong(m.month).split(" ")[0]}</span>
                    <span className="tabular-nums text-slate-800 dark:text-slate-100">
                      {formatMoney(m.total_chf, cur)}
                      {m.cash_chf > 0 && (
                        <span className="ml-2 text-xs text-slate-500 dark:text-slate-400">{formatMoney(m.cash_chf, cur)} cash</span>
                      )}
                    </span>
                  </div>
                ))}
              </section>
            )}
          </>
        )}
      </DataState>
    </div>
  );
};

export default DashboardPage;
