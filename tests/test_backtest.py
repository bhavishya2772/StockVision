import numpy as np
import pandas as pd

import ml_engine


def _make_single_trade_df() -> pd.DataFrame:
    """
    Construct a deterministic series with realistic bar ranges (ATR ~ 4.0):
      - Bars 0..24: oscillating around 100
      - Bar 25: single sharp dip to 90 -> RSI < 34 triggers LONG entry at bar 26 open
      - Bars 26..30: held for 5 days (gradual recovery above SL and below TP)
      - Bar 31: rally to 105 hits Take-Profit -> closes 1 trade
      - Bars 32..40: flat around 105 (no new entry)
    """
    closes = (
        [100.0 + (i % 2) * 1.5 for i in range(25)]
        + [90.0]                        # bar 25: oversold signal
        + [91.0, 92.0, 93.0, 94.0, 95.0]  # bars 26..30: 5 bars held
        + [105.0]                       # bar 31: TP hit
        + [105.0] * 10
    )
    n = len(closes)
    dates = pd.date_range("2025-01-01", periods=n, freq="B")
    opens = [closes[0]] + [closes[i - 1] for i in range(1, n)]
    highs = [max(opens[i], closes[i]) + 1.5 for i in range(n)]
    lows = [min(opens[i], closes[i]) - 1.5 for i in range(n)]
    return pd.DataFrame(
        {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": [1_000_000] * n},
        index=dates,
    )


def test_five_day_hold_counts_as_one_trade():
    df = _make_single_trade_df()
    bt = ml_engine.generate_backtest(df, cost_bps_per_side=10.0)
    assert bt["total_trades"] == 1
    assert len(bt["trades"]) == 1
    trade = bt["trades"][0]
    assert trade["direction"] == "LONG"
    assert trade["exit_date"] > trade["entry_date"]
    assert bt["win_rate"] == 100.0
    assert bt["open_position"] is None


def test_transaction_costs_reduce_returns():
    df = _make_single_trade_df()
    bt_zero_cost = ml_engine.generate_backtest(df, cost_bps_per_side=0.0)
    bt_with_cost = ml_engine.generate_backtest(df, cost_bps_per_side=10.0)
    assert bt_with_cost["cumulative_return_pct"] < bt_zero_cost["cumulative_return_pct"]


def test_open_position_at_end_excluded_from_closed_trades():
    # Sharp dip on bar 28 triggers entry at bar 29 open; bars 29..31 stay open (len >= 30)
    closes = [100.0 + (i % 2) * 1.5 for i in range(28)] + [90.0, 91.0, 91.5, 92.0]
    n = len(closes)
    dates = pd.date_range("2025-02-01", periods=n, freq="B")
    opens = [closes[0]] + [closes[i - 1] for i in range(1, n)]
    highs = [max(opens[i], closes[i]) + 1.5 for i in range(n)]
    lows = [min(opens[i], closes[i]) - 1.5 for i in range(n)]
    df = pd.DataFrame(
        {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": [1_000_000] * n},
        index=dates,
    )
    bt = ml_engine.generate_backtest(df, cost_bps_per_side=10.0)
    assert bt["total_trades"] == 0
    assert bt["win_rate"] == 0.0
    assert bt["open_position"] is not None
    assert bt["open_position"]["direction"] == "LONG"


def test_backtest_metrics_bounds_and_profit_factor():
    np.random.seed(7)
    n = 200
    prices = 100.0 * np.exp(np.cumsum(np.random.normal(0.0005, 0.02, n)))
    df = pd.DataFrame(
        {
            "Open": prices * (1.0 + np.random.normal(0.0, 0.002, n)),
            "High": prices * 1.015,
            "Low": prices * 0.985,
            "Close": prices,
            "Volume": np.full(n, 2_000_000),
        },
        index=pd.date_range("2024-01-01", periods=n, freq="B"),
    )
    bt = ml_engine.generate_backtest(df)
    assert bt["max_drawdown_pct"] <= 0.0
    assert bt["profit_factor"] >= 0.0
    assert 0.0 <= bt["win_rate"] <= 100.0
    assert len(bt["equity_curve"]) > 0
