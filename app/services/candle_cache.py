"""
1-minute bar cache
==================
One row per (symbol, date) holding the raw provider bars for the whole
04:00-20:00 US/Eastern session, zlib-compressed. Indicators are NOT stored;
market_data.py recalculates them, so new indicators need no new download.

Rules:
  * Bars are requested UNADJUSTED, so they stay on the same price scale as the
    IBKR fills even after a later split / reverse split.
  * Only finished sessions are stored (trade date before today, US/Eastern).
    Errors, empty and truncated responses are never stored.
  * Provider calls are rate limited across processes (gunicorn workers, CLI):
    the free plan allows 5 calls per minute.

Licence note: the data is for personal use; if the Massive account / licence
ends it has to be deleted ("flask --app wsgi clear-candles").
"""
import json
import os
import threading
import time
import zlib
from contextlib import contextmanager
from datetime import datetime, time as dtime, timedelta

import pytz
import requests
from flask import current_app
from sqlalchemy.exc import IntegrityError

from app import db
from app.models import CandleCache, StgExecution

try:
    import fcntl                      # Linux / macOS
except ImportError:                   # pragma: no cover - Windows dev machines
    fcntl = None

EASTERN      = pytz.timezone("US/Eastern")
POLYGON_BASE = "https://api.massive.com/v2/aggs/ticker"

SESSION_START = dtime(4, 0)
SESSION_END   = dtime(20, 0)

CALLS_PER_MINUTE    = 5     # free plan
BACKFILL_PER_MINUTE = 3     # leaves room for pages you open while it runs
HISTORY_DAYS        = 730   # free plan: 2 years
BAR_KEYS            = ("t", "o", "h", "l", "c", "v", "vw")


class MarketDataError(Exception):
    """A problem that is safe to show in the browser (never contains the API key)."""

    def __init__(self, message, retry_after=None, status=None):
        super().__init__(message)
        self.retry_after = retry_after      # seconds, set when rate limited
        self.status = status                # HTTP status, if any


def today_eastern():
    return datetime.now(EASTERN).date()


# ---------------------------------------------------------------------------
# Cross-process helpers (lock files in the Flask instance folder)
# ---------------------------------------------------------------------------

def _instance_file(name):
    os.makedirs(current_app.instance_path, exist_ok=True)
    return os.path.join(current_app.instance_path, name)


@contextmanager
def _locked(name, blocking=True):
    """Exclusive file lock. Yields the open file, or None if busy and not blocking."""
    with open(_instance_file(name), "a+") as fh:
        if fcntl:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                yield None
                return
        try:
            yield fh
        finally:
            if fcntl:
                fcntl.flock(fh, fcntl.LOCK_UN)


def _read_calls(fh):
    fh.seek(0)
    try:
        calls = json.loads(fh.read() or "[]")
    except ValueError:
        return []
    now = time.time()
    return [t for t in calls if isinstance(t, (int, float)) and 0 <= now - t < 60]


def _write_calls(fh, calls):
    fh.seek(0)
    fh.truncate()
    fh.write(json.dumps(calls))
    fh.flush()


def _reserve_call(limit):
    """Take a rate-limit slot. Returns 0 on success, else seconds to wait."""
    with _locked("market_data_calls.json") as fh:
        calls = sorted(_read_calls(fh))
        if len(calls) >= limit:
            return max(1, int(60 - (time.time() - calls[len(calls) - limit])) + 1)
        _write_calls(fh, calls + [time.time()])
        return 0


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------

def _fetch_bars(symbol, trade_date, limit):
    """One API call for the whole session. Returns (bars, complete)."""
    api_key = current_app.config.get("POLYGON_API_KEY", "")
    if not api_key:
        raise MarketDataError("POLYGON_API_KEY not configured in .env")

    wait = _reserve_call(limit)
    if wait:
        raise MarketDataError(f"Rate limit reached, retrying in {wait}s", retry_after=wait)

    start = EASTERN.localize(datetime.combine(trade_date, SESSION_START))
    end   = EASTERN.localize(datetime.combine(trade_date, SESSION_END))
    url = (f"{POLYGON_BASE}/{symbol}/range/1/minute"
           f"/{int(start.timestamp() * 1000)}/{int(end.timestamp() * 1000)}")
    try:
        resp = requests.get(
            url,
            params={"adjusted": "false", "sort": "asc", "limit": 5000},
            headers={"Authorization": f"Bearer {api_key}"},   # key never goes in the URL
            timeout=15,
        )
    except requests.exceptions.Timeout:
        raise MarketDataError("Market data request timed out. Try again.")
    except requests.exceptions.RequestException as e:
        raise MarketDataError(f"Market data request failed ({type(e).__name__})")

    code = resp.status_code
    if code == 429:
        raise MarketDataError("Rate limit reached, retrying in 60s", retry_after=60, status=429)
    if code == 401:
        raise MarketDataError("API key rejected (401). Check POLYGON_API_KEY.", status=401)
    if code == 403:
        raise MarketDataError(
            "Your data plan does not cover this date (403). The free plan is end-of-day "
            "with 2 years of history.", status=403)
    if code != 200:
        raise MarketDataError(f"Market data request failed (HTTP {code})", status=code)

    try:
        body = resp.json()
    except ValueError:
        raise MarketDataError("Market data response was not valid JSON")
    if body.get("status") not in ("OK", "DELAYED"):
        raise MarketDataError(f"Market data error: {body.get('error') or body.get('message') or body.get('status')}")

    bars = [{k: b[k] for k in BAR_KEYS if k in b} for b in body.get("results") or []]
    if not bars:
        raise MarketDataError(f"No 1-min data for {symbol} on {trade_date}. "
                              "Check symbol and that the market was open.")
    return bars, not body.get("next_url")


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

