import React, { useCallback, useEffect, useState } from "react";
import clsx from "clsx";

import { useApiClient } from "@/hooks/useApiClient";
import { DataState } from "@/components/DataState";
import { ExchangesSection } from "@/components/ExchangesSection";
import { WalletsSection } from "@/components/WalletsSection";
import { Change, Mark, PnlGraph, Row } from "@/components/PnlList";
import {
  COIN_ORDERS,
  COIN_ORDER_KEY,
  CRYPTO_VIEWS,
  CRYPTO_VIEW_KEY,
  coinAtPlaceLine,
  coinLook,
  coinTotals,
  costedPartLine,
  heldDetail,
  iconsBySymbol,
  notSplitDetail,
  orderCoins,
  orderedChange,
  readCoinOrder,
  readCryptoView,
  sameTickerNote,
  storyLine,
  type CoinOrder,
  type CryptoView,
} from "@/lib/coins";
import { formatChange, formatMoney } from "@/lib/format";
import type { CryptoHoldingsResponse, HeldCoin } from "@/lib/types";
import names from "../assets/coins/names.json";

/** The bundled coin icons (CC0, see assets/coins/LICENSE.md): one file each, loaded only for coins shown. */
const ICONS = iconsBySymbol(
  import.meta.glob<string>("../assets/coins/*.svg", { eager: true, query: "?no-inline", import: "default" })
);
const NAMES = new Map(Object.entries(names));
const BINANCE = "binance";

/** Why Binance's part of a coin has no line, in the words the page uses elsewhere. */
const NO_LINE = {
  cost_unknown: "No profit and loss line: most of this coin at Binance is not in its history, so its cost there is unknown.",
  no_price: "No profit and loss line: no market prices this coin.",
};

/** Binance's part of a coin over time: the only place that keeps a coin's past. */
const BinancePart: React.FC<{ coin: HeldCoin; ticker: string }> = ({ coin, ticker }) => {
  const api = useApiClient();
  const load = useCallback(() => api.getCoinPnl(ticker), [api, ticker]);
  const story = coin.story ? storyLine(coin.story) : "";
  const elsewhere = coin.places.length > 1;
  return (
    <div className="pt-2">
      {elsewhere && <p className="text-slate-700 dark:text-slate-300">At Binance</p>}
      <PnlGraph label={`${ticker} at Binance`} load={load} noLine={NO_LINE} />
      {story && <p>{story}</p>}
    </div>
  );
};

/** A coin, once over every place: what it is worth and what it made, as the order chosen measures it; a tap shows where it is held and how it got there. */
const HeldCoinRow: React.FC<{ coin: HeldCoin; order: CoinOrder }> = ({ coin, order }) => {
  const look = coinLook(coin.ticker, ICONS, NAMES);
  const atBinance = coin.places.find((place) => place.place === BINANCE);
  const costed = costedPartLine(coin, formatMoney);
  const note = sameTickerNote(coin);
  return (
    <Row
      mark={<Mark icon={look.icon} letter={look.letter} />}
      name={look.name}
      detail={heldDetail(coin)}
      worth={coin.worth_chf}
      change={orderedChange(coin, order, formatChange)}
      more={
        <>
          {costed && coin.cost && (
            <p className="pb-1 text-slate-700 dark:text-slate-300">
              {costed} · <Change amount={coin.cost.worth_chf - coin.cost.cost_chf} />
            </p>
          )}
          {coin.places.map((place) => (
            <p key={place.place}>{coinAtPlaceLine(place, formatMoney)}</p>
          ))}
          {note && <p>{note}</p>}
          {atBinance && <BinancePart coin={coin} ticker={atBinance.ticker} />}
        </>
      }
    />
  );
};

const nameOf = (coin: HeldCoin): string => coinLook(coin.ticker, ICONS, NAMES).name;

/** How the coins are ordered: by worth, by profit either way, or by name. */
const OrderPicker: React.FC<{ order: CoinOrder; onChange: (order: CoinOrder) => void }> = ({ order, onChange }) => (
  <select
    aria-label="Sort coins"
    value={order}
    onChange={(event) => onChange(readCoinOrder(event.target.value))}
    className="min-h-11 rounded-full border-0 bg-slate-100 py-2 pl-4 pr-9 text-sm font-medium text-slate-700 dark:bg-slate-900 dark:text-slate-200"
  >
    {COIN_ORDERS.map((option) => (
      <option key={option.order} value={option.order}>
        {option.label}
      </option>
    ))}
  </select>
);

