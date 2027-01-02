export interface SourceInfo {
  source: string;
  label: string;
  kind: "manual" | "automatic" | "statement";
  /** Date the figure is valid for (manual: last entry; automatic: last good sync). */
  as_of: string | null;
  age_days: number | null;
  stale: boolean;
  action: string;
  total_chf: number | null;
  last_updated: string | null;
  last_sync: string | null;
  /** The latest sync of this source failed. */
  sync_error: boolean;
  /** Why it failed, in plain words ("could not connect (no network?)"); never the raw error. */
  sync_message: string | null;
  /** A permanent, quiet remark about the source (e.g. Wise: balances only). */
  note: string | null;
  /** The account's asset class (cash, crypto, stock, …): it counts whole under it. */
  asset_class: string;
}

export interface FxInfo {
  rate: number;
  stale: boolean;
  currency: string;
}

export interface MonthPoint {
  month: string;
  date: string;
  /** Null when no account's value is known that month: a hole in the curve. */
  total_chf: number | null;
  /** Part of the value was rebuilt from past activity rather than recorded by the app. */
  reconstructed: boolean;
  /** Sources whose value that day is unknown (in a gap), so not counted. */
  missing: string[];
  /** Sources counted that day whose value the stored activity does not wholly explain. */
  partly_unexplained: string[];
}

/** What a gap says about the days it covers: the value is unknown (not counted), or counted but partly unexplained. */
export type GapKind = "unknown" | "partly_unexplained";

/** A stretch of days a source's value could not be rebuilt for, or not wholly. */
export interface HistoryGap {
  source: string;
  label: string;
  /** First day it covers; null: since the beginning. */
  start: string | null;
  /** Last day it covers; null: still on. */
  end: string | null;
  reason: string;
  kind: GapKind;
}

export interface MonthSpending {
  month: string;
  total_chf: number;
  cash_chf: number;
}

/** The change since the end of last month, counting only the accounts that had a value then. */
export interface MonthChange {
  amount_chf: number;
  /** The last month end with a value. */
  since: string;
  pct: number | null;
  /** The accounts held now that had no value on `since`, left out of the change. */
  left_out: string[];
}

/** One asset class on its own: its accounts' total, change, curve and gaps. */
export interface ClassView {
  asset_class: string;
  total_chf: number;
  change_since_last_month: MonthChange | null;
  history: MonthPoint[];
  history_gaps: HistoryGap[];
}

export interface DashboardResponse {
  total_chf: number;
  buckets: {
    available: number;
    invested: number;
    locked: number;
  };
  change_since_last_month: MonthChange | null;
  history: MonthPoint[];
  history_gaps: HistoryGap[];
  /** Every asset class the shown accounts hold, in a fixed order. */
  classes: ClassView[];
  /** This month and last month, newest first; a month no bank feeds is left out. */
  spending: MonthSpending[];
  sources: Record<string, SourceInfo>;
  stale_after_days: number;
  /** When the latest sync of an automatic source that worked ran (ISO timestamp, UTC). */
  last_sync_at: string | null;
  _fx?: FxInfo;
}

export interface CashWithdrawal {
  id: number;
  date: string;
  amount_chf: number;
  note: string | null;
  created_at: string;
}

export interface CashWithdrawalInput {
  amount_chf: number;
  date: string;
  note?: string;
}

/** A monthly fixed cost the owner typed in, in CHF. */
export interface FixedCost {
  id: number;
  name: string;
  per_month_chf: number;
}

export interface FixedCostInput {
  name: string;
  per_month_chf: number;
}

export interface SyncAllResponse {
  ok: string[];
  error: string[];
}

export interface SettingResponse {
  key: string;
  value: string | null;
}

export interface HoldingsListResponse {
  holdings: Array<{
    id: number;
    source: string;
    source_type: string;
    asset_class: string;
    value_chf: number;
    label: string | null;
    native_amount: number | null;
    native_currency: string | null;
    last_updated: string;
  }>;
}

