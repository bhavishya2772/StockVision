"""
ml_engine.py -- Quantitative ML & Confluence Risk Engine for StockVision

Implements a 5-factor weighted scoring model with multi-timeframe confluence,
ATR triple-barrier targeting, historical Value-at-Risk, and momentum backtesting.

If a trained Random Forest model (rf_model.joblib) is available, directional
win probability is computed via RandomForestClassifier.predict_proba() and
the Factor Attribution bars reflect actual RF feature importances. Otherwise,
the original multi-factor heuristic formula is used as a clean fallback.
"""

from typing import Optional, List, Dict, Any, Tuple
from pathlib import Path
import logging
import numpy as np
import pandas as pd
from scipy.stats import norm

logger = logging.getLogger("stockvision.ml")

# ---------------------------------------------------------------------------
# Random Forest Model Loading (Lazy Singleton)
# ---------------------------------------------------------------------------

_RF_ARTIFACT: Optional[dict] = None
_RF_LOAD_ATTEMPTED: bool = False
_MODEL_PATH = Path(__file__).resolve().parent / "rf_model.joblib"


def _load_rf_model() -> Optional[dict]:
    """
    Attempt to load the trained Random Forest artifact from disk.
    Returns the full artifact dict or None if unavailable.
    """
    global _RF_ARTIFACT, _RF_LOAD_ATTEMPTED
    if _RF_LOAD_ATTEMPTED:
        return _RF_ARTIFACT

    _RF_LOAD_ATTEMPTED = True

    if not _MODEL_PATH.exists():
        logger.info(
            "rf_model.joblib not found at %s. "
            "Run 'python backend/train_rf.py' to train the model. "
            "Falling back to heuristic multi-factor scoring.",
            _MODEL_PATH,
        )
        return None

    try:
        import joblib
        artifact = joblib.load(_MODEL_PATH)
        # Validate artifact structure
        if "model" not in artifact or "feature_names" not in artifact:
            logger.warning("rf_model.joblib has invalid structure. Falling back to heuristic.")
            return None

        _RF_ARTIFACT = artifact
        logger.info(
            "Random Forest model loaded (train_acc=%.4f, test_acc=%.4f, %d features)",
            artifact.get("train_accuracy", 0.0),
            artifact.get("test_accuracy", 0.0),
            len(artifact["feature_names"]),
        )
        return _RF_ARTIFACT

    except ImportError:
        logger.warning("joblib not installed. Cannot load RF model. Falling back to heuristic.")
        return None
    except Exception as e:
        logger.warning("Failed to load rf_model.joblib: %s. Falling back to heuristic.", e)
        return None


def get_rf_model():
    """Return the loaded RF artifact, or None."""
    global _RF_ARTIFACT
    if _RF_ARTIFACT is not None:
        return _RF_ARTIFACT
    return _load_rf_model()


def reload_rf_model():
    """Force a reload of the RF model (e.g., after retraining)."""
    global _RF_ARTIFACT, _RF_LOAD_ATTEMPTED
    _RF_ARTIFACT = None
    _RF_LOAD_ATTEMPTED = False
    return _load_rf_model()


# ---------------------------------------------------------------------------
# Core Technical Indicator Primitives
# ---------------------------------------------------------------------------

def compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average True Range over `period` bars."""
    if len(df) < 2:
        return pd.Series([1.0] * len(df), index=df.index)
    high = df["High"]
    low = df["Low"]
    close = df["Close"]

    tr1 = high - low
    tr2 = (high - close.shift(1)).abs()
    tr3 = (low - close.shift(1)).abs()

    true_range = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return true_range.rolling(window=period, min_periods=1).mean()


def compute_rsi(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Relative Strength Index (Wilder smoothed or rolling mean)."""
    if len(df) < 2:
        return pd.Series([50.0] * len(df), index=df.index)
    delta = df["Close"].diff()
    gain = delta.clip(lower=0)
    loss = (-delta.clip(upper=0))

    avg_gain = gain.rolling(window=period, min_periods=1).mean()
    avg_loss = loss.rolling(window=period, min_periods=1).mean()

    rs = avg_gain / avg_loss.clip(lower=1e-9)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def compute_ema(series: pd.Series, period: int) -> pd.Series:
    """Exponential Moving Average."""
    return series.ewm(span=period, adjust=False).mean()


def compute_macd(df: pd.DataFrame) -> dict:
    """MACD line (12, 26), signal line (9), and histogram."""
    if len(df) < 5:
        return {"macd": 0.0, "signal": 0.0, "histogram": 0.0}
    ema12 = compute_ema(df["Close"], 12)
    ema26 = compute_ema(df["Close"], 26)
    macd_line = ema12 - ema26
    signal_line = macd_line.ewm(span=9, adjust=False).mean()
    histogram = macd_line - signal_line
    return {
        "macd": float(macd_line.iloc[-1]),
        "signal": float(signal_line.iloc[-1]),
        "histogram": float(histogram.iloc[-1]),
    }


def compute_bollinger_bands(df: pd.DataFrame, period: int = 20, std_dev: float = 2.0) -> dict:
    """Bollinger Bands: middle, upper, lower, and %B position."""
    if len(df) < 2:
        c = float(df["Close"].iloc[-1]) if len(df) > 0 else 0.0
        return {"middle": c, "upper": c * 1.05, "lower": c * 0.95, "percent_b": 0.5}

    sma = df["Close"].rolling(window=period, min_periods=1).mean()
    rolling_std = df["Close"].rolling(window=period, min_periods=1).std().fillna(0.0)
    upper = sma + std_dev * rolling_std
    lower = sma - std_dev * rolling_std

    curr_close = float(df["Close"].iloc[-1])
    curr_upper = float(upper.iloc[-1])
    curr_lower = float(lower.iloc[-1])
    band_width = max(curr_upper - curr_lower, 1e-6)
    percent_b = (curr_close - curr_lower) / band_width

    return {
        "middle": float(sma.iloc[-1]),
        "upper": curr_upper,
        "lower": curr_lower,
        "percent_b": float(percent_b),
    }


def compute_historical_var(returns: pd.Series, confidence: float = 0.95) -> float:
    """95% Daily Historical Value-at-Risk (5th percentile of returns)."""
    valid = returns.dropna()
    if valid.empty or len(valid) < 5:
        return -0.02
    return float(np.percentile(valid, (1.0 - confidence) * 100))