def _pack(bars):
    rows = [[b.get(k) for k in BAR_KEYS] for b in bars]
    return zlib.compress(json.dumps(rows, separators=(",", ":")).encode(), 9)


def _unpack(blob):
    rows = json.loads(zlib.decompress(blob).decode())
    return [{k: v for k, v in zip(BAR_KEYS, row) if v is not None} for row in rows]


def _store(symbol, trade_date, bars):
    row = CandleCache.query.filter_by(symbol=symbol, date=trade_date).first()
    if not row:
        row = CandleCache(symbol=symbol, date=trade_date)
        db.session.add(row)
    row.bars       = _pack(bars)
    row.bar_count  = len(bars)
    row.fetched_at = datetime.utcnow()
    try:
        db.session.commit()
    except IntegrityError:            # another process stored it first
        db.session.rollback()


def get_day_bars(symbol, trade_date, refresh=False, limit=CALLS_PER_MINUTE):
    """
    Bars for one symbol-day, from the cache when possible.
    Returns (bars, from_cache). Raises MarketDataError.
    refresh=True re-downloads; the cached copy is only replaced on success.
    """
    symbol = symbol.upper()
    if not refresh:
        row = CandleCache.query.filter_by(symbol=symbol, date=trade_date).first()
        if row:
            return _unpack(row.bars), True

    bars, complete = _fetch_bars(symbol, trade_date, limit)
    if complete and trade_date < today_eastern():
        _store(symbol, trade_date, bars)
    return bars, False


# ---------------------------------------------------------------------------
# Backfill
# ---------------------------------------------------------------------------

def missing_pairs():
    """(date, symbol) pairs with trades but no cached bars, oldest first."""
    today  = today_eastern()
    oldest = today - timedelta(days=HISTORY_DAYS)
    traded = db.session.query(StgExecution.date, StgExecution.symbol).distinct().all()
    cached = set(db.session.query(CandleCache.date, CandleCache.symbol).all())
    return sorted(
        (d, s) for d, s in {(d, s.upper()) for d, s in traded}
        if oldest <= d < today and (d, s) not in cached
    )


def backfill(log=print):
    """
    Cache every missing symbol-day, slowly enough to respect the rate limit.
    Safe to interrupt and re-run. Only one backfill runs at a time.
    """
    result = {"cached": 0, "failed": 0, "busy": False}
    if not current_app.config.get("POLYGON_API_KEY", ""):
        log("POLYGON_API_KEY not configured; nothing to do.")
        return result

    with _locked("candle_backfill.lock", blocking=False) as lock:
        if lock is None:
            result["busy"] = True
            log("Another backfill is already running.")
            return result

        pairs = missing_pairs()
        db.session.rollback()           # don't hold a read transaction while sleeping
        attempted = set(pairs)
        if not pairs:
            log("Nothing to backfill.")
            return result
        log(f"{len(pairs)} symbol-day(s) to cache, about "
            f"{-(-len(pairs) // BACKFILL_PER_MINUTE)} minute(s).")

        errors_in_a_row = 0
        # The list can grow while we work (an import lands and finds us busy)
        for n, (d, symbol) in enumerate(pairs, 1):
            rate_limited = 0
            while True:
                try:
                    get_day_bars(symbol, d, limit=BACKFILL_PER_MINUTE)
                    result["cached"] += 1
                    errors_in_a_row = 0
                    log(f"[{n}/{len(pairs)}] {d} {symbol}: cached")
                except MarketDataError as e:
                    if e.retry_after and rate_limited < 10:
                        rate_limited += 1 if e.status == 429 else 0
                        time.sleep(e.retry_after)
                        continue
                    if e.status == 401:
                        log(str(e))
                        return result
                    result["failed"] += 1
                    # 403 / "no data" are about this one day; anything else may be an outage
                    if e.status != 403 and not str(e).startswith("No 1-min data"):
                        errors_in_a_row += 1
                    log(f"[{n}/{len(pairs)}] {d} {symbol}: {e}")
                break
            if n == len(pairs):
                new = [p for p in missing_pairs() if p not in attempted]
                db.session.rollback()
                attempted.update(new)
                pairs.extend(new)       # the loop picks these up
            if errors_in_a_row >= 5:
                log("Stopping after 5 errors in a row; run again later.")
                break

        log(f"Done: {result['cached']} cached, {result['failed']} failed.")
    return result


def start_backfill():
    """
    Run backfill() in a background thread so the caller (an import, possibly a
    web request) does not wait. Called after every successful import.
    """
    app = current_app._get_current_object()

    def _run():
        with app.app_context():
            try:
                backfill(log=app.logger.info)
            except Exception:
                app.logger.exception("Candle backfill failed")

    thread = threading.Thread(target=_run, name="candle-backfill", daemon=True)
    thread.start()
    return thread
