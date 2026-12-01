import React, { useCallback, useEffect, useState } from "react";
import { useApiClient } from "@/hooks/useApiClient";
import { Button } from "@/components/ui/Button";
import { parsePositiveAmount } from "@/lib/amount";
import { formatMoney } from "@/lib/format";
import type { CashWithdrawal } from "@/lib/types";

const INPUT =
  "block w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder-slate-400 focus:border-brand-500 focus:outline-none focus:ring-1 focus:ring-brand-500 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100 dark:placeholder-slate-500";
const LABEL = "mb-1 block text-sm font-medium text-slate-700 dark:text-slate-300";
const HEADING = "text-lg font-semibold text-slate-800 dark:text-slate-100";

type Status = { ok: boolean; msg: string } | null;

const StatusLine: React.FC<{ status: Status }> = ({ status }) =>
  status ? (
    <p className={`text-sm ${status.ok ? "text-green-600 dark:text-green-400" : "text-red-600 dark:text-red-400"}`}>
      {status.msg}
    </p>
  ) : null;

const todayIso = () => new Date().toLocaleDateString("sv-SE"); // YYYY-MM-DD in local time

const ASSET_CLASSES: Array<{ value: string; label: string }> = [
  { value: "cash", label: "Cash — available" },
  { value: "stock", label: "Stocks — invested" },
  { value: "etf", label: "ETF / fund — invested" },
  { value: "crypto", label: "Crypto — invested" },
  { value: "pension", label: "Pension (2nd / 3rd pillar) — locked" },
  { value: "real_estate", label: "Real estate — locked" },
  { value: "other", label: "Other — locked" },
];

const CURRENCIES = ["CHF", "USD", "EUR", "GBP"];

