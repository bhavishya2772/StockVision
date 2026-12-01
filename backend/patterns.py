"""
patterns.py -- Quantitative Candlestick Pattern Detection Engine

Rule-based detection over OHLCV pandas DataFrames using strictly backward
indexing (i, i-1, i-2) with zero future bar access.
Guards against zero-range candles (high == low) and NaN values.
Returns structured pattern dictionaries with:
  {date, pattern, direction, strength, rule_match, timeframe, candle_index}
"""

import pandas as pd
import numpy as np


# ---------------------------------------------------------------------------
# Helpers (Zero-Range & NaN Safe)
# ---------------------------------------------------------------------------

def _valid_candles(df: pd.DataFrame) -> pd.Series:
    """Boolean mask for bars with finite OHLC values and non-zero range (High > Low)."""
    if df is None or df.empty:
        return pd.Series(dtype=bool)
    ohlc_valid = (
        df["Open"].notna() &
        df["High"].notna() &
        df["Low"].notna() &
        df["Close"].notna() &
        np.isfinite(df["Open"]) &
        np.isfinite(df["High"]) &
        np.isfinite(df["Low"]) &
        np.isfinite(df["Close"])
    )
    non_zero_range = (df["High"] - df["Low"]) > 1e-9
    return ohlc_valid & non_zero_range


def _body(df: pd.DataFrame) -> pd.Series:
    """Absolute size of the real body."""
    return (df["Close"] - df["Open"]).abs()


def _range(df: pd.DataFrame) -> pd.Series:
    """Full candle range (high - low), clipped to avoid division by zero."""
    return (df["High"] - df["Low"]).clip(lower=1e-9)


def _upper_wick(df: pd.DataFrame) -> pd.Series:
    return df["High"] - df[["Open", "Close"]].max(axis=1)


def _lower_wick(df: pd.DataFrame) -> pd.Series:
    return df[["Open", "Close"]].min(axis=1) - df["Low"]


# ---------------------------------------------------------------------------
# Individual Pattern Detectors (Strictly Backward Indexing)
# ---------------------------------------------------------------------------

def detect_hammer(df: pd.DataFrame) -> pd.Series:
    """
    Hammer (bar i only):
      - Non-zero range & finite OHLC
      - Lower wick >= 2x body
      - Upper wick <= 0.10x total range
      - Body ratio (body/range) <= 0.35
    """
    valid = _valid_candles(df)
    body = _body(df)
    rng = _range(df)
    lw = _lower_wick(df)
    uw = _upper_wick(df)

    return (
        valid &
        (body / rng <= 0.35) &
        (lw >= 2.0 * body) &
        (uw <= 0.10 * rng)
    ).fillna(False)


def detect_inverted_hammer(df: pd.DataFrame) -> pd.Series:
    """
    Inverted Hammer (bar i only):
      - Non-zero range & finite OHLC
      - Upper wick >= 2x body
      - Lower wick <= 0.10x total range
      - Body ratio <= 0.35
    """
    valid = _valid_candles(df)
    body = _body(df)
    rng = _range(df)
    uw = _upper_wick(df)
    lw = _lower_wick(df)

    return (
        valid &
        (body / rng <= 0.35) &
        (uw >= 2.0 * body) &
        (lw <= 0.10 * rng)
    ).fillna(False)


def detect_engulfing(df: pd.DataFrame) -> pd.Series:
    """
    Bullish or Bearish Engulfing (bars i-1 and i only):
      Current candle's real body completely covers the preceding
      opposite-colour candle's real body.
    Returns a Series with values 'bullish', 'bearish', or None.
    """
    result = pd.Series([None] * len(df), index=df.index, dtype=object)
    if len(df) < 2:
        return result

    valid = _valid_candles(df)
    prev_valid = valid.shift(1, fill_value=False)

    prev_open = df["Open"].shift(1)
    prev_close = df["Close"].shift(1)
    curr_open = df["Open"]
    curr_close = df["Close"]

    prev_bearish = prev_close < prev_open
    curr_bullish = curr_close > curr_open
    prev_bullish = prev_close > prev_open
    curr_bearish = curr_close < curr_open

    bullish_engulf = (
        valid &
        prev_valid &
        prev_bearish &
        curr_bullish &
        (curr_open <= prev_close) &
        (curr_close >= prev_open)
    )

    bearish_engulf = (
        valid &
        prev_valid &
        prev_bullish &
        curr_bearish &
        (curr_open >= prev_close) &
        (curr_close <= prev_open)
    )

    result[bullish_engulf] = "bullish"
    result[bearish_engulf] = "bearish"
    return result


def detect_doji(df: pd.DataFrame) -> pd.Series:
    """
    Doji (bar i only):
      - Non-zero range & finite OHLC
      - |Open - Close| <= 0.08 x range
    """
    valid = _valid_candles(df)
    body = _body(df)
    rng = _range(df)
    return (valid & (body <= 0.08 * rng)).fillna(False)


