import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router";
import clsx from "clsx";

import { useApiClient } from "@/hooks/useApiClient";
import { useDisplayCurrency } from "@/context/DisplayCurrencyContext";
import { CurrencyToggle } from "@/components/CurrencyToggle";
import { DataState } from "@/components/DataState";
import { FixedCostsEditor } from "@/components/FixedCostsEditor";
import { ReturnsSection } from "@/components/ReturnsSection";
import { Button } from "@/components/ui/Button";
import { ACCOUNT_PAGE, classLabel } from "@/lib/assetClasses";
import { formatDay, formatMoney, formatMoneyExact, formatMonthLong } from "@/lib/format";
import { costsFigure, coverage, formatPct, holdingLine, incomeBasis, incomeFigure, incomeLines, spendingFigure, unreadNotice, type Figure } from "@/lib/overview";
import type { NotConnected, OverviewAsset, OverviewResponse } from "@/lib/types";

const MUTED = "text-slate-500 dark:text-slate-400";

/** "2026-11" → "November". */
const monthName = (month: string): string => formatMonthLong(month).split(" ")[0];

/** "CHF 12", "At least CHF 12" or "Unknown". */
function figureText(figure: Figure, show: (amount: number) => string): string {
  if (figure.kind === "unknown") return "Unknown";
  return `${figure.kind === "at_least" ? "At least " : ""}${show(figure.amount)}`;
}

const Stat: React.FC<{ label: string; value: string; unknown: boolean; detail?: string }> = ({ label, value, unknown, detail }) => (
  <div className="min-w-0">
    <p className={clsx("text-xs font-medium uppercase tracking-wide", MUTED)}>{label}</p>
    <p
      className={clsx(
        "mt-1 text-2xl font-semibold tracking-tight tabular-nums",
        unknown ? "text-slate-400 dark:text-slate-500" : "text-slate-900 dark:text-slate-50"
      )}
    >
      {value}
    </p>
    {detail && <p className={clsx("mt-0.5 text-xs", MUTED)}>{detail}</p>}
  </div>
);

/** Passive income a month against the monthly costs, and how far the first is from covering the second. */
const Headline: React.FC<{ data: OverviewResponse; currency: string }> = ({ data, currency }) => {
  const money = (amount: number) => formatMoney(amount, currency);
  const income = incomeFigure(data);
  const costs = costsFigure(data);
  const cover = coverage(data);
  const entered = data.expenses.per_month_chf !== null;
  const month = data.spending.month ? monthName(data.spending.month) : null;
  const known = cover.figure.kind !== "unknown";
  const floor = cover.figure.kind === "at_least";
  return (
    <section aria-label="Passive income against costs" className="rounded-2xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
      <div className="grid grid-cols-2 gap-4">
        <Stat
          label="Passive income / month"
          value={figureText(income, money)}
          unknown={income.kind === "unknown"}
          detail={income.kind === "unknown" ? income.why : "Average of the last 12 months, from what is read."}
        />
        <Stat
          label={entered ? "Costs / month" : month ? `Spending in ${month}` : "Spending last month"}
          value={figureText(costs, entered ? (amount) => formatMoneyExact(amount, currency) : money)}
          unknown={costs.kind === "unknown"}
          detail={
            costs.kind === "unknown"
              ? costs.why
              : entered
                ? "Costs you entered, not measured spending."
                : "Stored bank lines and cash only: it can fall short."
          }
        />
      </div>
      <div className="mt-5">
        <div
          role="progressbar"
          aria-label="Share of costs covered by passive income"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={known ? Math.round(cover.bar) : undefined}
          aria-valuetext={known && cover.figure.kind !== "unknown" ? `${formatPct(cover.figure.amount)} covered` : "Not known"}
          className="h-2.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800"
        >
          <div className="h-full rounded-full bg-emerald-500" style={{ width: `${cover.bar}%` }} />
        </div>
        {cover.figure.kind === "unknown" ? (
          <p className={clsx("mt-2 text-sm", MUTED)}>How far passive income covers your costs is not known. {cover.figure.why}</p>
        ) : (
          <p className="mt-2 text-sm text-slate-700 dark:text-slate-200">
            <span className="font-semibold">
              {floor && "At least "}
              {formatPct(cover.figure.amount)}
            </span>{" "}
            of {entered ? "your costs are" : "spending is"} covered by passive income.{" "}
            {cover.covered ? (
              <span className="font-medium text-emerald-600 dark:text-emerald-400">Passive income pays for it.</span>
            ) : (
              cover.gap_chf !== null && (
                <span className={MUTED}>
                  {floor ? "At most " : ""}
                  {money(cover.gap_chf)} a month to go.
                </span>
              )
            )}
          </p>
        )}
      </div>
    </section>
  );
};