export interface AddHoldingInput {
  label: string;
  asset_class: string;
  amount: number;
  currency: string;
}

export interface AddHoldingResponse {
  holding: {
    id: number;
    source: string;
    source_type: string;
    asset_class: string;
    value_chf: number;
    label: string | null;
    native_amount: number | null;
    native_currency: string | null;
    last_updated: string;
  };
  fx: { rate: number; stale: boolean; currency: string };
}

export interface HoldingUpdateResponse {
  holding: {
    id: number;
    source: string;
    source_type: string;
    asset_class: string;
    value_chf: number;
    label: string | null;
    last_updated: string;
  };
}

/** One Binance coin held now, and how the stored history says it got there. */
export interface CoinPosition {
  asset: string;
  quantity: number;
  /** Null when no market prices the coin. */
  worth_chf: number | null;
  /** What the quantity held cost; null when most of it is not in the history. */
  cost_chf: number | null;
  /** Recorded quantity by how it moved; a kind that never happened is absent. */
  flows: Partial<Record<"bought" | "sold" | "converted" | "deposited" | "withdrawn" | "rewards", number>>;
  /** Held now minus every recorded movement: what the history does not explain. */
  unrecorded: number;
}

export interface PnlPoint {
  /** A month end ("2025-10-31"), or the last sync's moment (ISO) for the point that is now. */
  date: string;
  worth_chf: number;
  cost_chf: number;
  /** Worth minus cost. */
  pnl_chf: number;
  /** The last point: today's figures, as the coin list shows them. */
  now: boolean;
}

/** A coin's or a stock's worth minus its cost, over time; for the IBKR account, minus what was put in. */
export interface PnlResponse {
  asset: string;
  /** No line when the cost is unknown (mostly not in the history) or no market prices it. */
  status: "ok" | "cost_unknown" | "no_price";
  /** Oldest first. */
  points: PnlPoint[];
  /** The IBKR account's and its stocks' lines: a rate was not answered by its source, so a figure or a month is missing. */
  unanswered?: boolean;
}

/** What an exchange's trading made, in CHF; null where a day's rate is missing. Already inside the profit, never added to it. */
export interface PlaceExplanation {
  realised_pnl_chf: number | null;
  /** Negative: what the fills paid; positive for a rebate. */
  trading_fees_chf: number | null;
  /** Negative when paid. */
  funding_fees_chf: number | null;
  fills: number;
  closed_positions: number;
  liquidated_positions: number;
  /** The profit those three do not explain: coins still held that moved in price, tokens withdrawn, exchange rates. */
  unexplained_chf: number | null;
}

/** One coin at one place: how much, its worth, and the cost of the part whose cost that place knows. */
export interface CoinAtPlace {
  /** The coin as the place names it. */
  ticker: string;
  /** The place's key: a source ("binance", "bitget") or a wallet's key. */
  place: string;
  place_name: string;
  quantity: number;
  /** Null when no market prices the coin. */
  worth_chf: number | null;
  /** What the costed part cost; null when the place knows no cost for it. */
  cost_chf: number | null;
  costed_quantity: number;
  costed_worth_chf: number | null;
}

/** What the part of a coin with a known cost cost and is worth; `whole` when that part is all of the coin. */
export interface KnownCost {
  cost_chf: number;
  worth_chf: number;
  quantity: number;
  whole: boolean;
}

/** One coin, once, over every place that holds it. */
export interface HeldCoin {
  /** Its identity: two coins with one ticker have two keys. */
  key: string;
  ticker: string;
  quantity: number;
  /** Null when no market prices it anywhere. */
  worth_chf: number | null;
  /** Null when no place knows a cost for any of it. */
  cost: KnownCost | null;
  /** Largest first. */
  places: CoinAtPlace[];
  /** How Binance's part got there, when Binance holds some. */
  story: Pick<CoinPosition, "flows" | "unrecorded"> | null;
  /** Places holding a coin under the same ticker that is not proven to be this coin. */
  same_ticker_elsewhere: string[];
}

