from datetime import datetime
from app import db


# ---------------------------------------------------------------------------
# STG — Raw executions from Flex XML, one row per execution, no transformation
# ---------------------------------------------------------------------------

class StgExecution(db.Model):
    __tablename__ = "stg_executions"

    id          = db.Column(db.Integer, primary_key=True)
    exec_id     = db.Column(db.String(64), unique=True, nullable=False)  # dedup key — tradeID from Flex
    symbol      = db.Column(db.String(20), nullable=False)
    date        = db.Column(db.Date, nullable=False)
    time        = db.Column(db.Time, nullable=False)
    side        = db.Column(db.String(4),  nullable=False)               # BUY / SELL
    quantity    = db.Column(db.Float, nullable=False)
    price       = db.Column(db.Float, nullable=False)
    commission  = db.Column(db.Float, default=0.0)                       # totalCommission (abs)
    currency    = db.Column(db.String(10), default="USD")
    source      = db.Column(db.String(10), default="FLEX")               # FLEX (TLG retired)

    # Flex-specific fields — nullable for any future alternative sources
    order_type          = db.Column(db.String(10),  nullable=True)       # LMT, STP, MKT etc.
    exchange            = db.Column(db.String(20),  nullable=True)       # CHX, ARCA, IEX etc.
    open_close          = db.Column(db.String(1),   nullable=True)       # O / C
    broker_charge       = db.Column(db.Float,       nullable=True)       # brokerExecutionCharge
    third_party_charge  = db.Column(db.Float,       nullable=True)       # thirdPartyExecutionCharge
    clearing_charge     = db.Column(db.Float,       nullable=True)       # thirdPartyClearingCharge
    regulatory_charge   = db.Column(db.Float,       nullable=True)       # thirdPartyRegulatoryCharge
    cost_basis          = db.Column(db.Float,       nullable=True)       # (buy_value + buy_commission) / buy_qty — set on SELL rows by _compute_rt_trades
    ib_order_id         = db.Column(db.String(32),  nullable=True, index=True)  # ibOrderID from the Flex <Trade> tag — groups partial fills of one order

    # Removed from TLG version: action_raw, raw_line (not present in Flex XML)
    imported_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<StgExecution {self.symbol} {self.side} {self.date} {self.time}>"


# ---------------------------------------------------------------------------
# RT_TRADES — Round-trip trades, one row per SELL execution (FIFO avg cost)
# Computed from STG. Join to ODS/STG on date + symbol.
# ---------------------------------------------------------------------------

class RtTrade(db.Model):
    __tablename__ = "rt_trades"

    id           = db.Column(db.Integer, primary_key=True)
    date         = db.Column(db.Date,     nullable=False, index=True)
    symbol       = db.Column(db.String(20), nullable=False, index=True)
    entry_time   = db.Column(db.DateTime, nullable=True)   # time of first BUY that opened this position lot
    exit_time    = db.Column(db.DateTime, nullable=False)  # time of this SELL
    quantity     = db.Column(db.Float,    nullable=False)  # shares in this round-trip
    entry_price  = db.Column(db.Float,    nullable=False)  # weighted avg cost at time of sell
    exit_price   = db.Column(db.Float,    nullable=False)  # sell price
    commission   = db.Column(db.Float,    default=0.0)     # sum of buy + sell commissions for this rt
    gross_pnl    = db.Column(db.Float,    nullable=False)  # (exit - entry) * qty
    net_pnl      = db.Column(db.Float,    nullable=False)  # gross_pnl - commission
    is_open      = db.Column(db.Boolean,  default=False)   # True if BUY with no matching SELL yet
    exec_id      = db.Column(db.String(64), nullable=True, index=True)  # exec_id of the first fill of the (grouped) SELL — joins to trade_tags


    @property
    def duration_minutes(self):
        if self.entry_time and self.exit_time:
            return round((self.exit_time - self.entry_time).total_seconds() / 60, 1)
        return None

    def __repr__(self):
        return f"<RtTrade {self.symbol} {self.date} net={self.net_pnl}>"


# ---------------------------------------------------------------------------
# ODS — Daily aggregated per symbol, computed from STG via Pandas
# ---------------------------------------------------------------------------