const StatementTitle: React.FC<{ title: string; what: string }> = ({ title, what }) => (
  <div>
    <h3 className="text-lg font-semibold tracking-tight text-slate-900 dark:text-slate-50">{title}</h3>
    <p className={clsx("text-xs", MUTED)}>{what}</p>
  </div>
);

const ColumnTitle: React.FC<{ title: string; total?: string }> = ({ title, total }) => (
  <div className="flex items-baseline justify-between gap-3 border-b border-slate-200 pb-2 dark:border-slate-800">
    <h4 className="text-base font-semibold text-slate-900 dark:text-slate-50">{title}</h4>
    {total && <p className="text-sm font-semibold tabular-nums text-slate-900 dark:text-slate-50">{total}</p>}
  </div>
);

const AssetRow: React.FC<{ asset: OverviewAsset; currency: string; year: number }> = ({ asset, currency, year }) => {
  const { income } = asset;
  const to = ACCOUNT_PAGE[asset.source];
  return (
    <li className="py-3">
      <div className="flex items-baseline justify-between gap-3">
        <div className="min-w-0">
          <p className="text-sm font-medium text-slate-800 dark:text-slate-100">
            {to ? (
              <Link to={to} className="hover:underline">
                {asset.label} ›
              </Link>
            ) : (
              asset.label
            )}
          </p>
          <p className={clsx("text-xs", asset.stale ? "font-medium text-amber-600 dark:text-amber-400" : MUTED)}>
            {classLabel(asset.asset_class)} · {asset.as_of ? formatDay(asset.as_of, year) : "never read"}
          </p>
          {asset.holdings.map((holding) => (
            <p key={`${holding.label} ${holding.currency}`} className="text-xs tabular-nums text-slate-700 dark:text-slate-300">
              {holdingLine(holding)}
            </p>
          ))}
          {asset.note && <p className={clsx("text-xs", MUTED)}>{asset.note}</p>}
        </div>
        <p className="shrink-0 text-sm font-semibold tabular-nums text-slate-800 dark:text-slate-100">
          {asset.value_chf === null ? "—" : formatMoney(asset.value_chf, currency)}
        </p>
      </div>
      {income ? (
        <p className="mt-1 text-xs text-emerald-700 dark:text-emerald-400">
          <span className="font-semibold tabular-nums">{formatMoney(income.per_month_chf, currency)} / month</span>
          <span className={MUTED}> · {incomeBasis(income)}</span>
          {income.note && <span className="block text-amber-600 dark:text-amber-400">{income.note}</span>}
        </p>
      ) : (
        <p className={clsx("mt-1 text-xs", MUTED)}>Income unknown. {asset.income_note}</p>
      )}
    </li>
  );
};

const NotConnectedRow: React.FC<{ row: NotConnected }> = ({ row }) => (
  <li className="py-3">
    <div className="flex items-center justify-between gap-3">
      <p className="text-sm font-medium text-slate-800 dark:text-slate-100">{row.label}</p>
      <span className="shrink-0 rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800 dark:bg-amber-900/40 dark:text-amber-300">
        Not connected
      </span>
    </div>
    <p className={clsx("mt-1 text-xs", MUTED)}>
      {row.note && <span className="font-medium">{row.note} </span>}
      {row.what_fills_it}
    </p>
  </li>
);

