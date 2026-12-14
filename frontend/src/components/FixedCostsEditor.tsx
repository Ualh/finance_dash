import React, { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/Button";
import { useApiClient } from "@/hooks/useApiClient";
import { parsePositiveAmount } from "@/lib/amount";
import { formatMoneyExact } from "@/lib/format";
import type { FixedCost } from "@/lib/types";

const INPUT =
  "block w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder-slate-400 focus:border-brand-500 focus:outline-none focus:ring-1 focus:ring-brand-500 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100 dark:placeholder-slate-500";

/** One cost's name and monthly amount, to add (no `cost`) or to change. */
const CostForm: React.FC<{
  cost?: FixedCost;
  submitLabel: string;
  onSubmit: (name: string, perMonth: number) => Promise<void>;
  onCancel?: () => void;
}> = ({ cost, submitLabel, onSubmit, onCancel }) => {
  const [name, setName] = useState(cost?.name ?? "");
  const [amount, setAmount] = useState(cost ? String(cost.per_month_chf) : "");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const adding = cost === undefined;

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    const parsed = parsePositiveAmount(amount);
    if (!name.trim()) return setError("Give the cost a name.");
    if (!parsed.ok) return setError(parsed.message);
    setSaving(true);
    setError(null);
    try {
      await onSubmit(name.trim(), parsed.value);
      if (adding) {
        setName("");
        setAmount("");
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-2">
      <div className="flex gap-2">
        <input
          type="text"
          value={name}
          onChange={(e) => setName(e.target.value)}
          aria-label={adding ? "New cost name" : `Name of ${cost.name}`}
          placeholder="e.g. Rent"
          className={`${INPUT} min-w-0`}
        />
        <input
          type="text"
          inputMode="decimal"
          value={amount}
          onChange={(e) => setAmount(e.target.value)}
          aria-label={adding ? "New cost CHF per month" : `CHF per month for ${cost.name}`}
          placeholder="CHF / month"
          className={`${INPUT} w-28 shrink-0`}
        />
      </div>
      <div className="flex items-center gap-2">
        <Button type="submit" size="sm" disabled={saving}>
          {saving ? "Saving…" : submitLabel}
        </Button>
        {onCancel && (
          <Button size="sm" variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
        )}
        {error && <p className="text-xs text-red-600 dark:text-red-400">{error}</p>}
      </div>
    </form>
  );
};

/** Add, change and delete the monthly fixed costs, always in CHF whatever currency the page shows. */
export const FixedCostsEditor: React.FC<{ onChanged: () => void }> = ({ onChanged }) => {
  const api = useApiClient();
  const [costs, setCosts] = useState<FixedCost[] | null>(null);
  const [editing, setEditing] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setCosts((await api.listFixedCosts()).fixed_costs);
    } catch (e) {
      setError((e as Error).message);
    }
  }, [api]);

  useEffect(() => {
    load();
  }, [load]);

  const changed = async () => {
    setEditing(null);
    await load();
    onChanged();
  };

  const remove = async (cost: FixedCost) => {
    setError(null);
    try {
      await api.deleteFixedCost(cost.id);
      await changed();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return (
    <div className="mt-3 space-y-3 rounded-xl border border-slate-200 bg-slate-50 p-3 dark:border-slate-800 dark:bg-slate-900/60">
      <p className="text-xs text-slate-500 dark:text-slate-400">Your monthly costs, in CHF.</p>
      {error && <p className="text-xs text-red-600 dark:text-red-400">{error}</p>}
      <ul className="divide-y divide-slate-200 dark:divide-slate-800">
        {(costs ?? []).map((cost) =>
          editing === cost.id ? (
            <li key={cost.id} className="py-2">
              <CostForm
                cost={cost}
                submitLabel="Save"
                onSubmit={async (name, per_month_chf) => {
                  await api.updateFixedCost(cost.id, { name, per_month_chf });
                  await changed();
                }}
                onCancel={() => setEditing(null)}
              />
            </li>
          ) : (
            <li key={cost.id} className="py-2 text-sm">
              <div className="flex items-baseline justify-between gap-3">
                <span className="min-w-0 truncate text-slate-700 dark:text-slate-200">{cost.name}</span>
                <span className="shrink-0 tabular-nums text-slate-800 dark:text-slate-100">{formatMoneyExact(cost.per_month_chf, "CHF")}</span>
              </div>
              <div className="mt-1 flex justify-end gap-1">
                <Button size="sm" variant="ghost" onClick={() => setEditing(cost.id)} aria-label={`Change ${cost.name}`}>
                  Change
                </Button>
                <Button size="sm" variant="ghost" onClick={() => remove(cost)} aria-label={`Delete ${cost.name}`}>
                  Delete
                </Button>
              </div>
            </li>
          )
        )}
      </ul>
      <CostForm
        submitLabel="Add cost"
        onSubmit={async (name, per_month_chf) => {
          await api.addFixedCost({ name, per_month_chf });
          await changed();
        }}
      />
    </div>
  );
};