/** Every coin once in the order chosen, small ones folded; then what is not split by coin, so the list adds up to the total. */
const CoinsSection: React.FC<{ data: CryptoHoldingsResponse }> = ({ data }) => {
  const [order, setOrder] = useState<CoinOrder>(() => readCoinOrder(localStorage.getItem(COIN_ORDER_KEY)));
  if (data.coins.length === 0 && data.not_split.length === 0) {
    return <p className="text-sm text-slate-500 dark:text-slate-400">No coins yet: they appear after the next sync.</p>;
  }
  const choose = (chosen: CoinOrder) => {
    setOrder(chosen);
    localStorage.setItem(COIN_ORDER_KEY, chosen);
  };
  const { shown, small } = orderCoins(data.coins, order, nameOf);
  const totals = coinTotals(data.coins);
  return (
    <section>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-medium tabular-nums text-slate-700 dark:text-slate-200">
          {totals.cost_chf > 0 && (
            <>
              Known cost {formatMoney(totals.cost_chf)} · <Change amount={totals.change_chf} />
            </>
          )}
        </p>
        <OrderPicker order={order} onChange={choose} />
      </div>
      <div className="mt-2">
        {shown.map((coin) => (
          <HeldCoinRow key={coin.key} coin={coin} order={order} />
        ))}
        {small && (
          <Row
            mark={<Mark icon={null} letter={String(small.count)} />}
            name="Small coins"
            detail={small.tickers.join(", ")}
            worth={small.worth_chf}
          />
        )}
        {data.not_split.map((line) => (
          <Row
            key={line.place}
            mark={<Mark icon={null} letter={line.name.charAt(0)} />}
            name={line.name}
            detail={notSplitDetail(line)}
            worth={line.worth_chf}
          />
        ))}
      </div>
    </section>
  );
};

/** Coins, exchanges or wallets: the same crypto, seen three ways. */
const ViewSwitch: React.FC<{ view: CryptoView; onChange: (view: CryptoView) => void }> = ({ view, onChange }) => (
  <div role="group" aria-label="Show by" className="grid grid-cols-3 gap-1 rounded-full bg-slate-100 p-1 text-sm font-medium dark:bg-slate-900">
    {CRYPTO_VIEWS.map((option) => (
      <button
        key={option.view}
        type="button"
        aria-pressed={option.view === view}
        onClick={() => onChange(option.view)}
        className={clsx(
          "rounded-full py-1.5 transition-colors",
          option.view === view
            ? "bg-white text-slate-900 shadow-sm dark:bg-slate-700 dark:text-slate-50"
            : "text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200"
        )}
      >
        {option.label}
      </button>
    ))}
  </div>
);

/** All the crypto held, then each coin once over every place; or each exchange, or each wallet. */
const CryptoPage: React.FC = () => {
  const api = useApiClient();
  const [data, setData] = useState<CryptoHoldingsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<CryptoView>(() => readCryptoView(localStorage.getItem(CRYPTO_VIEW_KEY)));

  useEffect(() => {
    api.getCryptoHoldings().then(setData, (e: Error) => setError(e.message));
  }, [api]);

  const choose = (chosen: CryptoView) => {
    setView(chosen);
    localStorage.setItem(CRYPTO_VIEW_KEY, chosen);
  };

  return (
    <div className="mx-auto max-w-xl space-y-6">
      <h2 className="text-sm font-medium text-slate-500 dark:text-slate-400">Crypto</h2>

      <DataState loading={!data && !error} error={error} empty={false}>
        {data && (
          <>
            <section>
              <p className="text-4xl font-semibold tracking-tight tabular-nums text-slate-900 dark:text-slate-50">
                {formatMoney(data.crypto_chf)}
              </p>
              <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">All crypto accounts</p>
            </section>

            <ViewSwitch view={view} onChange={choose} />

            {view === "coins" && <CoinsSection data={data} />}
            {view === "exchanges" && <ExchangesSection places={data.places.filter((place) => place.kind !== "wallet")} />}
            {view === "wallets" && <WalletsSection />}
          </>
        )}
      </DataState>
    </div>
  );
};

export default CryptoPage;