const Assets: React.FC<{ data: OverviewResponse; currency: string; year: number }> = ({ data, currency, year }) => (
  <section aria-label="Assets" className="min-w-0">
    <ColumnTitle title="Assets" total={formatMoney(data.assets_chf, currency)} />
    {data.assets.length === 0 && <p className={clsx("py-3 text-sm", MUTED)}>No holding is read yet.</p>}
    <ul className="divide-y divide-slate-100 dark:divide-slate-800/70">
      {data.assets.map((asset) => (
        <AssetRow key={asset.source} asset={asset} currency={currency} year={year} />
      ))}
    </ul>
    {data.not_connected.length > 0 && (
      <>
        <h5 className={clsx("mt-4 text-xs font-medium uppercase tracking-wide", MUTED)}>Not connected</h5>
        <ul className="divide-y divide-slate-100 dark:divide-slate-800/70">
          {data.not_connected.map((row) => (
            <NotConnectedRow key={row.key} row={row} />
          ))}
        </ul>
      </>
    )}
  </section>
);

const Income: React.FC<{ data: OverviewResponse; currency: string }> = ({ data, currency }) => {
  const lines = incomeLines(data);
  const { left_out: leftOut } = data.passive_income;
  const total = incomeFigure(data);
  return (
    <section aria-label="Income" className="min-w-0">
      <ColumnTitle title="Income / month" total={total.kind === "unknown" ? undefined : figureText(total, (amount) => formatMoney(amount, currency))} />
      {lines.length === 0 && <p className={clsx("py-3 text-sm", MUTED)}>No income is read yet.</p>}
      <ul className="divide-y divide-slate-100 dark:divide-slate-800/70">
        {lines.map(({ source, label, income }) => {
          const to = ACCOUNT_PAGE[source];
          return (
            <li key={source} className="py-3">
              <div className="flex items-baseline justify-between gap-3">
                <p className="min-w-0 text-sm font-medium text-slate-800 dark:text-slate-100">
                  {to ? (
                    <Link to={to} className="hover:underline">
                      {label} ›
                    </Link>
                  ) : (
                    label
                  )}
                </p>
                <p className="shrink-0 text-sm font-semibold tabular-nums text-emerald-700 dark:text-emerald-400">{formatMoney(income.per_month_chf, currency)}</p>
              </div>
              <p className={clsx("mt-1 text-xs", MUTED)}>
                {incomeBasis(income)}
                {income.note && <span className="block text-amber-600 dark:text-amber-400">{income.note}</span>}
              </p>
            </li>
          );
        })}
      </ul>
      {leftOut.length > 0 && (
        <p className={clsx("mt-3 text-xs", MUTED)}>
          Income not known for {leftOut.join(", ")}
          {lines.length > 0 && ": the total is a floor"}.
        </p>
      )}
    </section>
  );
};

const Expenses: React.FC<{ data: OverviewResponse; currency: string; onCostsChanged: () => void }> = ({ data, currency, onCostsChanged }) => {
  const spending = spendingFigure(data);
  const label = data.spending.month ? `Measured spending in ${monthName(data.spending.month)}` : "Measured spending last month";
  const { items, per_month_chf: costsTotal } = data.expenses;
  const [editing, setEditing] = useState(false);
  return (
    <section aria-label="Expenses" className="min-w-0">
      <ColumnTitle title="Expenses / month" total={costsTotal === null ? undefined : formatMoneyExact(costsTotal, currency)} />
      <ul className="divide-y divide-slate-100 dark:divide-slate-800/70">
        <li className="py-3">
          <div className="flex items-baseline justify-between gap-3">
            <p className="text-sm font-medium text-slate-800 dark:text-slate-100">Monthly costs you entered</p>
            {costsTotal === null && <p className="shrink-0 text-sm font-semibold text-slate-800 dark:text-slate-100">None entered</p>}
          </div>
          <p className={clsx("mt-1 text-xs", MUTED)}>
            Typed in by you, not measured from the bank.
            {" "}
            <Button size="sm" variant="ghost" className="ml-1" onClick={() => setEditing((on) => !on)} aria-expanded={editing}>
              {editing ? "Close" : "Edit costs"}
            </Button>
          </p>
          {items.length > 0 && (
            <ul aria-label="Costs you entered" className="mt-2 space-y-1">
              {items.map((cost) => (
                <li key={cost.id} className="flex items-baseline justify-between gap-3 text-sm">
                  <span className="min-w-0 truncate text-slate-600 dark:text-slate-300">{cost.name}</span>
                  <span className="shrink-0 tabular-nums text-slate-700 dark:text-slate-200">{formatMoneyExact(cost.per_month_chf, currency)}</span>
                </li>
              ))}
            </ul>
          )}
          {editing && <FixedCostsEditor onChanged={onCostsChanged} />}
        </li>
        <li className="py-3">
          <div className="flex items-baseline justify-between gap-3">
            <p className="text-sm font-medium text-slate-800 dark:text-slate-100">{label}</p>
            <p className="shrink-0 text-sm font-semibold tabular-nums text-slate-800 dark:text-slate-100">
              {spending.kind === "unknown" ? "Not known" : formatMoney(spending.amount, currency)}
            </p>
          </div>
          <p className={clsx("mt-1 text-xs", MUTED)}>
            {spending.kind === "unknown"
              ? spending.why
              : "Bank lines and cash withdrawals, all kinds together, not split into recurring and one-off. Not added to the total above."}
          </p>
        </li>
      </ul>
    </section>
  );
};

