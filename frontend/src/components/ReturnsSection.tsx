import React, { useEffect, useState } from "react";
import clsx from "clsx";

import { useApiClient } from "@/hooks/useApiClient";
import { DataState } from "@/components/DataState";
import { formatChange, formatMoney, formatMonthYear } from "@/lib/format";
import {
  METHOD, RATES, YEARLY, accountParts, assumedLine, coverageLine, movesLine, returnFigure, splitClosed, yearlyLine, type ReturnFigure,
} from "@/lib/returns";
import type { AccountReturn, ReturnsResponse } from "@/lib/types";

const MUTED = "text-slate-500 dark:text-slate-400";

const TONE: Record<ReturnFigure["tone"], string> = {
  up: "text-emerald-700 dark:text-emerald-400",
  down: "text-red-600 dark:text-red-400",
  flat: "text-slate-700 dark:text-slate-200",
};

const Figure: React.FC<{ figure: ReturnFigure; className?: string }> = ({ figure, className }) => (
  <span className={clsx("tabular-nums", figure.kind === "not_known" ? MUTED : TONE[figure.tone], className)}>{figure.text}</span>
);

/** An account whose put in is not known: its value, and why, with no figure in place of the return. */
const NotKnownRow: React.FC<{ account: AccountReturn; money: (amount: number) => string }> = ({ account, money }) => (
  <li className="py-3">
    <div className="flex items-baseline justify-between gap-3">
      <p className="min-w-0 text-sm font-medium text-slate-800 dark:text-slate-100">{account.name}</p>
      <p className="shrink-0 text-sm tabular-nums text-slate-700 dark:text-slate-200">
        {account.value_chf === null ? "—" : money(account.value_chf)}
      </p>
    </div>
    <p className={clsx("mt-0.5 text-xs", MUTED)}>
      <span className="font-medium">Put in: not known</span>: {account.not_known}.
    </p>
  </li>
);

/** An account whose put in is known: its return, and a tap opens what it is made of. */
const AccountRow: React.FC<{ account: AccountReturn; currency: string }> = ({ account, currency }) => {
  const money = (amount: number) => formatMoney(amount, currency);
  const figure = returnFigure(account);
  const own = account.from_own_accounts_chf ?? 0;
  return (
    <li>
      <details className="group py-3">
        <summary className="cursor-pointer list-none">
          <span className="flex items-baseline justify-between gap-3">
            <span className="min-w-0 text-sm font-medium text-slate-800 dark:text-slate-100">
              {account.name}
              <span className={clsx("ml-1.5 inline-block transition-transform group-open:rotate-90", MUTED)}>›</span>
            </span>
            <span className="shrink-0 text-sm">
              {account.value_chf !== null && (
                <span className={clsx("mr-2 tabular-nums", MUTED)}>{money(account.value_chf)} </span>
              )}
              <Figure figure={figure} className="font-semibold" />
            </span>
          </span>
          <span className={clsx("block text-right text-xs tabular-nums", MUTED)}>{yearlyLine(account)}</span>
        </summary>
        <dl className="mt-2 space-y-1 rounded-lg bg-slate-50 p-3 text-xs dark:bg-slate-800/50">
          {accountParts(account).map((part) => (
            <div key={part.label} className="flex justify-between gap-3">
              <dt className={MUTED}>{part.label}</dt>
              <dd className="tabular-nums text-slate-800 dark:text-slate-100">
                {part.signed ? formatChange(part.amount, currency) : money(part.amount)}
              </dd>
            </div>
          ))}
          {account.since && <p className={MUTED}>Since {formatMonthYear(account.since)}.</p>}
          {account.assumed && (
            <p className={MUTED}>
              <span className="font-medium">Assumed</span>: {account.assumed}.
            </p>
          )}
          {Math.abs(own) >= 0.5 && (
            <p className={MUTED}>
              {own > 0
                ? `${money(own)} of the put in came from your other accounts.`
                : `${money(-own)} went on to your other accounts.`}
            </p>
          )}
        </dl>
      </details>
    </li>
  );
};

