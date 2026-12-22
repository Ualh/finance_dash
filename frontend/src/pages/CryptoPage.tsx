import React, { useCallback, useEffect, useState } from "react";

import { useApiClient } from "@/hooks/useApiClient";
import { DataState } from "@/components/DataState";
import { PlacesSection } from "@/components/PlacesSection";
import { WalletsSection } from "@/components/WalletsSection";
import { Change, Mark, PnlGraph, Row } from "@/components/PnlList";
import { changeSinceCost, coinLook, coinTotals, formatQuantity, iconsBySymbol, splitSmall, storyLine } from "@/lib/coins";
import { formatMoment, formatMoney } from "@/lib/format";
import type { CoinPosition, CoinsResponse } from "@/lib/types";
import names from "../assets/coins/names.json";

/** The bundled coin icons (CC0, see assets/coins/LICENSE.md): one file each, loaded only for coins shown. */
const ICONS = iconsBySymbol(
  import.meta.glob<string>("../assets/coins/*.svg", { eager: true, query: "?no-inline", import: "default" })
);
const NAMES = new Map(Object.entries(names));

/** Why a coin has no line, in the words the page uses elsewhere. */
const NO_LINE = {
  cost_unknown: "No profit and loss line: most of this coin is not in the history, so its cost is unknown.",
  no_price: "No profit and loss line: no market prices this coin.",
};

/** A coin: what it is, how much is held, its worth and its change since cost; a tap shows its profit and loss over time and how it got there. */
const CoinRow: React.FC<{ coin: CoinPosition }> = ({ coin }) => {
  const api = useApiClient();
  const load = useCallback(() => api.getCoinPnl(coin.asset), [api, coin.asset]);
  const look = coinLook(coin.asset, ICONS, NAMES);
  const story = storyLine(coin);
  return (
    <Row
      mark={<Mark icon={look.icon} letter={look.letter} />}
      name={look.name}
      detail={`${formatQuantity(coin.quantity)} ${coin.asset}`}
      worth={coin.worth_chf}
      change={changeSinceCost(coin.worth_chf, coin.cost_chf)}
      more={
        <>
          <PnlGraph label={coin.asset} load={load} noLine={NO_LINE} />
          {coin.cost_chf !== null && coin.worth_chf !== null && (
            <p>
              Cost {formatMoney(coin.cost_chf)} · <Change amount={coin.worth_chf - coin.cost_chf} />
            </p>
          )}
          {story && <p>{story}</p>}
        </>
      }
    />
  );
};

/** All the crypto held, then every Binance coin: what it is worth, what it cost, and how it got there; then the wallets and the other exchanges. */
const CryptoPage: React.FC = () => {
  const api = useApiClient();
  const [data, setData] = useState<CoinsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.getCoins().then(setData, (e: Error) => setError(e.message));
  }, [api]);

  const { shown, small } = splitSmall(data?.coins ?? []);
  const totals = coinTotals(data?.coins ?? []);

  return (
    <div className="mx-auto max-w-xl space-y-8">
      <h2 className="text-sm font-medium text-slate-500 dark:text-slate-400">Crypto</h2>

      <DataState loading={!data && !error} error={error} empty={false}>
        {data && (
          <>
            <section>
              <p className="text-4xl font-semibold tracking-tight tabular-nums text-slate-900 dark:text-slate-50">
                {formatMoney(data.crypto_chf)}
              </p>
              <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">Binance, the wallets and the other exchanges</p>
            </section>

            <section>
              <h3 className="mb-1 text-sm font-medium text-slate-500 dark:text-slate-400">Binance</h3>
              {data.coins.length === 0 ? (
                <p className="text-sm text-slate-500 dark:text-slate-400">No coins yet: they appear after the next sync.</p>
              ) : (
                <>
                  <p className="text-sm font-medium tabular-nums text-slate-700 dark:text-slate-200">
                    {formatMoney(totals.worth_chf)} · Cost {formatMoney(totals.cost_chf)} · <Change amount={totals.change_chf} />
                  </p>
                  {data.synced_at && (
                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">Synced {formatMoment(data.synced_at, new Date())}</p>
                  )}
                  <div className="mt-2">
                    {shown.map((coin) => (
                      <CoinRow key={coin.asset} coin={coin} />
                    ))}
                    {small && (
                      <Row
                        mark={<Mark icon={null} letter={String(small.count)} />}
                        name="Small coins"
                        detail={small.assets.join(", ")}
                        worth={small.worth_chf}
                      />
                    )}
                  </div>
                </>
              )}
            </section>
          </>
        )}
      </DataState>

      <WalletsSection />

      <PlacesSection />
    </div>
  );
};

export default CryptoPage;