/** A place's worth that is not split by coin: a source that gives only its total, or Binance beyond its coins. */
export interface NotSplit {
  place: string;
  name: string;
  worth_chf: number;
  why: "total_only" | "binance_rest";
  /** The accounts that give only a total ("Futures"); empty when the place itself does. */
  accounts: string[];
}

export interface CryptoPlace {
  key: string;
  name: string;
  kind: "exchange" | "wallet" | "other";
  worth_chf: number;
  not_split_chf: number | null;
  /** The cost known of its coins and their worth; null when it knows none. */
  cost: Omit<KnownCost, "quantity"> | null;
  coins: CoinAtPlace[];
}

export interface CryptoHoldingsResponse {
  /** All the crypto held, as the dashboard's crypto class: the coins and `not_split` add up to it. */
  crypto_chf: number;
  /** Largest first; coins no market prices last. */
  coins: HeldCoin[];
  not_split: NotSplit[];
  /** Largest first. */
  places: CryptoPlace[];
}

/** A deposit into a place, or a withdrawal out of it (negative). */
export interface PlaceFlow {
  coin: string;
  amount: number;
  day: string;
}

/** An exchange place: what was put in (deposits less withdrawals at each day's value), what it is worth, the difference. */
export interface PlaceProfit {
  key: string;
  name: string;
  /** Every movement of it is trading: a trading account. */
  trading: boolean;
  /** The first deposit's day. */
  since: string;
  worth_chf: number | null;
  /** Null while a flow has no price, never zero. */
  put_in_chf: number | null;
  /** The deposits that have a price; null when none of them has one. */
  deposited_chf: number | null;
  /** The withdrawals that have a price; null when none of them has one. */
  withdrawn_chf: number | null;
  profit_chf: number | null;
  /** With put in unknown only for withdrawals, the profit is at least this. */
  profit_at_least_chf: number | null;
  /** What came from another of the owner's places (a Binance withdrawal), part of put in; null while one has no price. */
  from_other_places_chf: number | null;
  /** Flows no market prices, negative when taken out. */
  unpriced: PlaceFlow[];
  /** Flows a price source did not answer for: a later load can price them. */
  unanswered: PlaceFlow[];
  explanation: PlaceExplanation | null;
  /** A figure of the explanation is null because a price source did not answer: a later load can know it. */
  explanation_unanswered: boolean;
}

export interface PlacesProfitResponse {
  places: PlaceProfit[];
  /** Money from outside the owner's places; a transfer between two of them counts in neither. Null while a flow has no price. */
  external_put_in_chf: number | null;
}

/** Bitcoin a Binance withdrawal brought into a wallet, and the cost it took out of Binance. */
export interface WalletArrival {
  day: string;
  btc: number;
  /** The part of it Binance's history held, the part that cost is for. */
  costed_btc: number;
  cost_chf: number;
}

/** A Bitcoin wallet read from the chain: its worth, and the cost and profit of the coins Binance sent it. */
export interface WalletCost {
  key: string;
  name: string;
  quantity_btc: number | null;
  worth_chf: number;
  /** The coins still held that a Binance withdrawal brought in with a recorded cost. */
  costed_btc: number;
  /** Null while no such coin is held, never zero. */
  costed_worth_chf: number | null;
  cost_chf: number | null;
  /** What the costed coins are worth less what they cost; the others are left out. */
  profit_chf: number | null;
  /** Coins Binance sent that were not in its history: their cost is unknown. */
  not_in_history_btc: number;
  /** Coins that reached the wallet some other way: their cost is unknown. */
  elsewhere_btc: number;
  from_binance: WalletArrival[];
}

export interface WalletsResponse {
  wallets: WalletCost[];
}

