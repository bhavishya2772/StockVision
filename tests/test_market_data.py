import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main


def _make_sample_df(rows: int = 80, start_price: float = 100.0) -> pd.DataFrame:
    dates = pd.date_range("2025-01-01", periods=rows, freq="B")
    close = np.linspace(start_price, start_price * 1.15, rows)
    return pd.DataFrame(
        {
            "Open": close * 0.995,
            "High": close * 1.01,
            "Low": close * 0.99,
            "Close": close,
            "Volume": np.full(rows, 1_500_000),
        },
        index=dates,
    )


def test_clean_yfinance_dataframe_multiindex_and_nan():
    dates = pd.date_range("2025-01-01", periods=5, freq="B")
    cols = pd.MultiIndex.from_tuples([
        ("Close", "NVDA"),
        ("Open", "NVDA"),
        ("High", "NVDA"),
        ("Low", "NVDA"),
        ("Volume", "NVDA"),
    ])
    raw = pd.DataFrame(
        [
            [100.0, 99.0, 101.0, 98.0, 1000],
            [np.nan, 100.0, 102.0, 99.0, 1200],
            [102.0, 101.0, 103.0, 100.0, 1100],
            [103.0, 102.0, 104.0, 101.0, 1300],
            [104.0, 103.0, 105.0, 102.0, 1400],
        ],
        index=dates,
        columns=cols,
    )
    cleaned = main._clean_yfinance_dataframe(raw)
    assert list(cleaned.columns) == ["Close", "Open", "High", "Low", "Volume"]
    assert len(cleaned) == 4  # NaN Close row dropped
    assert cleaned["Close"].isna().sum() == 0


def test_serialize_ohlcv_enforces_bounds_and_sorting():
    dates = pd.to_datetime(["2025-01-03", "2025-01-01", "2025-01-02"])
    df = pd.DataFrame(
        {
            "Open": [10.0, 10.0, 10.0],
            "High": [9.0, 11.0, 12.0],   # bar 0 has corrupted High < Open
            "Low": [12.0, 9.0, 9.5],     # bar 0 has corrupted Low > Open
            "Close": [11.0, 10.5, 10.2],
            "Volume": [100, 200, 300],
        },
        index=dates,
    )
    records = main._serialize_ohlcv(df)
    assert [r["time"] for r in records] == ["2025-01-01", "2025-01-02", "2025-01-03"]
    for r in records:
        assert r["high"] >= max(r["open"], r["close"])
        assert r["low"] <= min(r["open"], r["close"])


def test_data_source_tagging_live_and_cached(monkeypatch, tmp_path):
    main._CACHE.clear()
    monkeypatch.setattr(main, "CACHE_DIR", tmp_path)
    sample = _make_sample_df(80)

    calls = {"n": 0}

    def fake_download(*args, **kwargs):
        calls["n"] += 1
        return sample.copy()

    monkeypatch.setattr(main.yf, "download", fake_download)

    df1, src1, ts1 = main._fetch_ohlcv_with_meta("TESTLIVE", "1d", ttl=60.0)
    assert src1 == "live"
    assert len(df1) == 80
    assert "T" in ts1

    # Second call within TTL hits in-memory cache
    df2, src2, _ = main._fetch_ohlcv_with_meta("TESTLIVE", "1d", ttl=60.0)
    assert src2 == "cached"
    assert calls["n"] == 1

    # Simulate yfinance outage after memory cache cleared -> falls back to disk cache
    main._CACHE.clear()
    monkeypatch.setattr(main.yf, "download", lambda *a, **kw: pd.DataFrame())
    df3, src3, _ = main._fetch_ohlcv_with_meta("TESTLIVE", "1d", ttl=60.0)
    assert src3 == "cached"
    assert len(df3) == 80


def test_synthetic_data_suppresses_buy_sell():
    res = main._apply_synthetic_safety({"verdict": "BUY", "win_probability": 78.5}, "synthetic")
    assert res["verdict"] == "UNAVAILABLE / SYNTHETIC"
    assert res["win_probability"] == 50.0
    assert res["is_simulated"] is True


def test_invalid_ticker_returns_404_and_watchlist_na(monkeypatch, tmp_path):
    main._CACHE.clear()
    monkeypatch.setattr(main, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(main.yf, "download", lambda *a, **kw: pd.DataFrame())

    client = TestClient(main.app)
    resp = client.get("/api/market-data?ticker=INVALIDZZZ999&timeframe=1d")
    assert resp.status_code == 404

    wl_resp = client.get("/api/watchlist?tickers=INVALIDZZZ999")
    assert wl_resp.status_code == 200
    row = wl_resp.json()["watchlist"][0]
    assert row["price"] == "N/A"
    assert row["verdict"] == "UNAVAILABLE"
    assert row["data_source"] == "unavailable"


def test_health_endpoint():
    client = TestClient(main.app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "cache_stats" in body
    assert "model_loaded" in body