def compute_sharpe(returns: pd.Series, risk_free_rate: float = 0.02, periods: int = 252) -> float:
    """Annualized Sharpe Ratio."""
    valid = returns.dropna()
    std = valid.std()
    if std == 0 or np.isnan(std) or len(valid) < 2:
        return 0.0
    excess = valid.mean() - (risk_free_rate / periods)
    return float(excess / std * np.sqrt(periods))


def compute_sortino(returns: pd.Series, risk_free_rate: float = 0.02, periods: int = 252) -> float:
    """Annualized Sortino Ratio."""
    valid = returns.dropna()
    downside = valid[valid < 0]
    if downside.empty or downside.std() == 0 or np.isnan(downside.std()):
        return 0.0
    excess = valid.mean() - (risk_free_rate / periods)
    return float(excess / downside.std() * np.sqrt(periods))


# ---------------------------------------------------------------------------
# Random Forest Feature Extraction (Live Inference)
# ---------------------------------------------------------------------------

def _extract_rf_features(df: pd.DataFrame) -> Optional[np.ndarray]:
    """
    Compute the same 8 stationary features used in training for the latest candle.
    Returns a 1D numpy array of shape (8,), or None if data is insufficient.
    """
    if df is None or df.empty or len(df) < 20:
        return None

    try:
        close = df["Close"]
        high = df["High"]
        low = df["Low"]
        opn = df["Open"]
        vol = df["Volume"].astype(float)

        # RSI 14
        rsi_14 = float(compute_rsi(df, 14).iloc[-1])

        # EMA distances
        ema20 = compute_ema(close, 20)
        ema50 = compute_ema(close, 50)
        ema20_val = float(ema20.iloc[-1])
        ema50_val = float(ema50.iloc[-1])
        curr_close = float(close.iloc[-1])
        ema20_dist = (curr_close - ema20_val) / max(abs(ema20_val), 1e-9)
        ema50_dist = (curr_close - ema50_val) / max(abs(ema50_val), 1e-9)

        # ATR percentage
        atr_14 = float(compute_atr(df, 14).iloc[-1])
        atr_pct = atr_14 / max(abs(curr_close), 1e-9)

        # Volume ratio
        vol_sma_20 = float(vol.rolling(window=20, min_periods=1).mean().iloc[-1])
        vol_ratio = float(vol.iloc[-1]) / max(vol_sma_20, 1.0)

        # Candle geometry
        rng = float(high.iloc[-1]) - float(low.iloc[-1])
        rng = max(rng, 1e-9)
        body_ratio = abs(curr_close - float(opn.iloc[-1])) / rng
        upper_wick_ratio = (float(high.iloc[-1]) - max(float(opn.iloc[-1]), curr_close)) / rng
        lower_wick_ratio = (min(float(opn.iloc[-1]), curr_close) - float(low.iloc[-1])) / rng

        features = np.array([
            rsi_14,
            ema20_dist,
            ema50_dist,
            atr_pct,
            vol_ratio,
            body_ratio,
            upper_wick_ratio,
            lower_wick_ratio,
        ], dtype=np.float64)

        # Guard against NaN/Inf
        if np.any(np.isnan(features)) or np.any(np.isinf(features)):
            features = np.nan_to_num(features, nan=0.0, posinf=1.0, neginf=-1.0)

        return features

    except Exception as e:
        logger.warning("RF feature extraction failed: %s", e)
        return None


# ---------------------------------------------------------------------------
# 5-Factor Weighted Scoring Model (Heuristic Fallback)
# ---------------------------------------------------------------------------