const Row: React.FC<{ account: AccountReturn; currency: string }> = ({ account, currency }) =>
  account.not_known ? (
    <NotKnownRow account={account} money={(amount) => formatMoney(amount, currency)} />
  ) : (
    <AccountRow account={account} currency={currency} />
  );

/** The accounts that hold nothing any more, folded under one line: what they gained or lost is in the total. */
const ClosedRows: React.FC<{ accounts: AccountReturn[]; currency: string }> = ({ accounts, currency }) => (
  <li>
    <details className="py-3">
      <summary className="cursor-pointer text-sm font-medium text-slate-800 dark:text-slate-100">
        Closed or emptied ({accounts.length})
      </summary>
      <ul aria-label="Closed or emptied accounts" className="mt-1 divide-y divide-slate-100 pl-4 dark:divide-slate-800/70">
        {accounts.map((account) => (
          <Row key={account.key} account={account} currency={currency} />
        ))}
      </ul>
    </details>
  </li>
);

/** The return over the accounts whose put in is known, then one line per account. */
export const ReturnsSection: React.FC<{ currency: string }> = ({ currency }) => {
  const api = useApiClient();
  const [data, setData] = useState<ReturnsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    setError(null);
    api
      .getReturns(currency)
      .then((body) => current && setData(body))
      .catch((e: Error) => current && setError(e.message));
    return () => {
      current = false;
    };
  }, [api, currency]);

  const cur = data?._fx?.currency ?? "CHF";
  const money = (amount: number) => formatMoney(amount, cur);
  const assumed = data && assumedLine(data.total);
  const yearly = data && yearlyLine(data.total);
  const { open, closed } = splitClosed(data?.accounts ?? []);

  return (
    <section aria-label="Returns" className="space-y-4">
      <div>
        <h3 className="text-lg font-semibold tracking-tight text-slate-900 dark:text-slate-50">Returns</h3>
        <p className={clsx("text-xs", MUTED)}>What your accounts gained against the money you put in.</p>
      </div>
      <DataState loading={!data && !error} error={error} empty={false}>
        {data && (
          <div className="grid gap-8 md:grid-cols-2 md:gap-10">
            <div aria-label="Total return" className="min-w-0 space-y-2">
              <p className="text-4xl font-semibold tracking-tight">
                <Figure figure={returnFigure(data.total)} />
              </p>
              {yearly && <p className={clsx("text-sm tabular-nums", MUTED)}>{yearly}</p>}
              {data.total.gain_chf !== null && data.total.put_in_chf !== null && data.total.value_chf !== null && (
                <p className="text-sm text-slate-700 dark:text-slate-200">
                  Gain <span className="font-semibold tabular-nums">{formatChange(data.total.gain_chf, cur)}</span> on{" "}
                  <span className="tabular-nums">{money(data.total.put_in_chf)}</span> put in, worth{" "}
                  <span className="tabular-nums">{money(data.total.value_chf)}</span> now.
                </p>
              )}
              <p className={clsx("text-xs", MUTED)}>{coverageLine(data.total, money)}</p>
              {assumed && <p className={clsx("text-xs", MUTED)}>{assumed}</p>}
              {data.total.left_out.length > 0 && (
                <p className={clsx("text-xs", MUTED)}>Left out, put in not known: {data.total.left_out.join(", ")}.</p>
              )}
            </div>
            <ul aria-label="Return of each account" className="min-w-0 divide-y divide-slate-100 dark:divide-slate-800/70">
              {open.map((account) => (
                <Row key={account.key} account={account} currency={cur} />
              ))}
              {closed.length > 0 && <ClosedRows accounts={closed} currency={cur} />}
            </ul>
            <div className={clsx("space-y-1 text-xs md:col-span-2", MUTED)}>
              <p>{METHOD}</p>
              <p>{YEARLY}</p>
              <p>{RATES}</p>
              {movesLine(data.moves).map((line) => (
                <p key={line}>{line}</p>
              ))}
            </div>
          </div>
        )}
      </DataState>
    </section>
  );
};