def detect_morning_star(df: pd.DataFrame) -> pd.Series:
    """
    Morning Star (3-candle bullish reversal using strictly bars i-2, i-1, i):
      1. Bar i-2: Long bearish candle (body/range > 0.50)
      2. Bar i-1: Small body star candle (body/range < 0.30) that gaps down
      3. Bar i:   Long bullish candle closing above midpoint of candle i-2
    """
    result = pd.Series(False, index=df.index)
    if len(df) < 3:
        return result

    valid = _valid_candles(df)
    for i in range(2, len(df)):
        if not (valid.iloc[i - 2] and valid.iloc[i - 1] and valid.iloc[i]):
            continue

        c1, c2, c3 = df.iloc[i - 2], df.iloc[i - 1], df.iloc[i]
        r1 = float(c1["High"] - c1["Low"])
        r2 = float(c2["High"] - c2["Low"])
        r3 = float(c3["High"] - c3["Low"])

        b1 = abs(float(c1["Close"] - c1["Open"]))
        b2 = abs(float(c2["Close"] - c2["Open"]))
        b3 = abs(float(c3["Close"] - c3["Open"]))

        first_bearish = c1["Close"] < c1["Open"] and (b1 / r1) > 0.50
        star_small = (b2 / r2) < 0.30
        gap_down = max(c2["Open"], c2["Close"]) < min(c1["Open"], c1["Close"])
        third_bullish = c3["Close"] > c3["Open"] and (b3 / r3) > 0.50
        recovery = c3["Close"] > (c1["Open"] + c1["Close"]) / 2.0

        if first_bearish and star_small and gap_down and third_bullish and recovery:
            result.iloc[i] = True

    return result


def detect_evening_star(df: pd.DataFrame) -> pd.Series:
    """
    Evening Star (3-candle bearish reversal using strictly bars i-2, i-1, i):
      1. Bar i-2: Long bullish candle (body/range > 0.50)
      2. Bar i-1: Small body star candle (body/range < 0.30) that gaps up
      3. Bar i:   Long bearish candle closing below midpoint of candle i-2
    """
    result = pd.Series(False, index=df.index)
    if len(df) < 3:
        return result

    valid = _valid_candles(df)
    for i in range(2, len(df)):
        if not (valid.iloc[i - 2] and valid.iloc[i - 1] and valid.iloc[i]):
            continue

        c1, c2, c3 = df.iloc[i - 2], df.iloc[i - 1], df.iloc[i]
        r1 = float(c1["High"] - c1["Low"])
        r2 = float(c2["High"] - c2["Low"])
        r3 = float(c3["High"] - c3["Low"])

        b1 = abs(float(c1["Close"] - c1["Open"]))
        b2 = abs(float(c2["Close"] - c2["Open"]))
        b3 = abs(float(c3["Close"] - c3["Open"]))

        first_bullish = c1["Close"] > c1["Open"] and (b1 / r1) > 0.50
        star_small = (b2 / r2) < 0.30
        gap_up = min(c2["Open"], c2["Close"]) > max(c1["Open"], c1["Close"])
        third_bearish = c3["Close"] < c3["Open"] and (b3 / r3) > 0.50
        breakdown = c3["Close"] < (c1["Open"] + c1["Close"]) / 2.0

        if first_bullish and star_small and gap_up and third_bearish and breakdown:
            result.iloc[i] = True

    return result


# ---------------------------------------------------------------------------
# Support / Resistance (Strictly Rolling Backward Window: df.iloc[:i+1])
# ---------------------------------------------------------------------------

def rolling_support_resistance(df: pd.DataFrame, window: int = 20):
    """
    Rolling `window`-period support (min Low) and resistance (max High).
    Uses pandas rolling over df.iloc[:i+1] only (zero future bar access).
    """
    low_clean = pd.to_numeric(df["Low"], errors="coerce").ffill().bfill()
    high_clean = pd.to_numeric(df["High"], errors="coerce").ffill().bfill()
    support = low_clean.rolling(window=window, min_periods=1).min()
    resistance = high_clean.rolling(window=window, min_periods=1).max()
    return support, resistance


# ---------------------------------------------------------------------------
# Qualitative Pattern Strength & Rule Match Descriptions
# ---------------------------------------------------------------------------

