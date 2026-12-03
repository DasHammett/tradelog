"""
Dashboard metrics
=================
Trade-level metrics (win rate, avg winner/loser, hold time, by-price, by-hour, by-dow, by-tag)
  → sourced from rt_trades (FIFO matched round-trips)
Day-level metrics (equity curve, drawdown, daily P&L)
  → sourced from daily_summary (pre-aggregated from rt_trades)
Totals (net P&L, commissions)
  → sourced from daily_summary
"""
from app.models import RtTrade, DailySummary, OdsDailySymbol, StgExecution, TradeTag, Strategy
from app import db
from datetime import date, timedelta, datetime
from collections import defaultdict
PRICE_BUCKETS = [
    ("< $2",         0,    2),
    ("$2 - $4.99",   2,    5),
    ("$5 - $9.99",   5,   10),
    ("$10 - $19.99", 10,  20),
    ("$20 - $49.99", 20,  50),
    ("$50 - $99.99", 50, 100),
    ("$100 - $199",  100, 200),
    ("> $200",       200, float("inf")),
]
DOW_LABELS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
def _bucket_pnl(rt_rows):
    buckets = {label: {"pnl": 0.0, "count": 0} for label, _, _ in PRICE_BUCKETS}
    total   = len(rt_rows)
    for r in rt_rows:
        price = r.entry_price or 0
        for label, lo, hi in PRICE_BUCKETS:
            if lo <= price < hi:
                buckets[label]["pnl"]   += r.net_pnl or 0
                buckets[label]["count"] += 1
                break
    return [{"label": label,
             "pnl":   round(buckets[label]["pnl"], 2),
             "pct":   round(buckets[label]["count"] / total * 100, 1) if total else 0}
            for label, _, _ in PRICE_BUCKETS]
def _hour_pnl(rt_rows):
    buckets = defaultdict(lambda: {"pnl": 0.0, "count": 0})
    total   = len(rt_rows)
    for r in rt_rows:
        if r.entry_time:
            h = r.entry_time.hour
            buckets[h]["pnl"]   += r.net_pnl or 0
            buckets[h]["count"] += 1
    return [{"label": f"{h:02d}:00",
             "pnl":   round(buckets[h]["pnl"], 2),
             "pct":   round(buckets[h]["count"] / total * 100, 1) if total else 0}
            for h in sorted(buckets)]
def _dow_pnl(rt_rows):
    buckets = defaultdict(lambda: {"pnl": 0.0, "count": 0})
    total   = len(rt_rows)
    for r in rt_rows:
        dow_sun = (r.date.weekday() + 1) % 7   # Mon=0 → remap Sun=0..Sat=6
        buckets[dow_sun]["pnl"]   += r.net_pnl or 0
        buckets[dow_sun]["count"] += 1
    return [{"label": DOW_LABELS[i],
             "pnl":   round(buckets[i]["pnl"], 2),
             "pct":   round(buckets[i]["count"] / total * 100, 1) if total else 0}
            for i in range(7)]
UNTAGGED_LABEL = "Untagged"


def _tag_perf(rt_rows):
    """
    Performance per strategy tag. A round trip is tagged through its SELL:
    rt_trades.exec_id (first fill of the grouped SELL) joins trade_tags.exec_id.
    Computed live on every load, so re-tagging past trades shows immediately.
    Strategies with no trades in the period are omitted; hidden strategies keep
    their history. "Untagged" always comes last so the rows add up to the totals.
    """
    ids = list({r.exec_id for r in rt_rows if r.exec_id})
    tag_of = {}
    for i in range(0, len(ids), 500):                       # chunk the IN() list
        chunk = ids[i:i + 500]
        for exec_id, sid, name in db.session.query(TradeTag.exec_id, Strategy.id, Strategy.name)\
                .join(Strategy, Strategy.id == TradeTag.strategy_id)\
                .filter(TradeTag.exec_id.in_(chunk)).all():
            tag_of[exec_id] = (sid, name)

    buckets = {}
    for r in rt_rows:
        sid, name = tag_of.get(r.exec_id, (None, UNTAGGED_LABEL))
        b = buckets.setdefault(name, {"id": sid, "pnl": 0.0, "trades": 0, "wins": 0})
        b["pnl"]    += r.net_pnl or 0
        b["trades"] += 1
        if (r.net_pnl or 0) > 0:
            b["wins"] += 1

    total = len(rt_rows)
    rows = [{
        "id":       b["id"],            # strategy id (None for Untagged) — used for the Trades link
        "label":    name,
        "pnl":      round(b["pnl"], 2),
        "trades":   b["trades"],
        "win_rate": round(b["wins"] / b["trades"] * 100, 1),
        "avg_pnl":  round(b["pnl"] / b["trades"], 2),
        "pct":      round(b["trades"] / total * 100, 1) if total else 0,
        "untagged": name == UNTAGGED_LABEL,
    } for name, b in buckets.items()]
    # best strategy first, Untagged last
    rows.sort(key=lambda x: (x["untagged"], -x["pnl"], x["label"].lower()))
    return rows
def _hold_time(rt_rows):
    win_times  = []
    loss_times = []
    for r in rt_rows:
        if r.entry_time and r.exit_time and not r.is_open:
            mins = (r.exit_time - r.entry_time).total_seconds() / 60
            if r.net_pnl > 0:
                win_times.append(mins)
            else:
                loss_times.append(mins)
    return {
        "winners": round(sum(win_times)  / len(win_times),  1) if win_times  else 0,
        "losers":  round(sum(loss_times) / len(loss_times), 1) if loss_times else 0,
    }
