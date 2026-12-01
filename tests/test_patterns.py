import numpy as np
import pandas as pd

import patterns


def _df(rows):
    dates = pd.date_range("2025-01-01", periods=len(rows), freq="B")
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=dates)


def test_hammer_and_inverted_hammer():
    # Hammer: Open=99, High=100, Low=90, Close=100 -> body=1, rng=10, lw=9 (>=2*body), uw=0
    # Inverted Hammer: Open=90, High=100, Low=90, Close=91 -> body=1, rng=10, uw=9, lw=0
    df = _df([
        [99.0, 100.0, 90.0, 100.0, 1000],
        [90.0, 100.0, 90.0, 91.0, 1000],
    ])
    ham = patterns.detect_hammer(df)
    inv = patterns.detect_inverted_hammer(df)
    assert bool(ham.iloc[0]) is True
    assert bool(ham.iloc[1]) is False
    assert bool(inv.iloc[0]) is False
    assert bool(inv.iloc[1]) is True


def test_bullish_and_bearish_engulfing():
    df = _df([
        [105.0, 106.0, 99.0, 100.0, 1000],   # bearish
        [99.0, 107.0, 98.0, 106.0, 1000],    # bullish engulfing
        [105.0, 106.0, 104.0, 105.5, 1000],  # small bullish
        [106.0, 106.5, 102.0, 103.0, 1000],  # bearish engulfing
    ])
    eng = patterns.detect_engulfing(df)
    assert eng.iloc[1] == "bullish"
    assert eng.iloc[3] == "bearish"


def test_doji():
    # Body = 0.2, Range = 10 -> 0.02 <= 0.08
    df = _df([
        [100.0, 105.0, 95.0, 100.2, 1000],
        [100.0, 105.0, 95.0, 104.0, 1000],
    ])
    doji = patterns.detect_doji(df)
    assert bool(doji.iloc[0]) is True
    assert bool(doji.iloc[1]) is False


def test_morning_star_and_evening_star():
    # Morning Star:
    # 0: Long bearish (110 -> 100, range 110..100)
    # 1: Small gap-down star (98 -> 98.2, range 97.5..98.5)
    # 2: Long bullish closing > 105 (99 -> 107, range 99..107)
    df_ms = _df([
        [110.0, 110.0, 100.0, 100.0, 1000],
        [98.0, 98.5, 97.5, 98.2, 1000],
        [99.0, 107.0, 99.0, 107.0, 1000],
    ])
    assert bool(patterns.detect_morning_star(df_ms).iloc[2]) is True

    # Evening Star:
    # 0: Long bullish (100 -> 110)
    # 1: Small gap-up star (111 -> 111.2, range 110.8..112.0)
    # 2: Long bearish closing < 105 (110 -> 102)
    df_es = _df([
        [100.0, 110.0, 100.0, 110.0, 1000],
        [111.0, 112.0, 110.8, 111.2, 1000],
        [110.0, 110.0, 102.0, 102.0, 1000],
    ])
    assert bool(patterns.detect_evening_star(df_es).iloc[2]) is True


def test_zero_range_and_nan_candles_never_trigger():
    df = _df([
        [100.0, 100.0, 100.0, 100.0, 1000],       # zero-range flat bar
        [np.nan, np.nan, np.nan, np.nan, 1000],   # NaN bar
        [100.0, 100.0, 100.0, 100.0, 1000],       # zero-range flat bar
    ])
    assert patterns.scan_patterns(df, timeframe="1d", lookback=10) == []


def test_scan_patterns_returns_qualitative_strength_and_backward_sr():
    df = _df([
        [105.0, 106.0, 99.0, 100.0, 1000],
        [99.0, 107.0, 98.0, 106.0, 1000],
        [99.0, 100.0, 90.0, 100.0, 1000],
    ])
    res = patterns.scan_patterns(df, timeframe="1d", lookback=10)
    assert len(res) >= 2
    for p in res:
        assert p["strength"] in {"High", "Moderate", "Low"}
        assert "rule_match" in p and len(p["rule_match"]) > 0
        assert "confidence" not in p

    # Verify S/R is strictly backward-only (changing bar 2 doesn't affect bar 0..1 S/R)
    s1, r1 = patterns.rolling_support_resistance(df, window=20)
    df2 = df.copy()
    df2.iloc[2, df2.columns.get_loc("Low")] = 1.0
    df2.iloc[2, df2.columns.get_loc("High")] = 999.0
    s2, r2 = patterns.rolling_support_resistance(df2, window=20)
    assert float(s1.iloc[1]) == float(s2.iloc[1])
    assert float(r1.iloc[1]) == float(r2.iloc[1])
