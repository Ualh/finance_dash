import type { AddHoldingInput, AddHoldingResponse, CashWithdrawal, CashWithdrawalInput, CryptoHoldingsResponse, DashboardResponse, FixedCost, FixedCostInput, HoldingUpdateResponse, HoldingsListResponse, OverviewResponse, PlacesProfitResponse, PnlResponse, ReturnsResponse, SettingResponse, StocksResponse, SyncAllResponse, TradingResponse, WalletsResponse } from "@/lib/types";

function handleResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    return response.json().catch(() => ({})).then((payload) => {
      const message = (payload && (payload.detail as string)) || response.statusText;
      throw new Error(message || "Unexpected API error");
    });
  }
  return response.json() as Promise<T>;
}

export class ApiClient {
  constructor(private readonly baseUrl: string) {}

  private url(path: string, params?: Record<string, string | number | undefined>): string {
    const url = new URL(path, this.baseUrl.endsWith("/") ? this.baseUrl : `${this.baseUrl}/`);
    if (params) {
      Object.entries(params).forEach(([key, value]) => {
        if (value !== undefined) {
          url.searchParams.set(key, String(value));
        }
      });
    }
    return url.toString();
  }

  async getDashboard(currency?: string): Promise<DashboardResponse> {
    const response = await fetch(this.url("dashboard", { currency }));
    return handleResponse<DashboardResponse>(response);
  }

  /** The money the Rich Dad Poor Dad way: assets and what they pay, what goes out, how far one covers the other. */
  async getOverview(currency?: string): Promise<OverviewResponse> {
    const response = await fetch(this.url("overview", { currency }));
    return handleResponse<OverviewResponse>(response);
  }

  /** Each account's money put in, value, gain and return, and the return over the accounts whose put in is known. */
  async getReturns(currency?: string): Promise<ReturnsResponse> {
    const response = await fetch(this.url("returns", { currency }));
    return handleResponse<ReturnsResponse>(response);
  }

  /** Every coin held once over every place, the worth not split by coin, and every place: they add up to the crypto total. */
  async getCryptoHoldings(): Promise<CryptoHoldingsResponse> {
    const response = await fetch(this.url("crypto/holdings"));
    return handleResponse<CryptoHoldingsResponse>(response);
  }

  /** Put in, worth and profit of each exchange place with deposits and withdrawals. */
  async getPlacesProfit(): Promise<PlacesProfitResponse> {
    const response = await fetch(this.url("crypto/places/profit"));
    return handleResponse<PlacesProfitResponse>(response);
  }

  /** Each Bitcoin wallet read: worth, and the cost and profit of the coins Binance sent it. */
  async getWallets(): Promise<WalletsResponse> {
    const response = await fetch(this.url("crypto/wallets"));
    return handleResponse<WalletsResponse>(response);
  }

  /** Each trading account: put in, what its trading made and how, by month and by instrument. */
  async getTrading(): Promise<TradingResponse> {
    const response = await fetch(this.url("trading/accounts"));
    return handleResponse<TradingResponse>(response);
  }

  async getCoinPnl(asset: string): Promise<PnlResponse> {
    const response = await fetch(this.url(`coins/${encodeURIComponent(asset)}/pnl`));
    return handleResponse<PnlResponse>(response);
  }

  async getStocks(): Promise<StocksResponse> {
    const response = await fetch(this.url("stocks/holdings"));
    return handleResponse<StocksResponse>(response);
  }

  /** Where a stock's logo is served, for one that `has_logo`. */
  stockLogoUrl(symbol: string): string {
    return this.url(`stocks/${encodeURIComponent(symbol)}/logo`);
  }

  /** The IBKR account's worth minus the money put in, over time. */
  async getStocksPnl(): Promise<PnlResponse> {
    const response = await fetch(this.url("stocks/pnl"));
    return handleResponse<PnlResponse>(response);
  }

  async getStockPnl(symbol: string): Promise<PnlResponse> {
    const response = await fetch(this.url(`stocks/${encodeURIComponent(symbol)}/pnl`));
    return handleResponse<PnlResponse>(response);
  }

  /**
   * The app answers 502 when every source failed; its body still says which, and the dashboard then shows why.
   * A 502 without that body (the app itself unreachable) is an error.
   */
  async syncAll(): Promise<SyncAllResponse> {
    const response = await fetch(this.url("sync/all"), { method: "POST" });
    if (response.status === 502) {
      const result = await response.clone().json().catch(() => null);
      if (Array.isArray(result?.error)) return result as SyncAllResponse;
    }
    return handleResponse<SyncAllResponse>(response);
  }

  async getSetting(key: string): Promise<SettingResponse> {
    const response = await fetch(this.url(`settings/${key}`));
    return handleResponse<SettingResponse>(response);
  }

  async setSetting(key: string, value: string): Promise<SettingResponse> {
    const response = await fetch(this.url(`settings/${key}`), {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ value }),
    });
    return handleResponse<SettingResponse>(response);
  }

  async addHolding(input: AddHoldingInput): Promise<AddHoldingResponse> {
    const response = await fetch(this.url("holdings"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    });
    return handleResponse<AddHoldingResponse>(response);
  }

  async listHoldings(): Promise<HoldingsListResponse> {
    const response = await fetch(this.url("holdings"));
    return handleResponse<HoldingsListResponse>(response);
  }

  async updateHolding(holdingId: number, value_chf: number): Promise<HoldingUpdateResponse> {
    const response = await fetch(this.url(`holdings/${holdingId}`), {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ value_chf }),
    });
    return handleResponse<HoldingUpdateResponse>(response);
  }

  async addCashWithdrawal(input: CashWithdrawalInput): Promise<{ withdrawal: CashWithdrawal }> {
    const response = await fetch(this.url("cash-withdrawals"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    });
    return handleResponse<{ withdrawal: CashWithdrawal }>(response);
  }

  async listCashWithdrawals(): Promise<{ withdrawals: CashWithdrawal[] }> {
    const response = await fetch(this.url("cash-withdrawals"));
    return handleResponse<{ withdrawals: CashWithdrawal[] }>(response);
  }

  async deleteCashWithdrawal(id: number): Promise<{ deleted: number }> {
    const response = await fetch(this.url(`cash-withdrawals/${id}`), { method: "DELETE" });
    return handleResponse<{ deleted: number }>(response);
  }

  async listFixedCosts(): Promise<{ fixed_costs: FixedCost[] }> {
    const response = await fetch(this.url("fixed-costs"));
    return handleResponse<{ fixed_costs: FixedCost[] }>(response);
  }

  async addFixedCost(input: FixedCostInput): Promise<{ fixed_cost: FixedCost }> {
    const response = await fetch(this.url("fixed-costs"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    });
    return handleResponse<{ fixed_cost: FixedCost }>(response);
  }

  async updateFixedCost(id: number, input: FixedCostInput): Promise<{ fixed_cost: FixedCost }> {
    const response = await fetch(this.url(`fixed-costs/${id}`), {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    });
    return handleResponse<{ fixed_cost: FixedCost }>(response);
  }

  async deleteFixedCost(id: number): Promise<{ deleted: number }> {
    const response = await fetch(this.url(`fixed-costs/${id}`), { method: "DELETE" });
    return handleResponse<{ deleted: number }>(response);
  }
}