def _evaluate_strength_and_rule(
    pattern_type: str,
    df: pd.DataFrame,
    pos: int,
    support: pd.Series,
    resistance: pd.Series,
) -> tuple[str, str]:
    """
    Assign qualitative strength ('High', 'Moderate', 'Low') and a rule-match
    description using strictly historical context up to bar `pos` (no future bars).
    """
    row = df.iloc[pos]
    body = abs(float(row["Close"] - row["Open"]))
    rng = float(row["High"] - row["Low"])
    lw = min(float(row["Open"]), float(row["Close"])) - float(row["Low"])
    uw = float(row["High"]) - max(float(row["Open"]), float(row["Close"]))

    if pattern_type in ("Hammer", "Inverted Hammer"):
        wick = lw if pattern_type == "Hammer" else uw
        wick_ratio = wick / max(body, 1e-9)
        near_sr = False
        if pattern_type == "Hammer" and support is not None and pos < len(support):
            dist_s = abs(float(row["Low"]) - float(support.iloc[pos]))
            near_sr = rng > 0 and (dist_s / rng) < 0.30
        elif pattern_type == "Inverted Hammer" and resistance is not None and pos < len(resistance):
            dist_r = abs(float(row["High"]) - float(resistance.iloc[pos]))
            near_sr = rng > 0 and (dist_r / rng) < 0.30

        if wick_ratio >= 3.0 or (wick_ratio >= 2.2 and near_sr):
            strength = "High"
        elif wick_ratio >= 2.0:
            strength = "Moderate"
        else:
            strength = "Low"

        wick_label = "lower" if pattern_type == "Hammer" else "upper"
        sr_note = " near rolling S/R" if near_sr else ""
        rule = f"{wick_label.capitalize()} wick {wick_ratio:.1f}x body (<=35% body/range){sr_note}"
        return strength, rule

    if "Engulfing" in pattern_type:
        prev_body = abs(float(df.iloc[pos - 1]["Close"] - df.iloc[pos - 1]["Open"])) if pos > 0 else body
        ratio = body / max(prev_body, 1e-9)
        if ratio >= 1.5:
            strength = "High"
        elif ratio >= 1.1:
            strength = "Moderate"
        else:
            strength = "Low"
        rule = f"Current body engulfs prior opposite body ({ratio:.1f}x size)"
        return strength, rule

    if pattern_type == "Morning Star":
        return "High", "3-bar bullish reversal: bearish bar, gap-down star, >50% recovery"

    if pattern_type == "Evening Star":
        return "High", "3-bar bearish reversal: bullish bar, gap-up star, >50% breakdown"

    if pattern_type == "Doji":
        near_sr = False
        if resistance is not None and pos < len(resistance):
            if rng > 0 and abs(float(row["High"]) - float(resistance.iloc[pos])) / rng < 0.20:
                near_sr = True
        if support is not None and pos < len(support):
            if rng > 0 and abs(float(row["Low"]) - float(support.iloc[pos])) / rng < 0.20:
                near_sr = True
        strength = "Moderate" if near_sr else "Low"
        rule = "Indecision body <=8% of range" + (" at rolling S/R bound" if near_sr else "")
        return strength, rule

    return "Moderate", "Rule-matched candlestick formation"


# ---------------------------------------------------------------------------
# Aggregate Scanner
# ---------------------------------------------------------------------------

def scan_patterns(df: pd.DataFrame, timeframe: str = "1D", lookback: int = 25) -> list[dict]:
    """
    Run all detectors on the DataFrame and return a list of pattern
    dictionaries for the most recent rows that fire a signal.
    Each entry: {date, pattern, direction, strength, rule_match, timeframe, candle_index}
    """
    if df is None or df.empty or len(df) < 3:
        return []

    hammer = detect_hammer(df)
    inv_hammer = detect_inverted_hammer(df)
    engulfing = detect_engulfing(df)
    doji = detect_doji(df)
    morning_star = detect_morning_star(df)
    evening_star = detect_evening_star(df)

    support, resistance = rolling_support_resistance(df, window=20)
    tf_label = {"1d": "1D", "1wk": "1W", "1mo": "1M"}.get(timeframe.lower(), timeframe.upper())

    patterns: list[dict] = []
    actual_lookback = min(lookback, len(df))

    for i in range(-actual_lookback, 0):
        idx = df.index[i]
        pos = len(df) + i  # absolute backward-only index
        date_str = str(idx)[:10]

        def _append(name: str, direction: str):
            strength, rule_match = _evaluate_strength_and_rule(name, df, pos, support, resistance)
            patterns.append({
                "date": date_str,
                "pattern": name,
                "direction": direction,
                "strength": strength,
                "rule_match": rule_match,
                "timeframe": tf_label,
                "candle_index": pos,
            })

        if bool(hammer.iloc[i]):
            _append("Hammer", "bullish")
        if bool(inv_hammer.iloc[i]):
            _append("Inverted Hammer", "bullish")

        eng = engulfing.iloc[i]
        if eng is not None:
            _append("Bullish Engulfing" if eng == "bullish" else "Bearish Engulfing", eng)

        if bool(doji.iloc[i]):
            _append("Doji", "neutral")
        if bool(morning_star.iloc[i]):
            _append("Morning Star", "bullish")
        if bool(evening_star.iloc[i]):
            _append("Evening Star", "bearish")

    return patterns
