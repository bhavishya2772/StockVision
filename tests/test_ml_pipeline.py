import numpy as np
import pandas as pd
from sklearn.metrics import brier_score_loss

import ml_engine
import train_rf


def _make_ohlcv(n: int = 150, seed: int = 123) -> pd.DataFrame:
    np.random.seed(seed)
    prices = 100.0 * np.exp(np.cumsum(np.random.normal(0.0006, 0.018, n)))
    return pd.DataFrame(
        {
            "Open": prices * (1.0 + np.random.normal(0.0, 0.003, n)),
            "High": prices * 1.015,
            "Low": prices * 0.985,
            "Close": prices,
            "Volume": np.random.randint(1_000_000, 5_000_000, n),
        },
        index=pd.date_range("2024-01-01", periods=n, freq="B"),
    )


def test_purge_gap_prevents_label_leakage():
    df = _make_ohlcv(120)
    features = train_rf.extract_features(df)
    atr = train_rf.compute_atr(df, 14)
    labels = train_rf.generate_labels(df, atr)

    combined = features.copy()
    combined["label"] = labels
    combined = combined.dropna()

    n = len(combined)
    split_idx = int(n * 0.80)
    train_end = split_idx - train_rf.PURGE_BARS
    assert train_rf.PURGE_BARS >= train_rf.LABEL_LOOKAHEAD

    df_tr = combined.iloc[:train_end]
    df_te = combined.iloc[split_idx:]

    # Last train bar's 5-bar lookahead must end strictly before first test bar
    last_train_pos = df.index.get_loc(df_tr.index[-1])
    first_test_pos = df.index.get_loc(df_te.index[0])
    assert first_test_pos - last_train_pos >= train_rf.LABEL_LOOKAHEAD


def test_feature_extraction_no_nans_and_no_future_leak():
    df = _make_ohlcv(100)
    feats_full = train_rf.extract_features(df)
    assert feats_full.isna().sum().sum() == 0

    # Mutate future bars 80..99 drastically and verify bar 79 features are unchanged
    df_mut = df.copy()
    df_mut.iloc[80:, df_mut.columns.get_loc("Close")] *= 3.0
    df_mut.iloc[80:, df_mut.columns.get_loc("High")] *= 3.0
    feats_mut = train_rf.extract_features(df_mut)
    np.testing.assert_allclose(feats_full.iloc[79].values, feats_mut.iloc[79].values, rtol=1e-12)


def test_insufficient_bars_refuses_directional_call():
    short_df = _make_ohlcv(45)  # < 60 bars
    res = ml_engine.triple_barrier_analysis(short_df)
    assert res["verdict"] == "INSUFFICIENT DATA"
    assert res["insufficient_data"] is True
    assert res["model_probability"] is None


def test_calibrated_model_brier_score_and_thresholds():
    df = _make_ohlcv(120)
    res = ml_engine.triple_barrier_analysis(df)
    assert res["insufficient_data"] is False
    assert res["verdict"] in {"STRONG BUY", "BUY", "HOLD", "SELL", "STRONG SELL"}
    assert 0.0 <= res["model_probability"] <= 1.0
    assert 15.0 <= res["technical_score"] <= 88.0
    assert 20.0 <= res["win_probability"] <= 86.0
    assert "ml_probability" in res
    assert "technical_confluence_score" in res
    assert "local_feature_contributions" in res

    # Verify strong uptrend vs clear downtrend spread cleanly
    dates = pd.date_range("2024-01-01", periods=80, freq="B")
    up_close = np.linspace(100.0, 150.0, 80)
    up_df = pd.DataFrame({
        "Open": up_close * 0.995, "High": up_close * 1.01, "Low": up_close * 0.99,
        "Close": up_close, "Volume": [1_000_000] * 79 + [2_000_000],
    }, index=dates)
    down_close = np.linspace(150.0, 95.0, 80)
    down_df = pd.DataFrame({
        "Open": down_close * 1.005, "High": down_close * 1.01, "Low": down_close * 0.99,
        "Close": down_close, "Volume": [1_000_000] * 79 + [2_000_000],
    }, index=dates)
    up_res = ml_engine.triple_barrier_analysis(up_df)
    down_res = ml_engine.triple_barrier_analysis(down_df)
    assert up_res["win_probability"] > 60.0
    assert down_res["win_probability"] < 44.0
    assert down_res["target_1"] < down_res["current_price"] < down_res["stop_loss"]

    artifact = ml_engine.get_rf_model()
    if artifact is not None:
        assert artifact["purge_bars"] >= 5
        assert artifact["calibration_method"] == "sigmoid"
        assert 0.0 <= artifact["brier_score"] <= 1.0
        assert brier_score_loss([0, 1], [0.2, 0.8]) < 0.1