/** One IBKR stock held now: a coin's figures, plus what it is. `asset` is its ticker. */
export interface StockPosition extends CoinPosition {
  /** IBKR's id for the instrument. */
  conid: string;
  /** "VANGUARD TOTAL STOCK MKT ETF". */
  name: string;
  /** "ETF", "Stock", "Bond"... */
  category: string;
  /** Whether the app has a logo for it; its first letter shows otherwise. */
  has_logo: boolean;
}

export interface StocksResponse {
  account: {
    /** The account's value at the last sync; null before the first. */
    worth_chf: number | null;
    /** Money deposited less money taken out; null when shares were transferred in, so it is unknown. */
    put_in_chf: number | null;
    /** What the account holds besides its stocks: cash, dividends not yet reinvested. */
    cash_chf: number | null;
  };
  /** Largest first. */
  stocks: StockPosition[];
  /** When the stocks held were last read (ISO, UTC). */
  synced_at: string | null;
  /** A rate was not answered by its source, so a figure is null that a later load can know. */
  unanswered: boolean;
}

/** What one asset pays, as a monthly average over the months its history covers. */
export interface AssetIncome {
  per_month_chf: number;
  /** The months the average covers. */
  months: number;
  /** "Earn and staking rewards", "interest", … */
  what: string;
  /** What the figure leaves out; null when nothing. */
  note: string | null;
}

/** One wallet or account and coin a source reads, with the amount held there. */
export interface AssetHolding {
  label: string;
  amount: number;
  currency: string;
}

export interface OverviewAsset {
  source: string;
  label: string;
  asset_class: string;
  /** Null when the source has not read a value yet. */
  value_chf: number | null;
  as_of: string | null;
  stale: boolean;
  /** Null when unknown: `income_note` says why. */
  income: AssetIncome | null;
  income_note: string | null;
  /** The wallets or coins behind the source, each with its amount; empty for a source that is not itemised. */
  holdings: AssetHolding[];
  /** Where an imported source's figure comes from and what it leaves out (CoinEx); null for the others. */
  note: string | null;
}

/** A holding the app knows of and does not read: never counted, always listed. */
export interface NotConnected {
  key: string;
  label: string;
  kind: string;
  what_fills_it: string;
  note: string | null;
}

export interface OverviewResponse {
  as_of: string;
  total_chf: number;
  assets_chf: number;
  debts_chf: number;
  assets: OverviewAsset[];
  not_connected: NotConnected[];
  /** What is owed: real debts only. The monthly costs are `expenses`. */
  liabilities: {
    debts: Array<{ source: string; label: string; owed_chf: number }>;
  };
  /** The monthly fixed costs the owner typed in: entered, not measured. The total is null while none is stored. */
  expenses: { items: FixedCost[]; per_month_chf: number | null };
  passive_income: {
    /** Null when no income is read at all. */
    per_month_chf: number | null;
    /** False while an asset's income is unknown or a holding is not read: the figure is then a floor. */
    complete: boolean;
    left_out: string[];
  };
  spending: {
    /** Last month's measured spending; null when no bank feeds that month. */
    per_month_chf: number | null;
    month: string | null;
  };
  /** Passive income against the entered costs' total, or against the measured spending while no cost is entered. */
  coverage: { pct: number | null; gap_chf: number | null };
  _fx?: FxInfo;
}

/** One part of what a trading account's trading made, with the ledger's movement types in it. */
export interface TradingPart {
  part: "trades" | "fees" | "funding" | "other";
  amount: number;
  items: Array<{ type: string; amount: number; count: number }>;
}

/** A month of a trading account: what the trading made in it, and in all and what was put in until its end. */
export interface TradingMonth {
  /** "2022-08". */
  month: string;
  result: number;
  result_so_far: number;
  put_in_so_far: number;
}

/** A deal's result and where: an instrument's symbol, the day of its last close. */
export interface DealMark {
  amount: number;
  symbol: string;
  day: string;
}

