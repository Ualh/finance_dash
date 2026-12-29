import React, { useCallback, useEffect, useState } from "react";

import { useApiClient } from "@/hooks/useApiClient";
import { DataState } from "@/components/DataState";
import { Change, Mark, PnlGraph, Row } from "@/components/PnlList";
import { changeSinceCost, stockDetail, storyLine } from "@/lib/coins";
import { formatMoment, formatMoney } from "@/lib/format";
import { accountProfit, shownCash, unansweredNote } from "@/lib/stocks";
import type { StockPosition, StocksResponse } from "@/lib/types";

/** Why a stock has no line. */
const NO_LINE = {
  cost_unknown: "No profit and loss line: most of this stock is not in the trades IBKR reports, so its cost is unknown.",
  no_price: "No profit and loss line: IBKR does not price this stock.",
};

/** Why the account has no line. */
const NO_ACCOUNT_LINE = {
  cost_unknown: "No profit and loss line: what was put in is unknown (shares were transferred in, or a day's exchange rate is missing).",
  no_price: "No profit and loss line: the account has no value yet.",
};

/** A stock: its ticker, how many shares, its worth and its change since cost; a tap shows its line and its full name. */
const StockRow: React.FC<{ stock: StockPosition }> = ({ stock }) => {
  const api = useApiClient();
  const load = useCallback(() => api.getStockPnl(stock.asset), [api, stock.asset]);
  const story = storyLine(stock);
  return (
    <Row
      mark={<Mark icon={stock.has_logo ? api.stockLogoUrl(stock.asset) : null} letter={stock.asset.charAt(0)} />}
      name={stock.asset}
      detail={stockDetail(stock.quantity, stock.category)}
      worth={stock.worth_chf}
      change={changeSinceCost(stock.worth_chf, stock.cost_chf)}
      more={
        <>
          <PnlGraph label={stock.asset} load={load} noLine={NO_LINE} />
          <p className="text-slate-700 dark:text-slate-300">{stock.name}</p>
          {stock.cost_chf !== null && stock.worth_chf !== null && (
            <p>
              Cost {formatMoney(stock.cost_chf)} · <Change amount={stock.worth_chf - stock.cost_chf} />
            </p>
          )}
          {story && <p>{story}</p>}
        </>
      }
    />
  );
};

/**
 * The IBKR account: what it is worth, what was put in and what it made beyond that, over time; then every
 * stock, as the Crypto page shows coins.
 */
const StocksPage: React.FC = () => {
  const api = useApiClient();
  const [data, setData] = useState<StocksResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const loadAccount = useCallback(() => api.getStocksPnl(), [api]);

  useEffect(() => {
    api.getStocks().then(setData, (e: Error) => setError(e.message));
  }, [api]);

  const profit = data ? accountProfit(data.account) : null;
  const cash = data ? shownCash(data.account) : null;
  const unanswered = data ? unansweredNote(data) : null;

  return (
    <div className="mx-auto max-w-xl space-y-8">
      <h2 className="text-sm font-medium text-slate-500 dark:text-slate-400">Stocks</h2>

      <DataState
        loading={!data && !error}
        error={error}
        empty={data !== null && data.account.worth_chf === null}
        emptyMessage="No IBKR account yet: it appears after the next sync."
      >
        {data && data.account.worth_chf !== null && (
          <>
            <section>
              <p className="text-4xl font-semibold tracking-tight tabular-nums text-slate-900 dark:text-slate-50">
                {formatMoney(data.account.worth_chf)}
              </p>
              {profit && (
                <p className="mt-1 text-sm font-medium tabular-nums text-slate-500 dark:text-slate-400">
                  Put in {formatMoney(profit.put_in_chf)} · <Change amount={profit.profit_chf} />
                </p>
              )}
              {unanswered && <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">{unanswered}</p>}
              {data.synced_at && (
                <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                  Synced {formatMoment(data.synced_at, new Date())}
                </p>
              )}
              <div className="mt-4 text-xs">
                <PnlGraph label="IBKR account" load={loadAccount} noLine={NO_ACCOUNT_LINE} costLabel="Put in" />
              </div>
            </section>

            <section>
              {data.stocks.map((stock) => (
                <StockRow key={stock.conid} stock={stock} />
              ))}
              {cash !== null && (
                <Row mark={<Mark icon={null} letter="₣" />} name="Cash" detail="Not invested" worth={cash} />
              )}
            </section>
          </>
        )}
      </DataState>
    </div>
  );
};

export default StocksPage;
