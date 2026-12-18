import type { DashboardResponse, HistoryGap, SourceInfo } from "./types";

const LOCALE = "de-CH";

export function formatMoney(amount: number, currency = "CHF"): string {
  return new Intl.NumberFormat(LOCALE, {
    style: "currency",
    currency,
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  }).format(amount);
}

/** Like `formatMoney`, with the centimes when the amount has them: "CHF 461.45", "CHF 600". */
export function formatMoneyExact(amount: number, currency = "CHF"): string {
  return new Intl.NumberFormat(LOCALE, {
    style: "currency",
    currency,
    minimumFractionDigits: Number.isInteger(amount) ? 0 : 2,
    maximumFractionDigits: 2,
  }).format(amount);
}

/** "$ 12.54", "CHF 1'237.40": always to the cent, as a statement gives it. */
export function formatCents(amount: number, currency: string): string {
  return new Intl.NumberFormat(LOCALE, {
    style: "currency",
    currency,
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(amount);
}

/** "+$ 0.03", "−$ 237.46", "±$ 0.00": to the cent, the sign always shown. */
export function formatChangeCents(amount: number, currency: string): string {
  const cents = Math.round(amount * 100);
  const sign = cents > 0 ? "+" : cents < 0 ? "−" : "±";
  return `${sign}${formatCents(Math.abs(cents) / 100, currency)}`;
}

/** "+1’500 CHF", "−200 CHF", "±0 CHF": the sign is always shown. */
export function formatChange(amount: number, currency = "CHF"): string {
  const rounded = Math.round(amount);
  const sign = rounded > 0 ? "+" : rounded < 0 ? "−" : "±";
  return `${sign}${formatMoney(Math.abs(rounded), currency)}`;
}

/** A UTC timestamp → "Nov". */
export function formatMonthShort(at: number): string {
  return new Date(at).toLocaleString("en-GB", { month: "short", timeZone: "UTC" });
}

/** A UTC timestamp → "2026". */
export function formatYear(at: number): string {
  return String(new Date(at).getUTCFullYear());
}

/** "2026-11-04" or "2026-11" → "Nov 2026". */
export function formatMonthYear(isoDate: string): string {
  const [year, mon] = isoDate.split("-").map(Number);
  return new Date(Date.UTC(year, mon - 1, 1)).toLocaleString("en-GB", { month: "short", year: "numeric", timeZone: "UTC" });
}

/** "2026-11" → "November 2026". */
export function formatMonthLong(month: string): string {
  const [year, mon] = month.split("-").map(Number);
  return new Date(Date.UTC(year, mon - 1, 1)).toLocaleString("en-GB", { month: "long", year: "numeric", timeZone: "UTC" });
}

/** "2026-06-03" → "3 Jun"; adds the year when it is not `currentYear`. */
export function formatDay(isoDate: string, currentYear: number): string {
  const [year, mon, day] = isoDate.slice(0, 10).split("-").map(Number);
  const date = new Date(Date.UTC(year, mon - 1, day));
  return date.toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    ...(year !== currentYear ? { year: "numeric" } : {}),
    timeZone: "UTC",
  });
}

/** Whole days from `iso` to `now`, by calendar day in local time. */
export function daysAgo(iso: string, now: Date): number {
  const then = new Date(iso);
  const day = (d: Date) => Date.UTC(d.getFullYear(), d.getMonth(), d.getDate());
  return Math.round((day(now) - day(then)) / 86_400_000);
}

/** A past moment in local time: "today 06:00", "yesterday 06:00", else "3 Jun" (with the year when it differs). */
export function formatMoment(iso: string, now: Date): string {
  const then = new Date(iso);
  const days = daysAgo(iso, now);
  const time = then.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  if (days <= 0) return `today ${time}`;
  if (days === 1) return `yesterday ${time}`;
  const local = `${then.getFullYear()}-${String(then.getMonth() + 1).padStart(2, "0")}-${String(then.getDate()).padStart(2, "0")}`;
  return formatDay(local, now.getFullYear());
}

/** "Neon until Apr 2026", "Binance Jan 2023 – Mar 2024", "Wise from Dec 2025", "IBKR": one gap as a month range. */
export function formatGap(gap: HistoryGap): string {
  if (gap.start !== null && gap.end !== null) return `${gap.label} ${formatMonthYear(gap.start)} – ${formatMonthYear(gap.end)}`;
  if (gap.end !== null) return `${gap.label} until ${formatMonthYear(gap.end)}`;
  if (gap.start !== null) return `${gap.label} from ${formatMonthYear(gap.start)}`;
  return gap.label;
}

// The daily sync runs at 06:00; missing more than one run means it has stopped.
const SYNC_LATE_AFTER_DAYS = 2;

export interface SyncStatus {
  /** "Synced today 06:01", or "Sync failed, figures from 9 Dec" when the latest sync of a source failed. */
  text: string;
  /** Which sources failed and why, in plain words; null when nothing failed. */
  reason: string | null;
  tone: "ok" | "late" | "failed";
}

/** "Binance", "Binance and Wise", "Binance, Wise and IBKR". */
function joinLabels(labels: string[]): string {
  return labels.length < 2 ? labels.join("") : `${labels.slice(0, -1).join(", ")} and ${labels[labels.length - 1]}`;
}

function failureReason(failing: SourceInfo[]): string {
  const byReason = new Map<string, string[]>();
  for (const info of failing) {
    const reason = info.sync_message ?? "";
    byReason.set(reason, [...(byReason.get(reason) ?? []), info.label]);
  }
  return [...byReason].map(([reason, labels]) => `${joinLabels(labels)}: ${reason}`).join(" · ");
}

/** The dashboard's sync line: when the last good sync ran, or that the latest one failed and how old the figures are. */
export function syncStatus(data: Pick<DashboardResponse, "sources" | "last_sync_at">, now: Date): SyncStatus {
  const sources = Object.values(data.sources);
  const failing = sources.filter((s) => s.sync_error);
  if (failing.length === 0) {
    const at = data.last_sync_at;
    return {
      text: `Synced ${at ? formatMoment(at, now) : "never"}`,
      reason: null,
      tone: !at || daysAgo(at, now) > SYNC_LATE_AFTER_DAYS ? "late" : "ok",
    };
  }
  const automatic = sources.filter((s) => s.kind === "automatic");
  const who = failing.length === automatic.length ? "Sync" : `${joinLabels(failing.map((s) => s.label))} sync`;
  const oldest = failing.map((s) => s.as_of).filter((d) => d !== null).sort()[0];
  const figures = oldest ? `figures from ${formatDay(oldest, now.getFullYear())}` : "no figures yet";
  return { text: `${who} failed, ${figures}`, reason: failureReason(failing), tone: "failed" };
}