class OdsDailySymbol(db.Model):
    __tablename__ = "ods_daily_symbol"

    id               = db.Column(db.Integer, primary_key=True)
    date             = db.Column(db.Date,    nullable=False)
    symbol           = db.Column(db.String(20), nullable=False)
    bought_qty       = db.Column(db.Float, default=0.0)
    sold_qty         = db.Column(db.Float, default=0.0)
    avg_buy_price    = db.Column(db.Float, default=0.0)   # weighted average
    avg_sell_price   = db.Column(db.Float, default=0.0)   # weighted average
    total_commission = db.Column(db.Float, default=0.0)
    gross_pnl        = db.Column(db.Float, default=0.0)
    net_pnl          = db.Column(db.Float, default=0.0)

    __table_args__ = (
        db.UniqueConstraint("date", "symbol", name="uq_ods_date_symbol"),
    )

    @property
    def is_winner(self):
        return self.net_pnl > 0

    def __repr__(self):
        return f"<OdsDailySymbol {self.symbol} {self.date} net={self.net_pnl}>"


# ---------------------------------------------------------------------------
# DailySummary — Aggregated per day, computed from rt_trades, drives dashboard
# ---------------------------------------------------------------------------

class DailySummary(db.Model):
    __tablename__ = "daily_summary"

    id               = db.Column(db.Integer, primary_key=True)
    date             = db.Column(db.Date, nullable=False, unique=True)
    total_trades     = db.Column(db.Integer, default=0)   # rt_trades rows (closed)
    winning_trades   = db.Column(db.Integer, default=0)
    losing_trades    = db.Column(db.Integer, default=0)
    gross_pnl        = db.Column(db.Float,   default=0.0)
    net_pnl          = db.Column(db.Float,   default=0.0)
    total_commission = db.Column(db.Float,   default=0.0)
    win_rate         = db.Column(db.Float,   default=0.0)
    avg_winner       = db.Column(db.Float,   default=0.0)
    avg_loser        = db.Column(db.Float,   default=0.0)


# ---------------------------------------------------------------------------
# Journal
# ---------------------------------------------------------------------------

class JournalEntry(db.Model):
    __tablename__ = "journal_entries"

    id         = db.Column(db.Integer, primary_key=True)
    date       = db.Column(db.Date,    nullable=False, unique=True)
    body       = db.Column(db.Text,    nullable=True)
    mood       = db.Column(db.String(20), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

# ---------------------------------------------------------------------------
# Strategy tags — user-editable list, plus one tag per SELL (keyed on exec_id)
# ---------------------------------------------------------------------------

class Strategy(db.Model):
    __tablename__ = "strategies"

    id         = db.Column(db.Integer, primary_key=True)
    name       = db.Column(db.String(60), nullable=False, unique=True)
    is_active  = db.Column(db.Boolean, nullable=False, default=True)   # hidden strategies keep their history
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<Strategy {self.name}>"


class TradeTag(db.Model):
    """
    One row per tagged SELL execution. Keyed on stg_executions.exec_id (stable
    and deduplicated), NOT on rt_trades, because rt_trades rows are deleted and
    rebuilt on every import. For a grouped SELL the tag is stored on every
    member exec_id.
    """
    __tablename__ = "trade_tags"

    id          = db.Column(db.Integer, primary_key=True)
    exec_id     = db.Column(db.String(64), nullable=False, unique=True, index=True)
    strategy_id = db.Column(db.Integer, db.ForeignKey("strategies.id"), nullable=False)
    updated_at  = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    strategy = db.relationship("Strategy")


# ---------------------------------------------------------------------------
# Market data cache — raw 1-min bars, one row per symbol per day
# ---------------------------------------------------------------------------

class CandleCache(db.Model):
    __tablename__ = "candle_cache"

    id         = db.Column(db.Integer, primary_key=True)
    symbol     = db.Column(db.String(20), nullable=False)
    date       = db.Column(db.Date, nullable=False)
    bars       = db.Column(db.LargeBinary, nullable=False)   # zlib-compressed JSON, unadjusted
    bar_count  = db.Column(db.Integer, nullable=False, default=0)
    fetched_at = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint("symbol", "date", name="uq_candle_symbol_date"),
    )
