"""Market data: ccxt exchange access, paginated OHLCV download and a CSV cache.

Only public endpoints are used. No API keys are read or needed.
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path

import ccxt
import pandas as pd

log = logging.getLogger(__name__)

OHLCV_COLS = ["open", "high", "low", "close", "volume"]


def make_exchange(exchange_id: str):
    """Create a ccxt client for public data. Honours HTTPS_PROXY if set
    (ccxt does not read proxy environment variables on its own)."""
    opts: dict = {"enableRateLimit": True, "timeout": 30_000}
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if proxy:
        opts["httpsProxy"] = proxy
    try:
        cls = getattr(ccxt, exchange_id)
    except AttributeError as exc:
        raise ValueError(f"Unknown ccxt exchange id: {exchange_id!r}") from exc
    return cls(opts)


def timeframe_ms(exchange, timeframe: str) -> int:
    return exchange.parse_timeframe(timeframe) * 1000


def _to_frame(rows: list[list]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=OHLCV_COLS, index=pd.DatetimeIndex([], tz="UTC", name="ts"))
    df = pd.DataFrame(rows, columns=["ts", *OHLCV_COLS])
    df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df = df.drop_duplicates("ts").set_index("ts").sort_index()
    return df.astype(float)


def drop_unclosed(df: pd.DataFrame, tf_ms: int, now_ms: int | None = None) -> pd.DataFrame:
    """Remove the bar that is still forming. Trading on it would be look-ahead."""
    if df.empty:
        return df
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    # explicit unit: pandas 3 may store us or ns resolution
    bar_open_ms = df.index.as_unit("ms").asi8
    # Also drops placeholder candles some exchanges return for future dates.
    closed = bar_open_ms + tf_ms <= now_ms
    return df[closed]


def fetch_ohlcv_range(exchange, symbol: str, timeframe: str, since_ms: int,
                      limit: int = 300, max_retries: int = 4) -> pd.DataFrame:
    """Download every bar from since_ms to now, paging forward."""
    tf_ms = timeframe_ms(exchange, timeframe)
    now_ms = exchange.milliseconds()
    rows: list[list] = []
    cursor = since_ms
    last_seen = -1
    while cursor < now_ms:
        for attempt in range(max_retries):
            try:
                batch = exchange.fetch_ohlcv(symbol, timeframe, since=cursor, limit=limit)
                break
            except (ccxt.NetworkError, ccxt.ExchangeNotAvailable, ccxt.RequestTimeout) as exc:
                wait = 2 ** attempt
                log.warning("fetch_ohlcv %s failed (%s); retrying in %ss", symbol, exc, wait)
                time.sleep(wait)
        else:
            raise RuntimeError(f"Could not download {symbol} after {max_retries} attempts")

        if not batch:
            cursor += limit * tf_ms          # gap before listing: skip ahead
            continue
        newest = batch[-1][0]
        if newest <= last_seen:              # exchange is not paging any further
            break
        rows.extend(batch)
        last_seen = newest
        cursor = newest + tf_ms
    return _to_frame(rows)


def cache_path(cache_dir: Path, exchange_id: str, symbol: str, timeframe: str) -> Path:
    safe = symbol.replace("/", "-").replace(":", "-")
    return cache_dir / f"{exchange_id}_{safe}_{timeframe}.csv"


def load_history(exchange, exchange_id: str, symbol: str, timeframe: str,
                 start: str, cache_dir: Path, refresh: bool = True) -> pd.DataFrame:
    """Return closed bars for symbol from `start`, using/refreshing a CSV cache."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_path(cache_dir, exchange_id, symbol, timeframe)
    tf_ms = timeframe_ms(exchange, timeframe)
    start_ms = exchange.parse8601(pd.Timestamp(start, tz="UTC").isoformat())

    cached = pd.DataFrame()
    if path.exists():
        cached = pd.read_csv(path, index_col="ts", parse_dates=["ts"])
        if cached.index.tz is None:
            cached.index = cached.index.tz_localize("UTC")

    if refresh or cached.empty:
        # Incremental update from the end of the cache. Delete the CSV to force a full reload.
        since = int(cached.index[-1].timestamp() * 1000) + tf_ms if not cached.empty else start_ms
        fresh = fetch_ohlcv_range(exchange, symbol, timeframe, since)
        df = pd.concat([cached, fresh]) if not cached.empty else fresh
        df = df[~df.index.duplicated(keep="last")].sort_index()
        df = drop_unclosed(df, tf_ms, exchange.milliseconds())
        df.to_csv(path, index_label="ts")
    else:
        df = cached

    return df[df.index >= pd.Timestamp(start, tz="UTC")]


def load_universe(cfg, refresh: bool = True, start: str | None = None) -> dict[str, pd.DataFrame]:
    ex = make_exchange(cfg.exchange_id)
    out = {}
    for sym in cfg.symbols:
        df = load_history(ex, cfg.exchange_id, sym, cfg.timeframe, start or cfg.bt_start,
                          cfg.path(cfg.cache_dir), refresh=refresh)
        log.info("%s: %d bars %s -> %s", sym, len(df),
                 df.index[0].date() if len(df) else "-", df.index[-1].date() if len(df) else "-")
        out[sym] = df
    return out


def fetch_recent(exchange, symbol: str, timeframe: str, bars: int) -> pd.DataFrame:
    """Most recent `bars` closed bars, for the live loop (no cache)."""
    tf_ms = timeframe_ms(exchange, timeframe)
    since = exchange.milliseconds() - (bars + 2) * tf_ms
    df = fetch_ohlcv_range(exchange, symbol, timeframe, since)
    return drop_unclosed(df, tf_ms, exchange.milliseconds()).tail(bars)
