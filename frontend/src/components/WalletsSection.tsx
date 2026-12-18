import React, { useEffect, useState } from "react";

import { useApiClient } from "@/hooks/useApiClient";
import { Change, Mark, Row } from "@/components/PnlList";
import { formatQuantity } from "@/lib/coins";
import { formatChange, formatDay, formatMoney } from "@/lib/format";
import { uncostedBtc, walletChange } from "@/lib/places";
import type { WalletArrival, WalletCost, WalletsResponse } from "@/lib/types";

/** Why some bitcoin has no cost, by where it came from. */
const NO_COST = {
  not_in_history: "came from Binance but was not in its history",
  elsewhere: "came from elsewhere",
};

function arrivalText(arrival: WalletArrival, currentYear: number): string {
  const sent = `${formatQuantity(arrival.btc)} BTC withdrawn from Binance on ${formatDay(arrival.day, currentYear)}`;
  if (arrival.costed_btc >= arrival.btc) return `${sent}, its cost ${formatMoney(arrival.cost_chf)}`;
  return `${sent}, ${formatMoney(arrival.cost_chf)} the cost of ${formatQuantity(arrival.costed_btc)} BTC of it`;
}

/** What the costed coins cost and made, where each came from, and what is left out of the profit. */
const WalletDetails: React.FC<{ wallet: WalletCost }> = ({ wallet }) => {
  const currentYear = new Date().getUTCFullYear();
  return (
    <>
      {wallet.cost_chf !== null && wallet.costed_worth_chf !== null && wallet.profit_chf !== null ? (
        <p>
          {formatQuantity(wallet.costed_btc)} BTC from Binance · Cost {formatMoney(wallet.cost_chf)} · Worth{" "}
          {formatMoney(wallet.costed_worth_chf)} · <Change amount={wallet.profit_chf} />
        </p>
      ) : (
        <p>No bitcoin here has a cost Binance recorded, so what it cost is unknown.</p>
      )}
      {wallet.from_binance.map((arrival, index) => (
        <p key={`${arrival.day}-${index}`}>{arrivalText(arrival, currentYear)}</p>
      ))}
      {uncostedBtc(wallet).map((part) => (
        <p key={part.from}>
          {formatQuantity(part.btc)} BTC {NO_COST[part.from]}: its cost is unknown, so it is left out of the profit.
        </p>
      ))}
    </>
  );
};

const WalletRow: React.FC<{ wallet: WalletCost }> = ({ wallet }) => {
  const change = walletChange(wallet);
  const quantity = wallet.quantity_btc === null ? "Quantity unknown · " : `${formatQuantity(wallet.quantity_btc)} BTC · `;
  return (
    <Row
      mark={<Mark icon={null} letter={wallet.name.charAt(0)} />}
      name={wallet.name}
      detail={`${quantity}${wallet.cost_chf === null ? "Cost unknown" : `Cost ${formatMoney(wallet.cost_chf)}`}`}
      worth={wallet.worth_chf}
      change={{ text: change.kind === "unknown" ? "Cost unknown" : formatChange(change.amount), tone: change.tone }}
      more={<WalletDetails wallet={wallet} />}
    />
  );
};

/** The owner's Bitcoin wallets: what each is worth, and what the bitcoin Binance sent it cost and made. */
export const WalletsSection: React.FC = () => {
  const api = useApiClient();
  const [data, setData] = useState<WalletsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.getWallets().then(setData, (e: Error) => setError(e.message));
  }, [api]);

  if (error) return <p className="text-xs text-red-600 dark:text-red-400">{error}</p>;
  if (!data || data.wallets.length === 0) return null;
  return (
    <section>
      <h3 className="mb-1 text-sm font-medium text-slate-500 dark:text-slate-400">Wallets</h3>
      {data.wallets.map((wallet) => (
        <WalletRow key={wallet.key} wallet={wallet} />
      ))}
    </section>
  );
};