def get_closed_months():
    """First day of every finished month that has data, newest first."""
    current = date.today().replace(day=1)
    rows = db.session.query(DailySummary.date).filter(DailySummary.date < current).all()
    return sorted({d.replace(day=1) for (d,) in rows}, reverse=True)


def get_dashboard_metrics(period: str = "mtd", month: date = None):
    today = date.today()
    end = today

    if period == "month":
        # A whole closed month: 1st to last day
        start = month
        end = (month + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    elif period == "wtd":
        # Week starts Monday
        start = today - timedelta(days=today.weekday())
    elif period == "mtd":
        start = today.replace(day=1)
    elif period == "ytd":
        start = today.replace(month=1, day=1)
    else:  # "all"
        start = date(2000, 1, 1)

    summaries = DailySummary.query.filter(
        DailySummary.date >= start,
        DailySummary.date <= end
    ).order_by(DailySummary.date).all()
    rt_rows = RtTrade.query.filter(
        RtTrade.date >= start,
        RtTrade.date <= end,
        RtTrade.is_open == False
    ).all()
    winners = [r for r in rt_rows if r.net_pnl > 0]
    losers  = [r for r in rt_rows if r.net_pnl <= 0]
    total         = len(rt_rows)
    total_net     = sum(s.net_pnl          for s in summaries)
    total_commish = sum(s.total_commission for s in summaries)
    gross_profit  = sum(r.net_pnl for r in winners)
    gross_loss    = abs(sum(r.net_pnl for r in losers))
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss else None
    win_rate   = round(len(winners) / total * 100, 1) if total else 0
    avg_win    = round(gross_profit / len(winners), 2) if winners else 0
    avg_loss   = round(gross_loss   / len(losers),  2) if losers  else 0
    # R ratio (payoff): average winner / average loser, from unrounded sums.
    # None when there is nothing to divide by.
    r_ratio    = round((gross_profit / len(winners)) / (gross_loss / len(losers)), 2) \
                 if winners and gross_loss else None
    expectancy = round((win_rate/100 * avg_win) - ((1 - win_rate/100) * avg_loss), 2) if total else 0
    # Extra counts for Card 1
    total_executions = StgExecution.query.filter(
        StgExecution.date >= start,
        StgExecution.date <= end
    ).count()
    trading_days     = len(summaries)
    daily_avg_trades = round(sum(s.total_trades for s in summaries) / trading_days, 1) if trading_days else 0
    sym_per_day = db.session.query(
        OdsDailySymbol.date,
        db.func.count(db.func.distinct(OdsDailySymbol.symbol)).label("n")
    ).filter(
        OdsDailySymbol.date >= start,
        OdsDailySymbol.date <= end
    ).group_by(OdsDailySymbol.date).all()
    daily_avg_symbols = round(sum(r.n for r in sym_per_day) / len(sym_per_day), 1) if sym_per_day else 0
    equity_curve   = []
    running = 0
    peak    = 0
    max_dd  = 0
    for s in summaries:
        running += s.net_pnl
        equity_curve.append({"date": s.date.isoformat(), "equity": round(running, 2)})
        if running > peak:
            peak = running
        dd = peak - running
        if dd > max_dd:
            max_dd = dd
    avg_pnl_by_day  = [{"date": s.date.isoformat(),
                         "avg_pnl": round(s.net_pnl / s.total_trades, 2) if s.total_trades else 0}
                        for s in summaries]
    win_rate_by_day = [{"date": s.date.isoformat(), "win_rate": s.win_rate}
                        for s in summaries]
    by_tag = _tag_perf(rt_rows)
    return {
        # Totals
        "net_pnl":           round(total_net, 2),
        "total_commissions": round(total_commish, 2),
        "total_executions":  total_executions,
        "daily_avg_trades":  daily_avg_trades,
        "daily_avg_symbols": daily_avg_symbols,
        # Trade-level metrics (from rt_trades)
        "win_rate":         win_rate,
        "loss_rate":        round(100 - win_rate, 1),
        "profit_factor":    profit_factor,
        "avg_winner":       avg_win,
        "avg_loser":        avg_loss,
        "total_winners":    round(gross_profit, 2),
        "total_losers":     round(gross_loss, 2),
        "r_ratio":          r_ratio,
        "expectancy":       expectancy,
        "max_drawdown":     round(max_dd, 2),
        "total_trades":     total,
        "winning_trades":   len(winners),
        "losing_trades":    len(losers),
        "hold_time":        _hold_time(rt_rows),
        # Charts
        "equity_curve":     equity_curve,
        "avg_pnl_by_day":   avg_pnl_by_day,
        "win_rate_by_day":  win_rate_by_day,
        "pnl_by_day":       [{"date": s.date.isoformat(), "pnl": s.net_pnl} for s in summaries],
        # Performance breakdowns (from rt_trades)
        "by_price":         _bucket_pnl(rt_rows),
        "by_hour":          _hour_pnl(rt_rows),
        "by_dow":           _dow_pnl(rt_rows),
        "by_tag":           by_tag,
        "has_tagged":       any(not r["untagged"] for r in by_tag),
        # Bounds of the selected period, used to build Trades links (None start = ALL)
        "period_start":     None if period == "all" else start.isoformat(),
        "period_end":       end.isoformat(),
    }