const Liabilities: React.FC<{ data: OverviewResponse; currency: string }> = ({ data, currency }) => {
  const { debts } = data.liabilities;
  return (
    <section aria-label="Liabilities" className="min-w-0">
      <ColumnTitle title="Liabilities" total={data.debts_chf > 0 ? formatMoney(data.debts_chf, currency) : undefined} />
      {debts.length === 0 && <p className={clsx("py-3 text-sm", MUTED)}>No debt is recorded. Monthly costs are under Expenses.</p>}
      <ul className="divide-y divide-slate-100 dark:divide-slate-800/70">
        {debts.map((debt) => (
          <li key={debt.source} className="py-3">
            <div className="flex items-baseline justify-between gap-3">
              <p className="text-sm font-medium text-slate-800 dark:text-slate-100">{debt.label}</p>
              <p className="shrink-0 text-sm font-semibold tabular-nums text-red-600 dark:text-red-400">{formatMoney(debt.owed_chf, currency)}</p>
            </div>
            <p className={clsx("mt-1 text-xs", MUTED)}>Owed. What it costs each month is not known.</p>
          </li>
        ))}
      </ul>
    </section>
  );
};

const OverviewPage: React.FC = () => {
  const api = useApiClient();
  const { currency } = useDisplayCurrency();
  const [data, setData] = useState<OverviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setData(await api.getOverview(currency));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [api, currency]);

  useEffect(() => {
    load();
  }, [load]);

  const cur = data?._fx?.currency ?? "CHF";
  const notice = data ? unreadNotice(data) : null;

  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-medium text-slate-500 dark:text-slate-400">Overview</h2>
        <CurrencyToggle size="sm" />
      </div>

      <DataState loading={loading && !data} error={error} empty={!data}>
        {data && (
          <>
            <Headline data={data} currency={cur} />
            <section aria-label="Income statement" className="space-y-4">
              <StatementTitle title="Income statement" what="What comes in and what goes out each month." />
              <div className="grid gap-8 md:grid-cols-2 md:gap-10">
                <Income data={data} currency={cur} />
                <Expenses data={data} currency={cur} onCostsChanged={load} />
              </div>
            </section>
            <section aria-label="Balance sheet" className="space-y-4">
              <StatementTitle title="Balance sheet" what="What you own and what you owe today." />
              <div className="grid gap-8 md:grid-cols-2 md:gap-10">
                <Assets data={data} currency={cur} year={new Date().getFullYear()} />
                <Liabilities data={data} currency={cur} />
              </div>
            </section>
            <ReturnsSection currency={currency} />
            <footer className={clsx("space-y-1 border-t border-slate-200 pt-4 text-sm dark:border-slate-800", MUTED)}>
              <p>
                Net worth read so far{" "}
                <span className="font-semibold tabular-nums text-slate-800 dark:text-slate-100">{formatMoney(data.total_chf, cur)}</span>
                {data._fx?.stale && <span className="ml-2 text-xs text-amber-600 dark:text-amber-400">Old exchange rate</span>}
              </p>
              {notice && <p>{notice}</p>}
              <p>
                <Link to="/net-worth" className="font-medium text-blue-600 hover:underline dark:text-blue-400">
                  Net worth over time ›
                </Link>
              </p>
            </footer>
          </>
        )}
      </DataState>
    </div>
  );
};

export default OverviewPage;
