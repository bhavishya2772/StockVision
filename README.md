# StockVision (`alphacandle`) — Quantitative Market Intelligence Terminal

StockVision is a full-stack quantitative market analysis terminal built with **FastAPI**, **scikit-learn**, **Pandas/NumPy/SciPy**, and a pure **HTML5 / Tailwind CSS / Vanilla JavaScript** frontend powered by **TradingView Lightweight Charts (`v4.1.3`)**.

---

## 1. Architecture Overview

- **`backend/main.py`** — FastAPI REST server & static file host:
  - Ingests OHLCV market data via `yfinance` with memory + disk CSV caching (`backend/.cache/`), explicit `data_source` tagging (`"live"`, `"cached"`, `"synthetic"`), ISO-8601 UTC `last_updated` timestamps, and environment-restricted CORS.
  - Enforces a safety rule: if `data_source == "synthetic"`, directional `BUY`/`SELL` signals are suppressed (`"UNAVAILABLE / SYNTHETIC"`).
- **`backend/ml_engine.py`** — Quantitative inference, risk & backtesting engine:
  - Loads calibrated Random Forest artifact (`backend/rf_model.joblib`) for directional probability prediction (`BUY >= 0.58`, `HOLD 0.42–0.58`, `SELL <= 0.42`), refusing directional calls (`INSUFFICIENT DATA`) when `< 60` bars are available.
  - Computes 5-factor `technical_confluence_score` independently from `model_probability`, plus local per-prediction feature contributions (`shap.TreeExplainer` when installed, or standardized z-score heuristic contribution).
  - Evaluates return target feasibility (`scipy.stats.norm.sf`) and runs a non-overlapping, position/trade-based backtester with `t+1` open execution and `10 bps` per-side transaction/slippage costs.
- **`backend/patterns.py`** — Candlestick pattern & rolling S/R scanner:
  - Detects `Hammer`, `Inverted Hammer`, `Bullish Engulfing`, `Bearish Engulfing`, `Doji`, `Morning Star`, and `Evening Star` using strictly backward indexing (`i`, `i-1`, `i-2`), zero-range (`high == low`) and `NaN` guards, and qualitative pattern strength (`"High"`, `"Moderate"`, `"Low"`).
- **`backend/train_rf.py`** — Offline leak-free model trainer:
  - Downloads 5 years of daily OHLCV bars, engineers 8 stationary features, generates 5-bar Triple-Barrier labels, applies per-ticker chronological 80/20 splits with a **5-bar purge gap (`PURGE_BARS = 5`)**, runs `TimeSeriesSplit` walk-forward CV, fits `CalibratedClassifierCV(method="sigmoid")`, evaluates out-of-sample on held-out unseen tickers (`NFLX`, `PLTR`), and persists `backend/rf_model.joblib` with full calibration & validation metadata.
- **`frontend/index.html` & `frontend/app.js`** — 4 dedicated full-page views (`Terminal`, `Watchlist`, `Return Calc`, `Methodology`) with `AbortController` request cancellation, loading spinners, empty-chart states, and cached/synthetic data banners.

---

## 2. Setup & Startup Commands

```bash
# 1. Install Python dependencies
pip install -r backend/requirements.txt

# 2. (Optional) Train / refresh the calibrated Random Forest model
python backend/train_rf.py

# 3. Start the FastAPI server and open http://127.0.0.1:8000
python run.py
```

---

## 3. Environment Variables

Copy `.env.example` to `.env` and adjust as needed:

| Variable | Default | Description |
|---|---|---|
| `ALLOWED_ORIGINS` | `http://localhost:8000,http://127.0.0.1:8000,http://localhost:3000,http://127.0.0.1:3000` | Comma-separated CORS origins. `allow_credentials` is disabled automatically if `*` is used. |
| `CACHE_TTL_SECONDS` | `20.0` | In-memory OHLCV cache TTL in seconds. |
| `YFINANCE_TIMEOUT` | `10.0` | Request timeout (seconds) for upstream `yfinance` downloads. |

---

## 4. API Endpoints

- **`GET /api/health`** — Returns service status, loaded model metadata (`training_date`, `calibration_method`, `brier_score`, `purge_bars`), and memory/disk cache counts.
- **`GET /api/market-data?ticker=NVDA&timeframe=1d&target_return=8&horizon_days=30`** — Returns OHLCV bars, `data_source`, `last_updated`, candlestick patterns, rolling S/R levels, calibrated ML metrics + local feature contributions, and return feasibility evaluation. Returns HTTP `404` for invalid/missing tickers or `502` on upstream failure without cached data.
- **`GET /api/watchlist?tickers=NVDA,AAPL,TSLA,MSFT,SPY,BTC-USD`** — Batch snapshot quotes, ML verdicts, win probabilities, and ATR targets/stops (returns `"N/A"` / `"UNAVAILABLE"` rather than fake prices when unavailable).
- **`GET /api/recommend-returns?target_return=10&horizon_days=30&exclude_ticker=NVDA`** — Scans a curated liquid universe (5-minute TTL cache) and returns the top 4 ranked alternatives.
- **`GET /api/backtest?ticker=NVDA`** — Runs the position-based backtester (`t+1` execution, `10 bps` per-side cost) and returns closed-trade metrics (`total_trades`, `win_rate`, `cumulative_return_pct`, `max_drawdown_pct`, `profit_factor`, `avg_win_pct`, `avg_loss_pct`, `open_position`, `trades`, `equity_curve`).

---

## 5. Validation Methodology & Testing

- **No-Leakage ML Splits:** Per-ticker chronological 80/20 splits with `PURGE_BARS = 5` matching the 5-bar Triple-Barrier lookahead window, `TimeSeriesSplit(n_splits=3, gap=5)` walk-forward CV, sigmoid probability calibration (`CalibratedClassifierCV`), Brier score tracking, and out-of-sample evaluation on unseen tickers (`NFLX`, `PLTR`).
- **Offline `pytest` Suite:** Run all unit tests (zero live `yfinance` network calls) with:
  ```bash
  python -m pytest -v
  ```

---

## 6. Known Limitations

- **Daily Equity & Crypto Scope:** The Random Forest model is trained on 1D daily bars across 10 liquid tickers; intraday intervals (`1m`/`5m`/`1h`) are not modeled.
- **Univariate Market Features:** Features rely solely on OHLCV price/volume derivatives (`rsi_14`, `ema20_dist`, `ema50_dist`, `atr_pct`, `vol_ratio`, `body_ratio`, `upper_wick_ratio`, `lower_wick_ratio`) without macro, fundamental, or order-book data.
- **Upstream Provider Rate Limits:** Free `yfinance` endpoints may occasionally throttle requests; disk/memory caching mitigates transient outages.
- **Local Feature Attribution:** When `shap` is not installed, local explanations fall back to standardized z-score heuristic contributions (`standardized_heuristic_zscore_contribution`) rather than exact TreeSHAP values.

---

## 7. Educational Disclaimer

StockVision is an educational and research platform for quantitative finance and algorithmic simulation. All probabilities, backtest simulations, and return feasibility estimates represent statistical inferences on historical data and **do not constitute financial or investment advice**. Past performance is not indicative of future results.