const UpdatePage: React.FC = () => {
  const api = useApiClient();

  const [hLabel, setHLabel] = useState("");
  const [hAssetClass, setHAssetClass] = useState("cash");
  const [hAmount, setHAmount] = useState("");
  const [hCurrency, setHCurrency] = useState("CHF");
  const [status, setStatus] = useState<Status>(null);
  const [submitting, setSubmitting] = useState(false);

  const [cashAmount, setCashAmount] = useState("");
  const [cashDate, setCashDate] = useState(todayIso);
  const [cashNote, setCashNote] = useState("");
  const [cashStatus, setCashStatus] = useState<Status>(null);
  const [cashSaving, setCashSaving] = useState(false);
  const [withdrawals, setWithdrawals] = useState<CashWithdrawal[]>([]);

  const loadCurrent = useCallback(async () => {
    try {
      const cash = await api.listCashWithdrawals();
      setWithdrawals(cash.withdrawals.slice(0, 5));
    } catch {
      // The forms still work; only the recent withdrawals are missing.
    }
  }, [api]);

  useEffect(() => {
    loadCurrent();
  }, [loadCurrent]);

  const handleCash = async (e: React.FormEvent) => {
    e.preventDefault();
    const amount = parsePositiveAmount(cashAmount);
    if (!amount.ok) {
      setCashStatus({ ok: false, msg: amount.message });
      return;
    }
    const num = amount.value;
    setCashSaving(true);
    setCashStatus(null);
    try {
      await api.addCashWithdrawal({ amount_chf: num, date: cashDate, note: cashNote.trim() || undefined });
      setCashStatus({ ok: true, msg: `${formatMoney(num)} cash recorded.` });
      setCashAmount("");
      setCashNote("");
      setCashDate(todayIso());
      loadCurrent();
    } catch (err) {
      setCashStatus({ ok: false, msg: (err as Error).message });
    } finally {
      setCashSaving(false);
    }
  };

  const removeCash = async (id: number) => {
    try {
      await api.deleteCashWithdrawal(id);
      loadCurrent();
    } catch (err) {
      setCashStatus({ ok: false, msg: (err as Error).message });
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const amount = parsePositiveAmount(hAmount);
    if (!hLabel.trim()) {
      setStatus({ ok: false, msg: "Please enter a name for the holding." });
      return;
    }
    if (!amount.ok) {
      setStatus({ ok: false, msg: amount.message });
      return;
    }
    const num = amount.value;
    setSubmitting(true);
    setStatus(null);
    try {
      const res = await api.addHolding({
        label: hLabel.trim(),
        asset_class: hAssetClass,
        amount: num,
        currency: hCurrency,
      });
      const chf = res.holding.value_chf.toLocaleString("de-CH", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      const fxNote =
        hCurrency !== "CHF"
          ? ` (${hCurrency} → CHF @ ${res.fx.rate}${res.fx.stale ? ", stale rate" : ""})`
          : "";
      setStatus({ ok: true, msg: `Saved "${hLabel.trim()}" — CHF ${chf}${fxNote}.` });
      setHLabel("");
      setHAmount("");
      setHCurrency("CHF");
      setHAssetClass("cash");
    } catch (err) {
      setStatus({ ok: false, msg: (err as Error).message });
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="mx-auto max-w-md space-y-10">
      <section className="space-y-4">
        <h2 className={HEADING}>Cash withdrawal</h2>
        <form onSubmit={handleCash} className="space-y-3">
          <div className="flex gap-2">
            <div className="flex-1">
              <label className={LABEL} htmlFor="cash-amount">Amount (CHF)</label>
              <input
                id="cash-amount"
                type="text"
                inputMode="decimal"
                value={cashAmount}
                onChange={(e) => setCashAmount(e.target.value)}
                placeholder="e.g. 200"
                className={INPUT}
              />
            </div>
            <div className="w-40">
              <label className={LABEL} htmlFor="cash-date">Date</label>
              <input id="cash-date" type="date" value={cashDate} onChange={(e) => setCashDate(e.target.value)} className={INPUT} />
            </div>
          </div>
          <div>
            <label className={LABEL} htmlFor="cash-note">Note</label>
            <input
              id="cash-note"
              type="text"
              value={cashNote}
              onChange={(e) => setCashNote(e.target.value)}
              placeholder="Optional"
              className={INPUT}
            />
          </div>
          <Button type="submit" disabled={cashSaving}>
            {cashSaving ? "Saving…" : "Record cash"}
          </Button>
          <StatusLine status={cashStatus} />
        </form>
        {withdrawals.length > 0 && (
          <ul className="divide-y divide-slate-200 text-sm dark:divide-slate-800">
            {withdrawals.map((w) => (
              <li key={w.id} className="flex items-center justify-between gap-3 py-2">
                <span className="min-w-0 truncate text-slate-600 dark:text-slate-300">
                  {w.date}
                  {w.note ? ` · ${w.note}` : ""}
                </span>
                <span className="flex items-center gap-3">
                  <span className="tabular-nums text-slate-800 dark:text-slate-100">{formatMoney(w.amount_chf)}</span>
                  <button
                    type="button"
                    onClick={() => removeCash(w.id)}
                    aria-label={`Delete ${w.date} withdrawal`}
                    className="text-slate-400 hover:text-red-600"
                  >
                    ×
                  </button>
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="space-y-4">
        <h2 className={HEADING}>Other holding</h2>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label className={LABEL} htmlFor="h-label">Name</label>
            <input
              id="h-label"
              type="text"
              value={hLabel}
              onChange={(e) => setHLabel(e.target.value)}
              placeholder="e.g. UBS fund, Pillar 3a"
              className={INPUT}
            />
          </div>
          <div>
            <label className={LABEL} htmlFor="h-class">Category</label>
            <select id="h-class" value={hAssetClass} onChange={(e) => setHAssetClass(e.target.value)} className={INPUT}>
              {ASSET_CLASSES.map((ac) => (
                <option key={ac.value} value={ac.value}>
                  {ac.label}
                </option>
              ))}
            </select>
          </div>
          <div className="flex gap-2">
            <div className="flex-1">
              <label className={LABEL} htmlFor="h-amount">Amount</label>
              <input
                id="h-amount"
                type="text"
                inputMode="decimal"
                value={hAmount}
                onChange={(e) => setHAmount(e.target.value)}
                placeholder="e.g. 12000"
                className={INPUT}
              />
            </div>
            <div className="w-28">
              <label className={LABEL} htmlFor="h-currency">Currency</label>
              <select id="h-currency" value={hCurrency} onChange={(e) => setHCurrency(e.target.value)} className={INPUT}>
                {CURRENCIES.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <Button type="submit" disabled={submitting}>
            {submitting ? "Saving…" : "Save holding"}
          </Button>
          <StatusLine status={status} />
        </form>
      </section>
    </div>
  );
};

export default UpdatePage;
