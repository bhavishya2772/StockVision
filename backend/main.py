"""
main.py — FastAPI Server for StockVision

Institutional-grade quantitative REST API with robust yfinance MultiIndex handling,
in-memory caching, and resilient fallback mechanisms.
"""

import os
import re
import time
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Dict, Any, Tuple

import numpy as np
import pandas as pd
import yfinance as yf
from fastapi import FastAPI, Query, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from patterns import scan_patterns, rolling_support_resistance
from ml_engine import (
    triple_barrier_analysis,
    generate_backtest,
    evaluate_return_feasibility,
    compute_ema,
    get_rf_model,
)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)s  %(message)s")
logger = logging.getLogger("stockvision")

# ---------------------------------------------------------------------------
# App Initialization & Environment-Restricted CORS
# ---------------------------------------------------------------------------
app = FastAPI(title="StockVision API", version="2.7.0")

_RAW_ORIGINS = os.environ.get(
    "ALLOWED_ORIGINS",
    "http://localhost:8000,http://127.0.0.1:8000,http://localhost:3000,http://127.0.0.1:3000",
)
ALLOWED_ORIGINS = [o.strip() for o in _RAW_ORIGINS.split(",") if o.strip()]
_ALLOW_CREDENTIALS = "*" not in ALLOWED_ORIGINS

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=_ALLOW_CREDENTIALS,
    allow_methods=["GET", "OPTIONS"],
    allow_headers=["*"],
)

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
async def serve_index():
    """Serve the main dashboard HTML."""
    index_path = FRONTEND_DIR / "index.html"
    if index_path.exists():
        return FileResponse(str(index_path))
    return {"message": "StockVision API is running. Frontend directory not found."}


@app.get("/styles.css")
async def serve_css():
    """Serve styles.css at root level."""
    css_path = FRONTEND_DIR / "styles.css"
    if css_path.exists():
        return FileResponse(str(css_path), media_type="text/css")
    raise HTTPException(status_code=404, detail="styles.css not found")


@app.get("/app.js")
async def serve_js():
    """Serve app.js at root level."""
    js_path = FRONTEND_DIR / "app.js"
    if js_path.exists():
        return FileResponse(str(js_path), media_type="application/javascript")
    raise HTTPException(status_code=404, detail="app.js not found")


# ---------------------------------------------------------------------------
# Data Caching (Memory + Disk) & MultiIndex Cleaning
# ---------------------------------------------------------------------------
INTERVAL_MAP = {
    "1d": ("1d", "1y"),
    "1wk": ("1wk", "5y"),
    "1mo": ("1mo", "max"),
}

_CACHE: Dict[Tuple[str, str], Tuple[float, str, pd.DataFrame]] = {}
CACHE_TTL_DEFAULT = float(os.environ.get("CACHE_TTL_SECONDS", "20.0"))
CACHE_TTL_BENCHMARK = 600.0    # 10 minutes for SPY benchmark data
YFINANCE_TIMEOUT = float(os.environ.get("YFINANCE_TIMEOUT", "10.0"))
CACHE_DIR = Path(__file__).resolve().parent / ".cache"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_cache_filename(ticker: str, timeframe: str) -> Path:
    safe_t = re.sub(r"[^A-Za-z0-9._-]", "_", ticker.upper())
    return CACHE_DIR / f"{safe_t}_{timeframe}.csv"


def _get_cached_ohlcv(ticker: str, timeframe: str, ttl: float = CACHE_TTL_DEFAULT) -> Optional[Tuple[pd.DataFrame, str]]:
    key = (ticker, timeframe)
    if key in _CACHE:
        ts, ts_iso, df = _CACHE[key]
        if time.time() - ts < ttl:
            return df.copy(), ts_iso
    return None


def _set_cached_ohlcv(ticker: str, timeframe: str, df: pd.DataFrame, ts_iso: Optional[str] = None):
    iso = ts_iso or _utc_now_iso()
    _CACHE[(ticker, timeframe)] = (time.time(), iso, df.copy())
    # Persist real OHLCV to disk cache for outage resilience
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = _safe_cache_filename(ticker, timeframe)
        df.to_csv(path, index=True)
    except Exception as e:
        logger.debug(f"Could not write disk cache for {ticker} ({timeframe}): {e}")


