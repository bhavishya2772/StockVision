"""
train_rf.py -- Leak-Free, Calibrated Random Forest Trainer for StockVision

Upgrades:
  - Per-ticker chronological split with a 5-bar purge gap (PURGE_BARS = 5)
    between train and test sets to prevent 5-bar Triple-Barrier label leakage.
  - Walk-forward cross-validation (TimeSeriesSplit with gap=5).
  - Out-of-sample evaluation on held-out unseen tickers (NFLX, PLTR).
  - Probability calibration via CalibratedClassifierCV(method="sigmoid").
  - Persists full validation metrics, feature standardization stats, and
    model metadata to backend/rf_model.joblib.

Usage:
    python backend/train_rf.py
"""

import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (
    accuracy_score,
    brier_score_loss,
    classification_report,
    confusion_matrix,
    precision_score,
    recall_score,
)
from sklearn.model_selection import TimeSeriesSplit
import joblib

warnings.filterwarnings("ignore", category=FutureWarning)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

TICKERS = ["NVDA", "AAPL", "TSLA", "MSFT", "SPY", "BTC-USD", "GOOGL", "AMZN", "META", "AMD"]
HELD_OUT_TICKERS = ["NFLX", "PLTR"]
FEATURE_NAMES = [
    "rsi_14",
    "ema20_dist",
    "ema50_dist",
    "atr_pct",
    "vol_ratio",
    "body_ratio",
    "upper_wick_ratio",
    "lower_wick_ratio",
]
MODEL_PATH = Path(__file__).resolve().parent / "rf_model.joblib"

# Triple-barrier label parameters
LABEL_LOOKAHEAD = 5
PURGE_BARS = 5            # Must be >= LABEL_LOOKAHEAD to prevent label leakage
TP_ATR_MULT = 2.0
SL_ATR_MULT = 1.5
CALIBRATION_METHOD = "sigmoid"


# ---------------------------------------------------------------------------
# Technical Indicator Helpers (stationary feature engineering)
# ---------------------------------------------------------------------------

def compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta.clip(upper=0.0))
    avg_gain = gain.rolling(window=period, min_periods=1).mean()
    avg_loss = loss.rolling(window=period, min_periods=1).mean()
    rs = avg_gain / avg_loss.clip(lower=1e-9)
    return (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)


def compute_ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    tr1 = df["High"] - df["Low"]
    tr2 = (df["High"] - df["Close"].shift(1)).abs()
    tr3 = (df["Low"] - df["Close"].shift(1)).abs()
    true_range = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    return true_range.rolling(window=period, min_periods=1).mean()