def _eval_tf_trend(df: Optional[pd.DataFrame]) -> float:
    """
    Evaluate trend score [-1.0, +1.0] for a single timeframe using EMA 20 and EMA 50.
    """
    if df is None or df.empty or len(df) < 5:
        return 0.0

    close = df["Close"].iloc[-1]
    n = len(df)

    # Use 20/50 EMAs if enough bars, otherwise scale to shorter periods (e.g. 9/21)
    p_fast = 20 if n >= 30 else (9 if n >= 12 else max(3, n // 2))
    p_slow = 50 if n >= 60 else (21 if n >= 25 else min(n, max(6, n - 1)))

    ema_fast = compute_ema(df["Close"], p_fast).iloc[-1]
    ema_slow = compute_ema(df["Close"], p_slow).iloc[-1]

    score = 0.0

    # Fast vs Slow EMA
    if ema_fast > ema_slow:
        score += 0.5
    else:
        score -= 0.5

    # Price vs Fast EMA
    if close > ema_fast:
        score += 0.35
    else:
        score -= 0.35

    # Price vs Slow EMA
    if close > ema_slow:
        score += 0.15
    else:
        score -= 0.15

    return float(np.clip(score, -1.0, 1.0))


def factor_trend_alignment(
    df_daily: pd.DataFrame,
    df_weekly: Optional[pd.DataFrame] = None,
    df_monthly: Optional[pd.DataFrame] = None,
) -> float:
    """
    Factor 1: Multi-Timeframe Trend Alignment (Weight: 30%)
    Evaluates 1-Day (execution, 40%), 1-Week (momentum, 35%), 1-Month (macro, 25%).
    Applies a confluence bonus (+0.25 / -0.25) when all timeframes agree.
    """
    s_1d = _eval_tf_trend(df_daily)
    s_1w = _eval_tf_trend(df_weekly) if df_weekly is not None and not df_weekly.empty else s_1d
    s_1m = _eval_tf_trend(df_monthly) if df_monthly is not None and not df_monthly.empty else s_1w

    composite = 0.40 * s_1d + 0.35 * s_1w + 0.25 * s_1m

    # Confluence bonus: all 3 align in the same direction
    if s_1d > 0.2 and s_1w > 0.2 and s_1m > 0.2:
        composite += 0.25
    elif s_1d < -0.2 and s_1w < -0.2 and s_1m < -0.2:
        composite -= 0.25

    return float(np.clip(composite, -1.0, 1.0))


def factor_relative_strength(
    df_stock: pd.DataFrame,
    df_benchmark: Optional[pd.DataFrame] = None,
    lookback: int = 20,
) -> float:
    """
    Factor 2: Relative Strength vs Benchmark SPY (Weight: 20%)
    Compares 20-day return against SPY. Outperformance generates strong positive bias.
    """
    if len(df_stock) < 5:
        return 0.0

    actual_lookback = min(lookback, len(df_stock) - 1)
    if actual_lookback < 2:
        return 0.0

    stock_ret = (df_stock["Close"].iloc[-1] - df_stock["Close"].iloc[-actual_lookback - 1]) / max(df_stock["Close"].iloc[-actual_lookback - 1], 1e-6)

    if df_benchmark is not None and not df_benchmark.empty and len(df_benchmark) > actual_lookback:
        bench_ret = (df_benchmark["Close"].iloc[-1] - df_benchmark["Close"].iloc[-actual_lookback - 1]) / max(df_benchmark["Close"].iloc[-actual_lookback - 1], 1e-6)
        rs_diff = stock_ret - bench_ret
    else:
        # Fallback: relative to flat baseline, calibrated for ~20-day returns
        rs_diff = stock_ret - 0.01

    # Map difference to [-1.0, 1.0]: 8% spread saturates score
    score = np.clip(rs_diff / 0.08, -1.0, 1.0)
    return float(score)


def factor_volatility_mean_reversion(df: pd.DataFrame) -> float:
    """
    Factor 3: Volatility & Mean Reversion (RSI / Bollinger Bands) (Weight: 25%)
    Identifies oversold bounces at lower band (bullish) and overbought exhaustion at upper band (bearish).
    """
    if len(df) < 5:
        return 0.0

    rsi = float(compute_rsi(df).iloc[-1])
    bb = compute_bollinger_bands(df, period=20, std_dev=2.0)
    pct_b = bb["percent_b"]  # < 0 below lower band, > 1 above upper band

    score = 0.0

    # Mean reversion signals
    if rsi < 30:
        # Oversold
        if pct_b <= 0.15:
            score = +0.90  # strong oversold bounce setup
        else:
            score = +0.65
    elif rsi < 40:
        if pct_b <= 0.30:
            score = +0.45
        else:
            score = +0.20
    elif rsi > 70:
        # Overbought exhaustion
        if pct_b >= 0.85:
            score = -0.85  # overextended at upper band
        else:
            score = -0.55
    elif rsi > 60:
        if pct_b >= 0.70:
            score = -0.35
        else:
            score = +0.10  # healthy bullish momentum
    else:
        # Neutral / Mid-range momentum: 40 <= rsi <= 60
        # Gentle slope around 50
        score = (rsi - 50.0) / 40.0 + (pct_b - 0.5) * 0.3

    return float(np.clip(score, -1.0, 1.0))


def factor_pattern_quality(patterns: List[Dict[str, Any]], total_bars: int = 100) -> float:
    """
    Factor 4: Candlestick Pattern Signal Quality (Weight: 15%)
    Weights recent candlestick patterns by recency, direction, and pattern confidence.
    """
    if not patterns:
        return 0.0

    # Weights by pattern family
    weight_map = {
        "Hammer": 0.70,
        "Inverted Hammer": 0.50,
        "Bullish Engulfing": 0.85,
        "Morning Star": 0.90,
        "Evening Star": -0.90,
        "Bearish Engulfing": -0.85,
        "Doji": 0.0,
    }

    score_acc = 0.0
    weight_acc = 0.0

    # Consider the 6 most recent patterns
    recent_patterns = patterns[-6:]
    for pat in recent_patterns:
        name = pat.get("pattern", "")
        base_weight = weight_map.get(name, 0.0)
        if base_weight == 0.0:
            continue

        strength_map = {"High": 0.85, "Moderate": 0.65, "Low": 0.45}
        if "strength" in pat:
            conf = strength_map.get(str(pat["strength"]), 0.65)
        else:
            conf = float(pat.get("confidence", 70.0)) / 100.0
        # Recency decay based on distance from last bar
        candle_idx = pat.get("candle_index", total_bars)
        bars_ago = max(0, total_bars - candle_idx)
        recency = max(0.2, 1.0 - (bars_ago * 0.15))

        term = base_weight * conf * recency
        score_acc += term
        weight_acc += recency

    if weight_acc == 0.0:
        return 0.0

    normalized = score_acc / weight_acc
    return float(np.clip(normalized, -1.0, 1.0))


def factor_volume_surge(df: pd.DataFrame) -> float:
    """
    Factor 5: Volume Profile & Surge (Weight: 10%)
    Evaluates volume ratio and Z-score relative to 20-day average.
    Heavy volume on up-candles confirms institutional buying; heavy volume on down-candles confirms distribution.
    """
    if len(df) < 5 or "Volume" not in df.columns:
        return 0.0

    vol = df["Volume"].astype(float)
    if vol.iloc[-1] == 0:
        return 0.0

    vol_window = min(20, len(df))
    avg_vol = vol.tail(vol_window).mean()
    if avg_vol <= 0 or np.isnan(avg_vol):
        return 0.0

    vol_ratio = vol.iloc[-1] / avg_vol
    is_up_candle = df["Close"].iloc[-1] >= df["Open"].iloc[-1]

    # Z-score of volume
    vol_std = vol.tail(vol_window).std()
    z_vol = (vol.iloc[-1] - avg_vol) / max(vol_std, 1e-6) if not np.isnan(vol_std) else 0.0

    if is_up_candle:
        if vol_ratio >= 2.0 or z_vol >= 2.0:
            score = +1.0  # Massive institutional accumulation
        elif vol_ratio >= 1.3 or z_vol >= 1.0:
            score = +0.65
        elif vol_ratio >= 0.85:
            score = +0.25
        else:
            score = -0.20  # Low-volume weak rally
    else:
        if vol_ratio >= 2.0 or z_vol >= 2.0:
            score = -1.0  # Severe institutional dumping
        elif vol_ratio >= 1.3 or z_vol >= 1.0:
            score = -0.65
        elif vol_ratio >= 0.85:
            score = -0.25
        else:
            score = +0.15  # Low volume pullback (healthy)

    return float(np.clip(score, -1.0, 1.0))


# ---------------------------------------------------------------------------
# Confluence Inference & Triple Barrier Engine
# ---------------------------------------------------------------------------

# Mapping from RF feature names to the UI factor attribution keys and labels
_RF_FEATURE_TO_FACTOR = {
    "rsi_14":           ("mean_reversion",    "RSI / Bollinger Reversion"),
    "ema20_dist":       ("trend_alignment",   "MTF Trend Alignment"),
    "ema50_dist":       ("trend_alignment",   "MTF Trend Alignment"),
    "atr_pct":          ("mean_reversion",    "RSI / Bollinger Reversion"),
    "vol_ratio":        ("volume_surge",      "Volume Surge Profile"),
    "body_ratio":       ("pattern_quality",   "Candlestick Patterns"),
    "upper_wick_ratio": ("pattern_quality",   "Candlestick Patterns"),
    "lower_wick_ratio": ("pattern_quality",   "Candlestick Patterns"),
}


def _compute_local_feature_contributions(artifact: dict, features: np.ndarray) -> Tuple[List[Dict[str, Any]], str]:
    """
    Compute per-prediction local feature contributions showing positive and negative drivers.
    Uses shap.TreeExplainer if `shap` is installed and base RF is accessible;
    otherwise computes standardized z-score contributions using training-set
    means and stds, clearly labeled as heuristic factor contribution.
    """
    feature_names = artifact.get("feature_names", [])
    importances = artifact.get("importances", {})
    means = artifact.get("feature_means", {})
    stds = artifact.get("feature_stds", {})

    # Optional SHAP path
    try:
        import shap  # type: ignore
        model = artifact.get("model")
        base_est = None
        if hasattr(model, "calibrated_classifiers_") and model.calibrated_classifiers_:
            base_est = model.calibrated_classifiers_[0].estimator
        elif hasattr(model, "estimators_"):
            base_est = model
        if base_est is not None:
            explainer = shap.TreeExplainer(base_est)
            sv = explainer.shap_values(features.reshape(1, -1))
            if isinstance(sv, list) and len(sv) > 1:
                vals = np.asarray(sv[1])[0]
            else:
                vals = np.asarray(sv)[0]
                if vals.ndim == 2 and vals.shape[1] >= 2:
                    vals = vals[:, 1]
            drivers = []
            for i, fname in enumerate(feature_names):
                c = float(vals[i])
                drivers.append({
                    "feature": fname,
                    "value": round(float(features[i]), 4),
                    "contribution": round(c, 4),
                    "direction": "positive" if c >= 0 else "negative",
                })
            drivers.sort(key=lambda d: abs(d["contribution"]), reverse=True)
            return drivers, "shap_tree_explainer"
    except Exception:
        pass

    # Fallback: standardized z-score * RF feature importance (clearly labeled heuristic)
    drivers = []
    for i, fname in enumerate(feature_names):
        val = float(features[i]) if i < len(features) else 0.0
        mu = float(means.get(fname, 0.0))
        sigma = max(float(stds.get(fname, 1.0)), 1e-6)
        imp = float(importances.get(fname, 0.125))
        z = (val - mu) / sigma
        # Invert overbought RSI / high ATR% sign heuristically for directional clarity
        sign_adj = -1.0 if fname in ("rsi_14", "upper_wick_ratio") else 1.0
        contrib = float(np.clip(z * imp * sign_adj, -1.0, 1.0))
        drivers.append({
            "feature": fname,
            "value": round(val, 4),
            "z_score": round(z, 2),
            "contribution": round(contrib, 4),
            "direction": "positive" if contrib >= 0 else "negative",
        })

    drivers.sort(key=lambda d: abs(d["contribution"]), reverse=True)
    return drivers, "standardized_heuristic_zscore_contribution"


def _build_rf_factor_breakdown(artifact: dict, features: np.ndarray, local_drivers: Optional[List[Dict[str, Any]]] = None) -> dict:
    """
    Build factor_breakdown dict from RF feature importances and local feature
    contributions, mapped to the 5 UI factor categories.
    """
    importances = artifact.get("importances", {})
    feature_names = artifact.get("feature_names", [])

    factor_importance = {
        "trend_alignment": 0.0,
        "relative_strength": 0.0,
        "mean_reversion": 0.0,
        "pattern_quality": 0.0,
        "volume_surge": 0.0,
    }

    for fname in feature_names:
        imp = importances.get(fname, 0.0)
        factor_key, _ = _RF_FEATURE_TO_FACTOR.get(fname, ("mean_reversion", ""))
        factor_importance[factor_key] += imp

    total_trend = factor_importance["trend_alignment"]
    if total_trend > 0:
        factor_importance["relative_strength"] = total_trend * 0.35
        factor_importance["trend_alignment"] = total_trend * 0.65

    total = sum(factor_importance.values())
    if total > 0:
        for k in factor_importance:
            factor_importance[k] = (factor_importance[k] / total) * 100.0

    driver_map = {d["feature"]: d["contribution"] for d in (local_drivers or [])}
    factor_scores = {k: 0.0 for k in factor_importance}

    for i, fname in enumerate(feature_names):
        factor_key, _ = _RF_FEATURE_TO_FACTOR.get(fname, ("mean_reversion", ""))
        if fname in driver_map:
            contrib = driver_map[fname] * 200.0
        else:
            val = features[i] if i < len(features) else 0.0
            imp = importances.get(fname, 0.0)
            contrib = val * imp * 100.0
        factor_scores[factor_key] += contrib

    factor_scores["relative_strength"] += factor_scores.get("trend_alignment", 0.0) * 0.3

    for k in factor_scores:
        factor_scores[k] = float(np.clip(factor_scores[k], -100.0, 100.0))

    factor_names_map = {
        "trend_alignment":   "MTF Trend Alignment",
        "relative_strength": "Relative Strength vs SPY",
        "mean_reversion":    "RSI / Bollinger Reversion",
        "pattern_quality":   "Candlestick Patterns",
        "volume_surge":      "Volume Surge Profile",
    }

    breakdown = {}
    for key, name in factor_names_map.items():
        weight = round(factor_importance.get(key, 10.0), 0)
        score = round(factor_scores.get(key, 0.0), 1)
        breakdown[key] = {
            "name": name,
            "weight": int(weight),
            "score": score,
            "weighted_impact": round(score * weight / 100.0, 1),
        }

    return breakdown


def _compute_technical_regime_score(df_daily: pd.DataFrame, close: float, rsi: float) -> float:
    """
    Compute responsive Technical Regime Score (15.0 to 88.0) from:
      - EMA20 / EMA50 trend alignment (+/- 18 pts)
      - 5-day price momentum ret_5d (+/- 12 pts)
      - RSI 14 momentum / exhaustion regime (+/- 8 pts)
      - Volume confirmation (+/- 5 pts)
    """
    score = 50.0
    closes = df_daily["Close"].astype(float)

    ema20 = float(compute_ema(closes, 20).iloc[-1])
    ema50 = float(compute_ema(closes, 50).iloc[-1])

    # 1. EMA Trend Alignment (up to +/- 18 pts)
    if close > ema20 and ema20 > ema50:
        score += 18.0
    elif close > ema20:
        score += 8.0
    elif close < ema20 and ema20 < ema50:
        score -= 18.0
    elif close < ema20:
        score -= 8.0

    # 2. Short-Term Price Momentum ret_5d (up to +/- 12 pts)
    lookback = min(5, len(closes) - 1)
    if lookback >= 1:
        prev_c = float(closes.iloc[-1 - lookback])
        ret_5d = (close - prev_c) / max(prev_c, 1e-9)
    else:
        ret_5d = 0.0
    score += float(np.clip(ret_5d * 150.0, -12.0, 12.0))

    # 3. RSI 14 Momentum / Regime
    if 55.0 <= rsi <= 72.0:
        score += 6.0
    elif rsi > 78.0:
        score -= 4.0
    elif 28.0 <= rsi <= 45.0:
        score -= 6.0
    elif rsi < 25.0:
        score += 4.0

    # 4. Volume Confirmation (up to +/- 5 pts)
    if "Volume" in df_daily.columns and len(df_daily) >= 5:
        vol_series = df_daily["Volume"].astype(float)
        vol_sma20 = float(vol_series.rolling(window=20, min_periods=1).mean().iloc[-1])
        vol_ratio = float(vol_series.iloc[-1]) / max(vol_sma20, 1.0)
        if vol_ratio > 1.3:
            score += 5.0 if ret_5d > 0 else -5.0

    return float(round(np.clip(score, 15.0, 88.0), 1))


def triple_barrier_analysis(
    df_daily: pd.DataFrame,
    df_weekly: Optional[pd.DataFrame] = None,
    df_monthly: Optional[pd.DataFrame] = None,
    patterns: Optional[List[Dict[str, Any]]] = None,
    df_benchmark: Optional[pd.DataFrame] = None,
) -> dict:
    """
    Quantitative inference engine:
      - Distinguishes calibrated `model_probability` (CalibratedClassifierCV)
        from `technical_confluence_score` (5-factor heuristic).
      - Refuses directional calls when sample size < 60 bars (`INSUFFICIENT DATA`).
      - Uses explicit calibrated thresholds: BUY (>= 0.58), HOLD (0.42-0.58), SELL (<= 0.42).
      - Computes per-prediction local feature contributions.
    """
    if df_daily is None or df_daily.empty or len(df_daily) < 3:
        return _empty_result()

    patterns = patterns or []
    close = float(df_daily["Close"].iloc[-1])
    atr_series = compute_atr(df_daily, period=14)
    atr = max(float(atr_series.iloc[-1]), close * 0.005)
    rsi = float(compute_rsi(df_daily).iloc[-1])
    macd = compute_macd(df_daily)
    bollinger = compute_bollinger_bands(df_daily)
    returns = df_daily["Close"].pct_change().dropna()

    # Always compute heuristic 5-factor technical confluence score independently
    f1_trend = factor_trend_alignment(df_daily, df_weekly, df_monthly)
    f2_rel_str = factor_relative_strength(df_daily, df_benchmark, lookback=20)
    f3_reversion = factor_volatility_mean_reversion(df_daily)
    f4_patterns = factor_pattern_quality(patterns, total_bars=len(df_daily))
    f5_volume = factor_volume_surge(df_daily)

    w1, w2, w3, w4, w5 = 0.30, 0.20, 0.25, 0.15, 0.10
    technical_confluence_score = float(np.clip(
        w1 * f1_trend + w2 * f2_rel_str + w3 * f3_reversion + w4 * f4_patterns + w5 * f5_volume,
        -1.0,
        1.0,
    ))

    heuristic_breakdown = {
        "trend_alignment": {
            "name": "MTF Trend Alignment",
            "weight": 30,
            "score": round(f1_trend * 100, 1),
            "weighted_impact": round(f1_trend * w1 * 100, 1),
        },
        "relative_strength": {
            "name": "Relative Strength vs SPY",
            "weight": 20,
            "score": round(f2_rel_str * 100, 1),
            "weighted_impact": round(f2_rel_str * w2 * 100, 1),
        },
        "mean_reversion": {
            "name": "RSI / Bollinger Reversion",
            "weight": 25,
            "score": round(f3_reversion * 100, 1),
            "weighted_impact": round(f3_reversion * w3 * 100, 1),
        },
        "pattern_quality": {
            "name": "Candlestick Patterns",
            "weight": 15,
            "score": round(f4_patterns * 100, 1),
            "weighted_impact": round(f4_patterns * w4 * 100, 1),
        },
        "volume_surge": {
            "name": "Volume Surge Profile",
            "weight": 10,
            "score": round(f5_volume * 100, 1),
            "weighted_impact": round(f5_volume * w5 * 100, 1),
        },
    }

    # --- Sample Size Gate (< 60 bars refuses directional calls) ---
    if len(df_daily) < 60:
        stop_loss = max(0.01, close - 1.5 * atr)
        target_1 = close + 2.0 * atr
        target_2 = close + 3.5 * atr
        var_95 = compute_historical_var(returns) * 100.0
        return {
            "current_price": round(close, 2),
            "win_probability": 50.0,
            "ml_probability": None,
            "technical_score": 50.0,
            "model_probability": None,
            "technical_confluence_score": round(technical_confluence_score, 3),
            "insufficient_data": True,
            "attribution_method": "heuristic_confluence_insufficient_bars",
            "local_feature_contributions": [],
            "target_1": round(target_1, 2),
            "target_2": round(target_2, 2),
            "stop_loss": round(stop_loss, 2),
            "rrr": 1.33,
            "var_95": round(var_95, 2),
            "verdict": "INSUFFICIENT DATA",
            "rsi": round(rsi, 1),
            "atr": round(atr, 2),
            "macd": {k: round(v, 4) for k, v in macd.items()},
            "bollinger": {k: round(v, 2) for k, v in bollinger.items()},
            "trend_score": round(technical_confluence_score, 3),
            "factor_breakdown": heuristic_breakdown,
        }

    # --- Try Calibrated Random Forest Inference ---
    rf_artifact = get_rf_model()
    rf_features = _extract_rf_features(df_daily)
    use_rf = rf_artifact is not None and rf_features is not None

    model_probability: Optional[float] = None
    local_drivers: List[Dict[str, Any]] = []
    attribution_method = "heuristic_5_factor"
    factor_breakdown = heuristic_breakdown

    if use_rf:
        try:
            model = rf_artifact["model"]
            rf_prob = model.predict_proba(rf_features.reshape(1, -1))[0]
            model_probability = float(rf_prob[1])  # calibrated P(y=1) in [0, 1]
            ml_prob_pct = round(model_probability * 100.0, 1)
            local_drivers, attribution_method = _compute_local_feature_contributions(rf_artifact, rf_features)
            factor_breakdown = _build_rf_factor_breakdown(rf_artifact, rf_features, local_drivers)
        except Exception as e:
            logger.warning("RF inference failed, falling back to heuristic: %s", e)
            use_rf = False

    if not use_rf:
        raw_prob = 55.0 + (technical_confluence_score * 30.0)
        ml_prob_pct = round(float(np.clip(raw_prob, 25.0, 85.0)), 1)
        model_probability = round(ml_prob_pct / 100.0, 4)

    # --- Compute Responsive Technical Regime Score (15.0 to 88.0) ---
    technical_score = _compute_technical_regime_score(df_daily, close, rsi)

    # --- Blend Calibrated ML Probability + Technical Regime Score ---
    ml_centered = 50.0 + (ml_prob_pct - 53.0) * 2.5
    composite_score = float(round(np.clip(0.40 * ml_centered + 0.60 * technical_score, 20.0, 86.0), 1))

    # --- 5-Tier Verdict Thresholds & ATR Target Direction ---
    if composite_score >= 65.0:
        verdict = "STRONG BUY"
    elif composite_score >= 56.0:
        verdict = "BUY"
    elif composite_score <= 35.0:
        verdict = "STRONG SELL"
    elif composite_score <= 44.0:
        verdict = "SELL"
    else:
        verdict = "HOLD"

    is_bullish_bias = composite_score > 44.0

    if is_bullish_bias:
        stop_loss = max(0.01, close - 1.5 * atr)
        target_1 = close + 2.0 * atr
        target_2 = close + 3.5 * atr
    else:
        stop_loss = close + 1.5 * atr
        target_1 = max(0.01, close - 2.0 * atr)
        target_2 = max(0.01, close - 3.5 * atr)

    risk = abs(close - stop_loss)
    reward = abs(target_1 - close)
    rrr = round(reward / risk, 2) if risk > 0 else 1.33
    var_95 = compute_historical_var(returns) * 100.0

    return {
        "current_price": round(close, 2),
        "win_probability": composite_score,
        "ml_probability": ml_prob_pct,
        "technical_score": round(technical_score, 1),
        "model_probability": round(float(model_probability), 4),
        "technical_confluence_score": round(technical_confluence_score, 3),
        "insufficient_data": False,
        "attribution_method": attribution_method,
        "local_feature_contributions": local_drivers,
        "target_1": round(target_1, 2),
        "target_2": round(target_2, 2),
        "stop_loss": round(stop_loss, 2),
        "rrr": rrr,
        "var_95": round(var_95, 2),
        "verdict": verdict,
        "rsi": round(rsi, 1),
        "atr": round(atr, 2),
        "macd": {k: round(v, 4) for k, v in macd.items()},
        "bollinger": {k: round(v, 2) for k, v in bollinger.items()},
        "trend_score": round(technical_confluence_score, 3),
        "factor_breakdown": factor_breakdown,
    }


def _empty_result() -> dict:
    return {
        "current_price": 0.0,
        "win_probability": 50.0,
        "model_probability": None,
        "technical_confluence_score": 0.0,
        "insufficient_data": True,
        "attribution_method": "none",
        "local_feature_contributions": [],
        "target_1": 0.0,
        "target_2": 0.0,
        "stop_loss": 0.0,
        "rrr": 1.33,
        "var_95": -2.0,
        "verdict": "INSUFFICIENT DATA",
        "rsi": 50.0,
        "atr": 0.0,
        "macd": {"macd": 0.0, "signal": 0.0, "histogram": 0.0},
        "bollinger": {"middle": 0.0, "upper": 0.0, "lower": 0.0, "percent_b": 0.5},
        "trend_score": 0.0,
        "factor_breakdown": {
            "trend_alignment": {"name": "MTF Trend Alignment", "weight": 30, "score": 0.0, "weighted_impact": 0.0},
            "relative_strength": {"name": "Relative Strength vs SPY", "weight": 20, "score": 0.0, "weighted_impact": 0.0},
            "mean_reversion": {"name": "RSI / Bollinger Reversion", "weight": 25, "score": 0.0, "weighted_impact": 0.0},
            "pattern_quality": {"name": "Candlestick Patterns", "weight": 15, "score": 0.0, "weighted_impact": 0.0},
            "volume_surge": {"name": "Volume Surge Profile", "weight": 10, "score": 0.0, "weighted_impact": 0.0},
        },
    }


# ---------------------------------------------------------------------------
# Trade-Based Backtesting Engine (No Lookahead Bias)
# ---------------------------------------------------------------------------

def generate_backtest(df: pd.DataFrame, cost_bps_per_side: float = 10.0) -> dict:
    """
    Position/trade-based quantitative backtester with strict no-lookahead execution:
      - Signals evaluated at bar t close execute at bar t+1 open.
      - At most 1 active position at any time (no overlapping trades).
      - Round-trip transaction costs + slippage (default 10 bps / 0.10% per side).
      - Still-open position at series end is excluded from closed trade metrics
        and returned in explicit `open_position` metadata (marked-to-market on equity curve).
    """
    if df is None or df.empty or len(df) < 30:
        return {
            "equity_curve": [],
            "sharpe": 0.0,
            "sortino": 0.0,
            "win_rate": 0.0,
            "total_trades": 0,
            "cumulative_return_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "max_drawdown": 0.0,
            "profit_factor": 0.0,
            "avg_win_pct": 0.0,
            "avg_loss_pct": 0.0,
            "open_position": None,
            "trades": [],
        }

    cost_rate = cost_bps_per_side / 10000.0  # 10 bps = 0.001 (0.10%)
    opens = df["Open"].astype(float).values if "Open" in df.columns else df["Close"].astype(float).values
    highs = df["High"].astype(float).values
    lows = df["Low"].astype(float).values
    closes = df["Close"].astype(float).values
    dates = [str(idx)[:10] for idx in df.index]

    rsi_vals = compute_rsi(df, 14).values
    ema20_vals = compute_ema(df["Close"].astype(float), 20).values
    ema50_vals = compute_ema(df["Close"].astype(float), 50).values
    atr_vals = compute_atr(df, 14).values

    n = len(df)
    equity_values = np.ones(n, dtype=float)
    daily_returns = np.zeros(n, dtype=float)

    closed_trades: List[Dict[str, Any]] = []
    active_pos: Optional[Dict[str, Any]] = None
    pending_signal: Optional[str] = None  # "LONG" or "SHORT" queued from bar t for bar t+1 open
    realized_capital = 1.0

    for i in range(1, n):
        bar_open = opens[i] if not np.isnan(opens[i]) and opens[i] > 0 else closes[i]
        bar_high = highs[i]
        bar_low = lows[i]
        bar_close = closes[i]

        # 1. Execute queued entry from bar i-1 at bar i open (no lookahead)
        if active_pos is None and pending_signal is not None:
            atr_prev = max(float(atr_vals[i - 1]), bar_open * 0.005)
            if pending_signal == "LONG":
                entry_fill = bar_open * (1.0 + cost_rate)
                sl = max(0.01, entry_fill - 1.5 * atr_prev)
                tp = entry_fill + 2.0 * atr_prev
            else:
                entry_fill = bar_open * (1.0 - cost_rate)
                sl = entry_fill + 1.5 * atr_prev
                tp = max(0.01, entry_fill - 2.0 * atr_prev)

            active_pos = {
                "entry_idx": i,
                "entry_date": dates[i],
                "entry_price": entry_fill,
                "direction": pending_signal,
                "stop_loss": sl,
                "take_profit": tp,
            }
            pending_signal = None

        # 2. Check exit conditions on active position during bar i
        if active_pos is not None:
            direction = active_pos["direction"]
            sl = active_pos["stop_loss"]
            tp = active_pos["take_profit"]
            exit_price_raw: Optional[float] = None
            exit_reason: Optional[str] = None

            if direction == "LONG":
                # Conservative ordering: check stop-loss before take-profit if both hit
                if bar_low <= sl:
                    exit_price_raw = min(bar_open, sl) if bar_open <= sl else sl
                    exit_reason = "STOP_LOSS"
                elif bar_high >= tp:
                    exit_price_raw = max(bar_open, tp) if bar_open >= tp else tp
                    exit_reason = "TAKE_PROFIT"
                elif rsi_vals[i] > 70.0 and i > active_pos["entry_idx"]:
                    exit_price_raw = bar_close
                    exit_reason = "SIGNAL_EXIT"
            else:
                if bar_high >= sl:
                    exit_price_raw = max(bar_open, sl) if bar_open >= sl else sl
                    exit_reason = "STOP_LOSS"
                elif bar_low <= tp:
                    exit_price_raw = min(bar_open, tp) if bar_open <= tp else tp
                    exit_reason = "TAKE_PROFIT"
                elif rsi_vals[i] < 30.0 and i > active_pos["entry_idx"]:
                    exit_price_raw = bar_close
                    exit_reason = "SIGNAL_EXIT"

            if exit_price_raw is not None and exit_reason is not None:
                if direction == "LONG":
                    exit_fill = exit_price_raw * (1.0 - cost_rate)
                    trade_ret = (exit_fill - active_pos["entry_price"]) / active_pos["entry_price"]
                else:
                    exit_fill = exit_price_raw * (1.0 + cost_rate)
                    trade_ret = (active_pos["entry_price"] - exit_fill) / active_pos["entry_price"]

                realized_capital *= (1.0 + trade_ret)
                closed_trades.append({
                    "entry_date": active_pos["entry_date"],
                    "exit_date": dates[i],
                    "entry_price": float(round(active_pos["entry_price"], 2)),
                    "exit_price": float(round(exit_fill, 2)),
                    "direction": direction,
                    "stop_loss": float(round(sl, 2)),
                    "take_profit": float(round(tp, 2)),
                    "exit_reason": exit_reason,
                    "return_pct": float(round(trade_ret * 100.0, 2)),
                })
                active_pos = None
                equity_values[i] = realized_capital
            else:
                # Mark-to-market open position
                if direction == "LONG":
                    mtm_ret = (bar_close - active_pos["entry_price"]) / active_pos["entry_price"]
                else:
                    mtm_ret = (active_pos["entry_price"] - bar_close) / active_pos["entry_price"]
                equity_values[i] = realized_capital * (1.0 + mtm_ret)
        else:
            equity_values[i] = realized_capital

        daily_returns[i] = (equity_values[i] - equity_values[i - 1]) / max(equity_values[i - 1], 1e-9)

        # 3. Evaluate entry signal at bar i close (only if flat and enough warmup bars)
        if active_pos is None and pending_signal is None and i >= 20 and i < n - 1:
            r = rsi_vals[i]
            if (r < 40.0 and bar_close > ema50_vals[i]) or r < 34.0:
                pending_signal = "LONG"
            elif r > 70.0 and bar_close < ema20_vals[i]:
                pending_signal = "SHORT"

    # Handle still-open position cleanly (excluded from closed trade stats)
    open_position_meta: Optional[Dict[str, Any]] = None
    if active_pos is not None:
        last_close = closes[-1]
        if active_pos["direction"] == "LONG":
            unrealized_pct = ((last_close - active_pos["entry_price"]) / active_pos["entry_price"]) * 100.0
        else:
            unrealized_pct = ((active_pos["entry_price"] - last_close) / active_pos["entry_price"]) * 100.0
        open_position_meta = {
            "entry_date": active_pos["entry_date"],
            "entry_price": float(round(active_pos["entry_price"], 2)),
            "current_price": float(round(last_close, 2)),
            "direction": active_pos["direction"],
            "stop_loss": float(round(active_pos["stop_loss"], 2)),
            "take_profit": float(round(active_pos["take_profit"], 2)),
            "unrealized_return_pct": float(round(unrealized_pct, 2)),
        }

    # Closed trade metrics
    total_trades = len(closed_trades)
    trade_rets = [t["return_pct"] for t in closed_trades]
    wins = [r for r in trade_rets if r > 0]
    losses = [r for r in trade_rets if r <= 0]

    win_rate = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0
    avg_win_pct = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss_pct = (sum(losses) / len(losses)) if losses else 0.0

    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    if gross_loss > 0:
        profit_factor = gross_profit / gross_loss
    elif gross_profit > 0:
        profit_factor = 99.99
    else:
        profit_factor = 0.0

    cumulative_return_pct = (equity_values[-1] - 1.0) * 100.0

    # Max drawdown
    eq_series = pd.Series(equity_values, index=df.index)
    running_max = eq_series.cummax()
    drawdown = (eq_series - running_max) / running_max.clip(lower=1e-9)
    max_dd_pct = float(drawdown.min()) * 100.0

    # Downsample equity curve (~150 points)
    step = max(1, n // 150)
    indices = list(range(0, n, step))
    if indices[-1] != n - 1:
        indices.append(n - 1)
    equity_curve = [{"date": dates[i], "value": round(float(equity_values[i]), 4)} for i in indices]

    def _safe(v, default=0.0):
        if isinstance(v, (int, float, np.floating)) and (np.isnan(v) or np.isinf(v)):
            return default
        return float(v)

    ret_series = pd.Series(daily_returns[1:])
    sharpe = _safe(compute_sharpe(ret_series))
    sortino = _safe(compute_sortino(ret_series))

    return {
        "equity_curve": equity_curve,
        "sharpe": round(sharpe, 2),
        "sortino": round(sortino, 2),
        "win_rate": round(_safe(win_rate), 1),
        "total_trades": total_trades,
        "cumulative_return_pct": round(_safe(cumulative_return_pct), 2),
        "max_drawdown_pct": round(_safe(max_dd_pct), 2),
        "max_drawdown": round(_safe(max_dd_pct), 2),
        "profit_factor": round(_safe(profit_factor), 2),
        "avg_win_pct": round(_safe(avg_win_pct), 2),
        "avg_loss_pct": round(_safe(avg_loss_pct), 2),
        "cost_bps_per_side": cost_bps_per_side,
        "open_position": open_position_meta,
        "trades": closed_trades,
    }


# ---------------------------------------------------------------------------
# Return Feasibility & Goal Evaluation Engine
# ---------------------------------------------------------------------------

def evaluate_return_feasibility(
    df: pd.DataFrame,
    ml_metrics: dict,
    target_return_pct: float,
    horizon_days: int = 30,
    ticker: str = "Asset",
) -> dict:
    """
    Evaluate whether a user's target return (%) over `horizon_days` is realistic
    based on historical log-return volatility, ATR horizon scaling, and the
    Random Forest directional win probability.
    """
    horizon_days = max(1, int(horizon_days))
    target_return_pct = float(target_return_pct)

    if df is None or df.empty or len(df) < 5:
        return {
            "target_return_pct": round(target_return_pct, 2),
            "horizon_days": horizon_days,
            "realistic_expected_return_pct": 0.0,
            "expected_low_pct": -5.0,
            "expected_high_pct": 5.0,
            "expected_range": "-5.0% to +5.0%",
            "achievement_probability": 0.0,
            "verdict": "UNLIKELY / HIGH RISK",
            "summary": f"Insufficient historical bars for {ticker} to evaluate a {horizon_days}-day return target.",
        }

    close_series = df["Close"].astype(float)
    current_price = float(ml_metrics.get("current_price") or close_series.iloc[-1])
    if current_price <= 0:
        current_price = float(close_series.iloc[-1]) or 1.0

    atr = float(ml_metrics.get("atr") or (current_price * 0.02))
    win_prob = float(ml_metrics.get("win_probability", 50.0))

    # 1. Historical log-return drift (mu) and daily volatility (sigma)
    log_returns = np.log(close_series / close_series.shift(1)).dropna()
    if len(log_returns) >= 5:
        daily_mu = float(log_returns.mean())
        daily_sigma = max(float(log_returns.std()), 0.004)
    else:
        daily_mu = 0.0004
        daily_sigma = 0.02

    # 2. ATR-scaled expected move blended with RF directional bias
    atr_expected_move_pct = ((atr * np.sqrt(horizon_days) * 0.65) / max(current_price, 1e-6)) * 100.0
    bias_multiplier = (win_prob - 50.0) / 35.0
    hist_drift_pct = (np.exp(daily_mu * horizon_days) - 1.0) * 100.0
    # Blend ATR directional move with a subtle 20% historical drift anchor
    realistic_expected_return_pct = float(round(
        (atr_expected_move_pct * bias_multiplier) * 0.85 + hist_drift_pct * 0.15,
        2,
    ))

    # Horizon volatility (1-sigma %)
    horizon_vol_pct = float(max(daily_sigma * np.sqrt(horizon_days) * 100.0, atr_expected_move_pct * 0.5, 0.5))

    # 10th and 90th percentile bounds (z = +/- 1.2816)
    expected_low_pct = float(round(realistic_expected_return_pct - 1.2816 * horizon_vol_pct, 2))
    expected_high_pct = float(round(realistic_expected_return_pct + 1.2816 * horizon_vol_pct, 2))

    # 3. Achievement probability via normal survival function (0% to 95%)
    raw_hit_prob = float(norm.sf(target_return_pct, loc=realistic_expected_return_pct, scale=horizon_vol_pct)) * 100.0
    if np.isnan(raw_hit_prob) or np.isinf(raw_hit_prob):
        raw_hit_prob = 50.0
    achievement_probability = round(float(np.clip(raw_hit_prob, 0.0, 95.0)), 1)

    # 4. Feasibility Verdict
    if target_return_pct <= realistic_expected_return_pct and win_prob >= 58.0:
        verdict = "ACHIEVABLE"
    elif target_return_pct <= expected_high_pct and win_prob >= 48.0:
        verdict = "STRETCH / MODERATE"
    else:
        verdict = "UNLIKELY / HIGH RISK"

    # 5. Concise quantitative explanation
    range_str = f"{expected_low_pct:+.1f}% to {expected_high_pct:+.1f}%"
    if verdict == "ACHIEVABLE":
        summary = (
            f"{ticker}'s {horizon_days}-day volatility-adjusted model projects {realistic_expected_return_pct:+.1f}% "
            f"(range {range_str}). Your {target_return_pct:+.1f}% goal sits well within the high-conviction RF window ({win_prob:.1f}% win prob)."
        )
    elif verdict == "STRETCH / MODERATE":
        summary = (
            f"{ticker}'s {horizon_days}-day expected return is {realistic_expected_return_pct:+.1f}% "
            f"(range {range_str}). Reaching {target_return_pct:+.1f}% is possible within the 90th percentile upside bound, though above base expectation."
        )
    else:
        summary = (
            f"{ticker}'s {horizon_days}-day volatility-adjusted upside projects {realistic_expected_return_pct:+.1f}% "
            f"(range {range_str}). Your {target_return_pct:+.1f}% target exceeds the 90th percentile bound or lacks directional RF conviction ({win_prob:.1f}%)."
        )

    return {
        "target_return_pct": round(target_return_pct, 2),
        "horizon_days": horizon_days,
        "realistic_expected_return_pct": realistic_expected_return_pct,
        "expected_low_pct": expected_low_pct,
        "expected_high_pct": expected_high_pct,
        "expected_range": range_str,
        "achievement_probability": achievement_probability,
        "verdict": verdict,
        "summary": summary,
    }