def _load_disk_cache(ticker: str, timeframe: str) -> Optional[Tuple[pd.DataFrame, str]]:
    path = _safe_cache_filename(ticker, timeframe)
    if not path.exists():
        return None
    try:
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        if df.empty or "Close" not in df.columns or len(df) < 3:
            return None
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
        return df, mtime
    except Exception as e:
        logger.debug(f"Could not read disk cache for {ticker} ({timeframe}): {e}")
        return None


def _clean_yfinance_dataframe(data: pd.DataFrame) -> pd.DataFrame:
    """
    Robustly clean and flatten yfinance DataFrames across all versions.
    Handles MultiIndex columns ('Price', 'Ticker') or ('Ticker', 'Price').
    """
    if data is None or data.empty:
        return pd.DataFrame()

    df = data.copy()

    # Flatten MultiIndex columns
    if isinstance(df.columns, pd.MultiIndex):
        lvl0 = [str(c).strip().capitalize() for c in df.columns.get_level_values(0)]
        lvl1 = [str(c).strip().capitalize() for c in df.columns.get_level_values(1)]

        # Determine which level holds the Price column names (Open, High, Low, Close, Volume)
        if any(c in lvl0 for c in ["Close", "Open", "High"]):
            df.columns = lvl0
        elif any(c in lvl1 for c in ["Close", "Open", "High"]):
            df.columns = lvl1
        else:
            df.columns = lvl0
    else:
        df.columns = [str(c).strip().capitalize() for c in df.columns]

    # Handle alternate column names
    rename_map = {
        "Adj close": "Close",
        "Adj_close": "Close",
        "Adjclose": "Close",
        "Vol": "Volume",
    }
    df = df.rename(columns=rename_map)

    # Coerce to numeric
    for col in ["Open", "High", "Low", "Close", "Volume"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    # Drop invalid rows where Close is missing
    if "Close" in df.columns:
        df = df.dropna(subset=["Close"])

    df = df.ffill().bfill()
    return df


def _generate_synthetic_ohlcv(ticker: str, timeframe: str = "1d") -> pd.DataFrame:
    """Generate synthetic OHLCV bars only as a last-resort simulation fallback."""
    logger.warning(f"Generating synthetic fallback data for {ticker} ({timeframe})")
    n = 200
    dates = pd.date_range(end=pd.Timestamp.now(), periods=n, freq="B" if timeframe == "1d" else "W")

    seed = sum(ord(c) for c in ticker)
    np.random.seed(seed)

    base_price = 100.0 + (seed % 250)
    returns = np.random.normal(0.0008, 0.018, n)
    prices = base_price * np.exp(np.cumsum(returns))

    highs = prices * (1.0 + np.abs(np.random.normal(0.005, 0.006, n)))
    lows = prices * (1.0 - np.abs(np.random.normal(0.005, 0.006, n)))
    opens = prices * (1.0 + np.random.normal(0.0, 0.004, n))
    volumes = np.random.randint(5_000_000, 50_000_000, n)

    df = pd.DataFrame({
        "Open": opens,
        "High": np.maximum(highs, np.maximum(opens, prices)),
        "Low": np.minimum(lows, np.minimum(opens, prices)),
        "Close": prices,
        "Volume": volumes,
    }, index=dates)
    return df


def _fetch_ohlcv_with_meta(
    ticker: str,
    timeframe: str = "1d",
    ttl: float = CACHE_TTL_DEFAULT,
    allow_synthetic: bool = False,
) -> Tuple[pd.DataFrame, str, str]:
    """
    Download OHLCV data with memory + disk caching and explicit data_source tracking.
    Returns (df, data_source, last_updated_iso) where data_source in {"live", "cached", "synthetic"}.
    Raises HTTPException(404/502) if no real data is available and allow_synthetic is False.
    """
    ticker = ticker.upper().strip()
    if not ticker or not re.match(r"^[A-Z0-9.\-=^]{1,15}$", ticker):
        raise HTTPException(status_code=404, detail=f"Invalid ticker symbol: '{ticker}'")

    cached = _get_cached_ohlcv(ticker, timeframe, ttl)
    if cached is not None:
        df_c, ts_iso = cached
        return df_c, "cached", ts_iso

    interval, period = INTERVAL_MAP.get(timeframe, ("1d", "1y"))
    logger.info(f"Fetching market data: {ticker} | interval={interval} period={period}")

    raw_data = pd.DataFrame()
    upstream_error: Optional[Exception] = None
    try:
        raw_data = yf.download(
            ticker,
            period=period,
            interval=interval,
            progress=False,
            auto_adjust=True,
            timeout=YFINANCE_TIMEOUT,
        )
    except Exception as e:
        upstream_error = e
        logger.error(f"yfinance request failed for {ticker}: {e}")

    data = _clean_yfinance_dataframe(raw_data)

    if not data.empty and len(data) >= 3 and "Close" in data.columns:
        for col in ["Open", "High", "Low"]:
            if col not in data.columns:
                data[col] = data["Close"]
        if "Volume" not in data.columns:
            data["Volume"] = 0
        now_iso = _utc_now_iso()
        _set_cached_ohlcv(ticker, timeframe, data, now_iso)
        return data, "live", now_iso

    # Fallback 1: stale in-memory cache of real data
    if (ticker, timeframe) in _CACHE:
        _, ts_iso, df_stale = _CACHE[(ticker, timeframe)]
        logger.warning(f"Using stale in-memory cache for {ticker} ({timeframe})")
        return df_stale.copy(), "cached", ts_iso

    # Fallback 2: disk cache of real data
    disk_hit = _load_disk_cache(ticker, timeframe)
    if disk_hit is not None:
        df_disk, mtime_iso = disk_hit
        _CACHE[(ticker, timeframe)] = (time.time(), mtime_iso, df_disk.copy())
        logger.warning(f"Using disk cache for {ticker} ({timeframe})")
        return df_disk, "cached", mtime_iso

    # Fallback 3: explicit error or last-resort synthetic
    if not allow_synthetic:
        if upstream_error is not None:
            raise HTTPException(
                status_code=502,
                detail=f"Upstream market data provider unavailable for '{ticker}'.",
            )
        raise HTTPException(
            status_code=404,
            detail=f"Ticker '{ticker}' not found or returned insufficient market data.",
        )

    syn_df = _generate_synthetic_ohlcv(ticker, timeframe)
    return syn_df, "synthetic", _utc_now_iso()


def _fetch_ohlcv(ticker: str, timeframe: str = "1d", ttl: float = CACHE_TTL_DEFAULT) -> pd.DataFrame:
    """Backward-compatible wrapper returning DataFrame only (allows synthetic fallback for internal helpers)."""
    df, _, _ = _fetch_ohlcv_with_meta(ticker, timeframe, ttl=ttl, allow_synthetic=True)
    return df


def _serialize_ohlcv(df: pd.DataFrame) -> list[dict]:
    """
    Convert DataFrame to strictly valid, deduplicated, sorted records
    guaranteed to pass TradingView Lightweight Charts validation.
    """
    if df is None or df.empty:
        return []

    records = []
    seen_dates = set()

    for idx, row in df.iterrows():
        try:
            date_str = str(idx)[:10] if hasattr(idx, "strftime") else str(idx)[:10]
            if not date_str or date_str in seen_dates:
                continue
            seen_dates.add(date_str)

            o = float(row["Open"]) if "Open" in row else 0.0
            h = float(row["High"]) if "High" in row else o
            l = float(row["Low"]) if "Low" in row else o
            c = float(row["Close"]) if "Close" in row else o
            v = float(row["Volume"]) if "Volume" in row else 0.0

            if np.isnan(o) or np.isnan(h) or np.isnan(l) or np.isnan(c):
                continue

            actual_h = max(h, o, c)
            actual_l = min(l, o, c)

            records.append({
                "time": str(date_str),
                "open": round(o, 2),
                "high": round(actual_h, 2),
                "low": round(actual_l, 2),
                "close": round(c, 2),
                "volume": int(v) if not np.isnan(v) else 0,
            })
        except Exception:
            continue

    records.sort(key=lambda x: x["time"])
    return records


# ---------------------------------------------------------------------------
# API Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/health")
async def health_check():
    """Return service health, ML model status, and cache statistics."""
    artifact = get_rf_model()
    disk_files = list(CACHE_DIR.glob("*.csv")) if CACHE_DIR.exists() else []
    model_meta = None
    if artifact is not None:
        model_meta = {
            "features": artifact.get("feature_names", []),
            "training_date": artifact.get("training_date"),
            "calibration_method": artifact.get("calibration_method"),
            "train_accuracy": artifact.get("train_accuracy"),
            "test_accuracy": artifact.get("test_accuracy"),
            "brier_score": artifact.get("brier_score"),
            "purge_bars": artifact.get("purge_bars"),
        }
    return {
        "status": "ok",
        "timestamp": _utc_now_iso(),
        "model_loaded": artifact is not None,
        "model_metadata": model_meta,
        "cache_stats": {
            "memory_ohlcv_entries": len(_CACHE),
            "disk_cache_files": len(disk_files),
            "screener_entries": len(_SCREENER_BASE_CACHE),
        },
    }


def _apply_synthetic_safety(ml_result: dict, data_source: str) -> dict:
    """Safety rule: never output BUY or SELL signals when data_source is synthetic."""
    if data_source == "synthetic":
        ml_result["verdict"] = "UNAVAILABLE / SYNTHETIC"
        ml_result["win_probability"] = 50.0
        ml_result["is_simulated"] = True
    else:
        ml_result["is_simulated"] = False
    return ml_result


@app.get("/api/market-data")
async def market_data(
    ticker: str = Query("NVDA", description="Stock ticker symbol"),
    timeframe: str = Query("1d", description="Timeframe: 1d, 1wk, 1mo"),
    target_return: float = Query(8.0, description="User target expected return (%)"),
    horizon_days: int = Query(30, ge=1, le=365, description="Holding horizon in days"),
):
    """
    Fetch live or cached OHLCV data, run candlestick pattern detection,
    and compute multi-factor ML risk inference & return feasibility.
    """
    if timeframe not in INTERVAL_MAP:
        raise HTTPException(status_code=400, detail=f"Invalid timeframe '{timeframe}'. Use: 1d, 1wk, 1mo")

    ticker = ticker.upper().strip()

    # 1. Fetch primary chart data (strict real data or 404/502)
    df_primary, data_source, last_updated = _fetch_ohlcv_with_meta(
        ticker, timeframe, allow_synthetic=False
    )

    # 2. Fetch multi-timeframe data for confluence modeling
    if timeframe == "1d":
        df_daily = df_primary
    else:
        df_daily, _, _ = _fetch_ohlcv_with_meta(ticker, "1d", allow_synthetic=False)

    df_weekly = None
    df_monthly = None
    try:
        df_weekly, _, _ = _fetch_ohlcv_with_meta(ticker, "1wk", ttl=120.0, allow_synthetic=False)
    except Exception:
        pass
    try:
        df_monthly, _, _ = _fetch_ohlcv_with_meta(ticker, "1mo", ttl=300.0, allow_synthetic=False)
    except Exception:
        pass

    # 3. Fetch SPY benchmark data for relative strength factor
    df_spy = None
    try:
        df_spy, _, _ = _fetch_ohlcv_with_meta("SPY", "1d", ttl=CACHE_TTL_BENCHMARK, allow_synthetic=False)
    except Exception as e:
        logger.warning(f"Could not fetch SPY benchmark: {e}")

    # 4. Pattern detection
    patterns = scan_patterns(df_primary, lookback=25, timeframe=timeframe)

    # 5. Support / Resistance
    support, resistance = rolling_support_resistance(df_primary, window=20)
    sr_levels = {
        "support": round(float(support.iloc[-1]), 2),
        "resistance": round(float(resistance.iloc[-1]), 2),
    }

    # 6. ML Risk & Probability Engine with Random Forest inference
    ml_result = triple_barrier_analysis(
        df_daily=df_daily,
        df_weekly=df_weekly,
        df_monthly=df_monthly,
        patterns=patterns,
        df_benchmark=df_spy,
    )
    ml_result = _apply_synthetic_safety(ml_result, data_source)

    # 7. Return Feasibility Evaluation
    feasibility = evaluate_return_feasibility(
        df=df_daily,
        ml_metrics=ml_result,
        target_return_pct=target_return,
        horizon_days=horizon_days,
        ticker=ticker,
    )

    # Calculate 24h price delta
    prev_close = float(df_primary["Close"].iloc[-2]) if len(df_primary) >= 2 else float(df_primary["Close"].iloc[-1])
    curr_close = float(df_primary["Close"].iloc[-1])
    delta_abs = curr_close - prev_close
    delta_pct = (delta_abs / max(prev_close, 1e-6)) * 100.0
    vol_val = df_primary["Volume"].iloc[-1]

    return {
        "ticker": ticker,
        "timeframe": timeframe,
        "data_source": data_source,
        "last_updated": last_updated,
        "is_simulated": data_source == "synthetic",
        "current_price": round(curr_close, 2),
        "change_abs": round(delta_abs, 2),
        "change_pct": round(delta_pct, 2),
        "volume": int(vol_val) if not np.isnan(vol_val) else 0,
        "ohlcv": _serialize_ohlcv(df_primary),
        "patterns": patterns,
        "support_resistance": sr_levels,
        "ml": ml_result,
        "feasibility": feasibility,
    }


@app.get("/api/watchlist")
@app.get("/api/watchlist-summary")
async def watchlist_summary(
    tickers: str = Query("NVDA,AAPL,TSLA,MSFT,SPY,BTC-USD", description="Comma-separated ticker symbols"),
):
    """
    Fetch real-time or cached snapshot overview for multiple symbols simultaneously.
    Never returns hardcoded fake prices if market data is unavailable.
    """
    symbol_list = [s.strip().upper() for s in tickers.split(",") if s.strip()]
    results = []

    df_spy = None
    try:
        df_spy, _, _ = _fetch_ohlcv_with_meta("SPY", "1d", ttl=CACHE_TTL_BENCHMARK, allow_synthetic=False)
    except Exception:
        pass

    for sym in symbol_list:
        try:
            df, data_source, last_updated = _fetch_ohlcv_with_meta(sym, "1d", allow_synthetic=False)
            curr_close = float(df["Close"].iloc[-1])
            prev_close = float(df["Close"].iloc[-2]) if len(df) >= 2 else curr_close
            change_pct = ((curr_close - prev_close) / max(prev_close, 1e-6)) * 100.0

            patterns = scan_patterns(df, lookback=15, timeframe="1d")
            ml = triple_barrier_analysis(df_daily=df, patterns=patterns, df_benchmark=df_spy)
            ml = _apply_synthetic_safety(ml, data_source)
            vol_val = df["Volume"].iloc[-1]

            results.append({
                "ticker": sym,
                "data_source": data_source,
                "last_updated": last_updated,
                "price": round(curr_close, 2),
                "change_pct": round(change_pct, 2),
                "volume": int(vol_val) if not np.isnan(vol_val) else 0,
                "win_probability": ml["win_probability"],
                "verdict": ml["verdict"],
                "trend_score": ml["trend_score"],
                "rsi": ml["rsi"],
                "rrr": ml["rrr"],
                "target_1": ml["target_1"],
                "stop_loss": ml["stop_loss"],
                "recent_pattern": patterns[-1]["pattern"] if patterns else "None Detected",
            })
        except Exception as e:
            logger.warning(f"Market data unavailable for {sym}: {e}")
            results.append({
                "ticker": sym,
                "data_source": "unavailable",
                "last_updated": _utc_now_iso(),
                "price": "N/A",
                "change_pct": None,
                "volume": None,
                "win_probability": None,
                "verdict": "UNAVAILABLE",
                "trend_score": None,
                "rsi": None,
                "rrr": None,
                "target_1": "N/A",
                "stop_loss": "N/A",
                "recent_pattern": "Unavailable",
            })

    return {"watchlist": results}


@app.get("/api/backtest")
async def backtest(
    ticker: str = Query("NVDA", description="Stock ticker symbol"),
):
    """Run a simulated 5-year quantitative momentum backtest."""
    ticker = ticker.upper().strip()
    try:
        df = _fetch_ohlcv(ticker, "1d", ttl=300.0)
    except Exception as e:
        df = _generate_synthetic_ohlcv(ticker, "1d")

    result = generate_backtest(df)
    result["ticker"] = ticker
    return result


# ---------------------------------------------------------------------------
# Higher-Return Stock Screener & Recommender
# ---------------------------------------------------------------------------

SCREENER_UNIVERSE = [
    "NVDA", "AAPL", "TSLA", "MSFT", "AMD", "META",
    "AMZN", "GOOGL", "PLTR", "COIN", "NFLX", "BTC-USD",
]
_SCREENER_BASE_CACHE: Dict[str, Tuple[float, pd.DataFrame, dict]] = {}
CACHE_TTL_SCREENER = 300.0  # 5 minutes


def _get_screener_snapshot(symbol: str, df_spy: Optional[pd.DataFrame]) -> Tuple[pd.DataFrame, dict]:
    """Fetch and cache daily DataFrame + ML inference for a screener symbol (5-min TTL)."""
    now = time.time()
    if symbol in _SCREENER_BASE_CACHE:
        ts, df_cached, ml_cached = _SCREENER_BASE_CACHE[symbol]
        if now - ts < CACHE_TTL_SCREENER:
            return df_cached, ml_cached

    df = _fetch_ohlcv(symbol, "1d", ttl=CACHE_TTL_SCREENER)
    patterns = scan_patterns(df, lookback=15, timeframe="1d")
    ml_res = triple_barrier_analysis(df_daily=df, patterns=patterns, df_benchmark=df_spy)
    _SCREENER_BASE_CACHE[symbol] = (now, df, ml_res)
    return df, ml_res


def _build_screener_reason(df: pd.DataFrame, ml_res: dict) -> str:
    """Generate a concise quantitative reason string for a recommendation."""
    close = float(df["Close"].iloc[-1])
    ema20 = float(compute_ema(df["Close"], 20).iloc[-1])
    ema50 = float(compute_ema(df["Close"], 50).iloc[-1])
    rsi = float(ml_res.get("rsi", 50.0))

    if close > ema20 and ema20 > ema50:
        trend_note = "High momentum confluence above EMA 20/50"
    elif close > ema20:
        trend_note = "Short-term breakout above EMA 20"
    elif rsi < 40.0:
        trend_note = "Oversold mean-reversion bounce setup"
    else:
        trend_note = "Volatility-scaled upside dispersion"

    vol_ratio = 1.0
    if "Volume" in df.columns and len(df) >= 20:
        avg_vol = float(df["Volume"].astype(float).tail(20).mean())
        if avg_vol > 0:
            vol_ratio = float(df["Volume"].iloc[-1]) / avg_vol

    if vol_ratio >= 1.3:
        return f"{trend_note} with {vol_ratio:.1f}x volume expansion"
    return f"{trend_note} with favorable ATR risk-reward"


@app.get("/api/recommend-returns")
async def recommend_returns(
    target_return: float = Query(10.0, description="Target expected return (%)"),
    horizon_days: int = Query(30, ge=1, le=365, description="Holding horizon in days"),
    exclude_ticker: str = Query("", description="Ticker symbol to exclude from recommendations"),
):
    """
    Scan curated liquid universe using Random Forest win probability and
    return feasibility bounds, returning the Top 4 higher-return candidates.
    """
    exclude = exclude_ticker.upper().strip()

    df_spy = None
    try:
        df_spy = _fetch_ohlcv("SPY", "1d", ttl=CACHE_TTL_BENCHMARK)
    except Exception:
        pass

    candidates = []
    for sym in SCREENER_UNIVERSE:
        if sym == exclude:
            continue
        try:
            df, ml_res = _get_screener_snapshot(sym, df_spy)
            feasibility = evaluate_return_feasibility(
                df=df,
                ml_metrics=ml_res,
                target_return_pct=target_return,
                horizon_days=horizon_days,
                ticker=sym,
            )

            expected_ret = float(feasibility["realistic_expected_return_pct"])
            win_prob = float(ml_res.get("win_probability", 50.0))
            hit_prob = float(feasibility["achievement_probability"])

            # Composite ranking score balancing expected return and RF win probability
            rank_score = expected_ret * 1.5 + (win_prob - 50.0) * 0.6 + hit_prob * 0.15

            candidates.append({
                "_rank": rank_score,
                "symbol": sym,
                "price": round(float(ml_res.get("current_price", df["Close"].iloc[-1])), 2),
                "win_probability": round(win_prob, 1),
                "expected_return_pct": round(expected_ret, 2),
                "expected_range": feasibility["expected_range"],
                "target_hit_prob": round(hit_prob, 1),
                "verdict": ml_res.get("verdict", "NEUTRAL"),
                "reason": _build_screener_reason(df, ml_res),
            })
        except Exception as e:
            logger.warning(f"Screener failed for {sym}: {e}")
            continue

    candidates.sort(key=lambda x: x["_rank"], reverse=True)
    top_recs = [{k: v for k, v in c.items() if k != "_rank"} for c in candidates[:4]]

    return {
        "target_return": round(float(target_return), 2),
        "horizon_days": horizon_days,
        "recommendations": top_recs,
    }