def extract_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute the 8 stationary features for every candle in a DataFrame."""
    close = df["Close"]
    high = df["High"]
    low = df["Low"]
    opn = df["Open"]
    vol = df["Volume"].astype(float)

    rsi_14 = compute_rsi(close, 14)
    ema20 = compute_ema(close, 20)
    ema50 = compute_ema(close, 50)
    atr_14 = compute_atr(df, 14)
    vol_sma_20 = vol.rolling(window=20, min_periods=1).mean()
    rng = (high - low).clip(lower=1e-9)

    features = pd.DataFrame(index=df.index)
    features["rsi_14"] = rsi_14
    features["ema20_dist"] = (close - ema20) / ema20.clip(lower=1e-9)
    features["ema50_dist"] = (close - ema50) / ema50.clip(lower=1e-9)
    features["atr_pct"] = atr_14 / close.clip(lower=1e-9)
    features["vol_ratio"] = vol / vol_sma_20.clip(lower=1.0)
    features["body_ratio"] = (close - opn).abs() / rng
    features["upper_wick_ratio"] = (high - pd.concat([opn, close], axis=1).max(axis=1)) / rng
    features["lower_wick_ratio"] = (pd.concat([opn, close], axis=1).min(axis=1) - low) / rng
    return features


def generate_labels(df: pd.DataFrame, atr_series: pd.Series) -> pd.Series:
    """
    Look ahead up to LABEL_LOOKAHEAD bars from each candle.
    y = 1 if High reaches Close + TP_ATR_MULT * ATR before
            Low drops below Close - SL_ATR_MULT * ATR.
    """
    close = df["Close"].values
    high = df["High"].values
    low = df["Low"].values
    atr = atr_series.values
    n = len(df)
    labels = np.full(n, np.nan)

    for i in range(n - LABEL_LOOKAHEAD):
        c = close[i]
        a = atr[i]
        if np.isnan(c) or np.isnan(a) or a < 1e-9:
            continue

        tp_level = c + TP_ATR_MULT * a
        sl_level = c - SL_ATR_MULT * a

        hit_tp = False
        hit_sl = False
        for j in range(i + 1, min(i + 1 + LABEL_LOOKAHEAD, n)):
            if high[j] >= tp_level:
                hit_tp = True
                break
            if low[j] <= sl_level:
                hit_sl = True
                break

        if hit_tp:
            labels[i] = 1.0
        elif hit_sl:
            labels[i] = 0.0
        else:
            future_close = close[min(i + LABEL_LOOKAHEAD, n - 1)]
            labels[i] = 1.0 if future_close > c else 0.0

    return pd.Series(labels, index=df.index)


def _clean_yfinance_df(data: pd.DataFrame) -> pd.DataFrame:
    if data is None or data.empty:
        return pd.DataFrame()
    df = data.copy()
    if isinstance(df.columns, pd.MultiIndex):
        lvl0 = [str(c).strip().capitalize() for c in df.columns.get_level_values(0)]
        lvl1 = [str(c).strip().capitalize() for c in df.columns.get_level_values(1)]
        if any(c in lvl0 for c in ["Close", "Open", "High"]):
            df.columns = lvl0
        elif any(c in lvl1 for c in ["Close", "Open", "High"]):
            df.columns = lvl1
        else:
            df.columns = lvl0
    else:
        df.columns = [str(c).strip().capitalize() for c in df.columns]

    df = df.rename(columns={"Adj close": "Close", "Adj_close": "Close", "Adjclose": "Close", "Vol": "Volume"})
    for col in ["Open", "High", "Low", "Close", "Volume"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    if "Close" in df.columns:
        df = df.dropna(subset=["Close"])
    return df.ffill().bfill()


def _download_ticker_dataset(ticker: str) -> pd.DataFrame:
    raw = yf.download(ticker, period="5y", interval="1d", progress=False, auto_adjust=True, timeout=15)
    df = _clean_yfinance_df(raw)
    if df.empty or len(df) < 80 or "Close" not in df.columns:
        return pd.DataFrame()

    features = extract_features(df)
    atr_series = compute_atr(df, 14)
    labels = generate_labels(df, atr_series)

    combined = features.copy()
    combined["label"] = labels
    combined["ticker"] = ticker
    return combined.dropna().sort_index()


def fetch_purged_splits():
    """
    Fetch 5y daily data per ticker, apply per-ticker chronological split with a
    strict PURGE_BARS=5 gap between train and test, plus held-out unseen tickers.
    """
    train_frames = []
    test_frames = []
    held_out_frames = []

    print(f"  Fetching {len(TICKERS)} training tickers (purge_bars={PURGE_BARS})...")
    for idx, ticker in enumerate(TICKERS, 1):
        print(f"  [{idx}/{len(TICKERS)}] Downloading {ticker}...", end=" ", flush=True)
        try:
            combined = _download_ticker_dataset(ticker)
            if combined.empty or len(combined) < 80:
                print(f"SKIPPED ({len(combined)} rows)")
                continue

            n = len(combined)
            split_idx = int(n * 0.80)
            train_end = max(1, split_idx - PURGE_BARS)

            df_tr = combined.iloc[:train_end]
            df_te = combined.iloc[split_idx:]
            train_frames.append(df_tr)
            test_frames.append(df_te)
            print(f"OK (train={len(df_tr)}, purged={split_idx - train_end}, test={len(df_te)})")
        except Exception as e:
            print(f"ERROR ({e})")

    print(f"\n  Fetching {len(HELD_OUT_TICKERS)} held-out unseen tickers...")
    for idx, ticker in enumerate(HELD_OUT_TICKERS, 1):
        print(f"  [{idx}/{len(HELD_OUT_TICKERS)}] Downloading {ticker}...", end=" ", flush=True)
        try:
            combined = _download_ticker_dataset(ticker)
            if not combined.empty:
                held_out_frames.append(combined)
                print(f"OK ({len(combined)} OOS samples)")
            else:
                print("SKIPPED")
        except Exception as e:
            print(f"ERROR ({e})")

    if not train_frames or not test_frames:
        print("\n  !! Insufficient training/test data. Aborting.")
        sys.exit(1)

    train_df = pd.concat(train_frames, axis=0).sort_index()
    test_df = pd.concat(test_frames, axis=0).sort_index()
    held_out_df = pd.concat(held_out_frames, axis=0).sort_index() if held_out_frames else pd.DataFrame()
    return train_df, test_df, held_out_df


# ---------------------------------------------------------------------------
# Training, Walk-Forward CV & Calibration Pipeline
# ---------------------------------------------------------------------------

def _make_base_rf() -> RandomForestClassifier:
    return RandomForestClassifier(
        n_estimators=200,
        max_depth=8,
        min_samples_leaf=10,
        random_state=42,
        n_jobs=-1,
    )


def train_model():
    print("=" * 72)
    print("  StockVision Calibrated Random Forest Trainer (Leak-Free + Purged)")
    print("=" * 72)
    print()

    train_df, test_df, held_out_df = fetch_purged_splits()

    X_train = train_df[FEATURE_NAMES].values
    y_train = train_df["label"].values.astype(int)
    X_test = test_df[FEATURE_NAMES].values
    y_test = test_df["label"].values.astype(int)

    print(f"\n  Train samples: {len(X_train)} | Test samples: {len(X_test)}")
    print(f"  Train labels:  {np.bincount(y_train)}")
    print(f"  Test labels:   {np.bincount(y_test)}")

    # 1. Walk-Forward Cross-Validation with TimeSeriesSplit + Purge Gap
    tscv = TimeSeriesSplit(n_splits=3, gap=PURGE_BARS)
    cv_accuracies = []
    print(f"\n  Running Walk-Forward TimeSeriesSplit CV (n_splits=3, gap={PURGE_BARS})...")
    for fold, (tr_idx, val_idx) in enumerate(tscv.split(X_train), 1):
        fold_rf = _make_base_rf()
        fold_rf.fit(X_train[tr_idx], y_train[tr_idx])
        fold_acc = accuracy_score(y_train[val_idx], fold_rf.predict(X_train[val_idx]))
        cv_accuracies.append(float(fold_acc))
        print(f"    Fold {fold}: train={len(tr_idx)}, val={len(val_idx)}, acc={fold_acc:.4f}")

    # 2. Train Calibrated RandomForestClassifier
    print(f"\n  Fitting CalibratedClassifierCV(method='{CALIBRATION_METHOD}', cv=TimeSeriesSplit(3, gap={PURGE_BARS}))...")
    cal_cv = TimeSeriesSplit(n_splits=3, gap=PURGE_BARS)
    calibrated_model = CalibratedClassifierCV(
        estimator=_make_base_rf(),
        method=CALIBRATION_METHOD,
        cv=cal_cv,
    )
    calibrated_model.fit(X_train, y_train)

    # 3. Evaluate on Purged Chronological Test Set
    y_pred_train = calibrated_model.predict(X_train)
    y_pred_test = calibrated_model.predict(X_test)
    y_prob_test = calibrated_model.predict_proba(X_test)[:, 1]

    train_acc = float(accuracy_score(y_train, y_pred_train))
    test_acc = float(accuracy_score(y_test, y_pred_test))
    brier = float(brier_score_loss(y_test, y_prob_test))
    prec = float(precision_score(y_test, y_pred_test, zero_division=0))
    rec = float(recall_score(y_test, y_pred_test, zero_division=0))
    cm = confusion_matrix(y_test, y_pred_test).tolist()

    print(f"\n  Train Accuracy: {train_acc:.4f}")
    print(f"  Test Accuracy:  {test_acc:.4f}")
    print(f"  Brier Score:    {brier:.4f}")
    print(f"  Precision:      {prec:.4f} | Recall: {rec:.4f}")
    print(f"  Confusion Matrix: {cm}")
    print("\n  Classification Report (Purged Test Set):")
    for line in classification_report(
        y_test, y_pred_test, target_names=["Stop-Loss Hit (0)", "Take-Profit Hit (1)"], zero_division=0
    ).split("\n"):
        print(f"  {line}")

    # 4. Out-of-Sample Evaluation on Held-Out Unseen Tickers
    held_out_acc = None
    held_out_brier = None
    if not held_out_df.empty:
        X_oos = held_out_df[FEATURE_NAMES].values
        y_oos = held_out_df["label"].values.astype(int)
        y_oos_pred = calibrated_model.predict(X_oos)
        y_oos_prob = calibrated_model.predict_proba(X_oos)[:, 1]
        held_out_acc = float(accuracy_score(y_oos, y_oos_pred))
        held_out_brier = float(brier_score_loss(y_oos, y_oos_prob))
        print(f"  Held-Out Unseen Tickers ({', '.join(HELD_OUT_TICKERS)}): acc={held_out_acc:.4f}, brier={held_out_brier:.4f}")

    # 5. Extract averaged feature importances from calibrated RF estimators
    imp_list = [c.estimator.feature_importances_ for c in calibrated_model.calibrated_classifiers_]
    importances = np.mean(imp_list, axis=0)
    print("\n  Averaged Feature Importances:")
    for name, imp in sorted(zip(FEATURE_NAMES, importances), key=lambda x: -x[1]):
        print(f"  {name:>20s}: {imp:.4f}")

    # 6. Training feature stats (used for leak-free local z-score attribution)
    feature_means = dict(zip(FEATURE_NAMES, np.mean(X_train, axis=0).tolist()))
    feature_stds = dict(zip(FEATURE_NAMES, np.maximum(np.std(X_train, axis=0), 1e-6).tolist()))

    artifact = {
        "model": calibrated_model,
        "feature_names": FEATURE_NAMES,
        "importances": dict(zip(FEATURE_NAMES, importances.tolist())),
        "feature_means": feature_means,
        "feature_stds": feature_stds,
        "training_date": datetime.now(timezone.utc).isoformat(),
        "ticker_universe": TICKERS,
        "held_out_tickers": HELD_OUT_TICKERS,
        "purge_bars": PURGE_BARS,
        "calibration_method": CALIBRATION_METHOD,
        "train_accuracy": train_acc,
        "test_accuracy": test_acc,
        "brier_score": brier,
        "precision": prec,
        "recall": rec,
        "confusion_matrix": cm,
        "cv_accuracies": cv_accuracies,
        "held_out_accuracy": held_out_acc,
        "held_out_brier": held_out_brier,
        "train_samples": len(X_train),
        "test_samples": len(X_test),
    }
    joblib.dump(artifact, MODEL_PATH)
    print(f"\n  Calibrated model saved to: {MODEL_PATH}")
    print("=" * 72)


if __name__ == "__main__":
    train_model()
