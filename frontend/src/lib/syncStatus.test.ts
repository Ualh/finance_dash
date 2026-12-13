import { test } from "node:test";
import assert from "node:assert/strict";

import { syncStatus } from "./format.ts";
import type { SourceInfo } from "./types.ts";

const source = (label: string, overrides: Partial<SourceInfo> = {}): SourceInfo => ({
  source: label.toLowerCase(),
  label,
  kind: "automatic",
  as_of: "2026-12-09",
  age_days: 1,
  stale: false,
  action: "",
  total_chf: 100,
  last_updated: "2026-12-09T06:01:00+00:00",
  last_sync: "2026-12-10T06:01:00+00:00",
  sync_error: false,
  sync_message: null,
  note: null,
  asset_class: "cash",
  ...overrides,
});

const offline = { sync_error: true, sync_message: "could not connect (no network?)" };
const now = new Date("2026-12-10T09:00:00");

test("a sync that worked shows when it ran", () => {
  const status = syncStatus({ sources: { binance: source("Binance") }, last_sync_at: "2026-12-10T06:01:00" }, now);
  assert.deepEqual(status, { text: "Synced today 06:01", reason: null, tone: "ok" });
});

test("no sync yet, or none for more than two days, is late", () => {
  assert.equal(syncStatus({ sources: {}, last_sync_at: null }, now).tone, "late");
  assert.equal(syncStatus({ sources: {}, last_sync_at: null }, now).text, "Synced never");
  assert.equal(syncStatus({ sources: {}, last_sync_at: "2026-12-07T06:01:00" }, now).tone, "late");
});

test("when every source failed, it says so with the date of the figures and why", () => {
  const status = syncStatus(
    { sources: { binance: source("Binance", offline), wise: source("Wise", offline) }, last_sync_at: "2026-12-09T06:01:00" },
    now
  );
  assert.deepEqual(status, {
    text: "Sync failed, figures from 9 Dec",
    reason: "Binance and Wise: could not connect (no network?)",
    tone: "failed",
  });
});

test("when one source failed, it names it and gives the oldest figure date", () => {
  const status = syncStatus(
    {
      sources: {
        binance: source("Binance", { ...offline, as_of: "2026-12-08" }),
        wise: source("Wise", { as_of: "2026-12-10" }),
        ubs: source("UBS", { kind: "manual", as_of: "2026-11-01" }),
      },
      last_sync_at: "2026-12-10T06:01:00",
    },
    now
  );
  assert.equal(status.text, "Binance sync failed, figures from 8 Dec");
  assert.equal(status.reason, "Binance: could not connect (no network?)");
});

test("different reasons are listed apart, and a source that never synced has no figures", () => {
  const status = syncStatus(
    {
      sources: {
        binance: source("Binance", { ...offline, as_of: null }),
        wise: source("Wise", { sync_error: true, sync_message: "refused the API key", as_of: null }),
        ibkr: source("IBKR", { ...offline, as_of: null }),
      },
      last_sync_at: null,
    },
    now
  );
  assert.equal(status.text, "Sync failed, no figures yet");
  assert.equal(status.reason, "Binance and IBKR: could not connect (no network?) · Wise: refused the API key");
});