/** Closed deals: how many, won (result above zero), lost (below), closed by the provider, and their summed result. */
export interface DealFigures {
  deals: number;
  wins: number;
  losses: number;
  closed_out: number;
  result: number;
  biggest_win: DealMark | null;
  biggest_loss: DealMark | null;
}

/** One instrument traded: its deals, and the swaps and dividends charged or paid on it. `net` is all three. */
export interface InstrumentResult extends DealFigures {
  symbol: string;
  name: string;
  swaps: number;
  dividends: number;
  net: number;
}

/** What a trading account did, in its own currency, from the records its importer stored. */
export interface TradingAnalytics {
  currency: string;
  first_day: string;
  last_day: string;
  deposited: number;
  withdrawn: number;
  put_in: number;
  /** Everything the trading made: put in plus the result is what is left. */
  result: number;
  left: number;
  parts: TradingPart[];
  months: TradingMonth[];
  /** `left_out`: rows whose amount is not a number, so no deal or instrument counts them. */
  deals: DealFigures & { left_out: number };
  /** The largest net result either way first. */
  instruments: InstrumentResult[];
}

/** A source with records flagged as trading; no analytics when no reader understands its records. */
export interface TradingPlace {
  key: string;
  name: string;
  analytics: TradingAnalytics | null;
}

export interface TradingResponse {
  places: TradingPlace[];
}

/**
 * One account's return: what was put in (deposits less withdrawals, each at its day's value in CHF), its value now,
 * the gain, and the gain against the put in. Every figure is null, never zero, while the put in is not known.
 */
export interface AccountReturn {
  key: string;
  name: string;
  value_chf: number | null;
  put_in_chf: number | null;
  deposited_chf: number | null;
  withdrawn_chf: number | null;
  /** The part of the put in that came from (or, negative, went to) the owner's other accounts. */
  from_own_accounts_chf: number | null;
  /** The first deposit's day. */
  since: string | null;
  gain_chf: number | null;
  /** Null when the put in is not known, and when no more was put in than taken out. */
  return_pct: number | null;
  /** The one yearly rate at which the dated deposits and withdrawals grow to the value now; null where there is none. */
  yearly_rate_pct: number | null;
  /** Why there is no yearly rate; null when there is one. */
  no_yearly_rate: string | null;
  /** Why the put in is not known; null when it is. */
  not_known: string | null;
  /** What of the account is taken as true and not proven; null when nothing is. */
  assumed: string | null;
  /** True for a closed account or an emptied wallet: it holds nothing, and what it gained or lost still counts. */
  closed: boolean;
}

/** The return over the accounts whose put in is known, and how much of what is held they are. */
export interface TotalReturn {
  put_in_chf: number | null;
  value_chf: number | null;
  gain_chf: number | null;
  return_pct: number | null;
  /** As an account's, from the movements of all the counted accounts together. */
  yearly_rate_pct: number | null;
  no_yearly_rate: string | null;
  /** How many accounts are counted, of how many. */
  counted: number;
  accounts: number;
  /** The value of every account, and the counted ones' share of it. */
  all_value_chf: number;
  value_share_pct: number | null;
  /** The accounts whose put in is not known, by name. */
  left_out: string[];
  /** The counted accounts something of which is assumed, by name. */
  assumed: string[];
}

/** How the counted accounts' deposits and withdrawals stand to the owner's other accounts. */
export interface ReturnMoves {
  /** Matched moves from one counted account to another: neither put in nor gain. */
  between_counted: number;
  /** Matched moves to or from an account left out: money out of or into the counted ones. */
  with_left_out: number;
  /** Deposits and withdrawals no other account matches: money from or to outside. */
  unmatched: number;
}

export interface ReturnsResponse {
  /** The counted accounts first, the largest first. */
  accounts: AccountReturn[];
  total: TotalReturn;
  moves: ReturnMoves;
  _fx?: { rate: number; stale: boolean; currency: string };
}
