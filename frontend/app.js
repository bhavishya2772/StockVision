/* ═══════════════════════════════════════════════════════════════════════════
   StockVision Terminal — High-Performance Controller
   Zero Emojis • Safe DOM Queries • Fault-Tolerant Pipeline
   ═══════════════════════════════════════════════════════════════════════════ */

(function () {
  "use strict";

  // Prevent duplicate execution
  if (window.__stockvision_loaded) return;
  window.__stockvision_loaded = true;

  // ─── Dynamic API Base URL ───
  const API_BASE = window.API_BASE_URL || "";

  const DEFAULT_WATCHLIST = ["NVDA", "AAPL", "TSLA", "MSFT", "SPY", "BTC-USD"];

  function loadSavedWatchlist() {
    try {
      const raw = localStorage.getItem("stockvision_watchlist");
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed) && parsed.length > 0) return parsed;
      }
    } catch (e) {}
    return [...DEFAULT_WATCHLIST];
  }

  function saveWatchlist(list) {
    try {
      localStorage.setItem("stockvision_watchlist", JSON.stringify(list));
    } catch (e) {}
  }

  // ─── Application State ───
  const state = {
    currentTicker: "NVDA",
    currentTimeframe: "1d",
    activeTab: "terminal",
    calcEvaluatedTicker: "NVDA",
    watchlistTickers: loadSavedWatchlist(),
    chartInstance: null,
    candleSeries: null,
    volumeSeries: null,
    ema20Series: null,
    ema50Series: null,
    supportLine: null,
    resistanceLine: null,
    indicatorVisibility: {
      ema20: true,
      ema50: true,
      support: true,
      resistance: true,
    },
    backtestChart: null,
    backtestSeries: null,
    pollTimer: null,
    countdownTimer: null,
    pollInterval: 15000,
    secondsSinceUpdate: 0,
    remainingSeconds: 15,
    isLoading: false,
    requestId: 0,
    activeController: null,
  };

  // Expose state globally for inspection and inline access
  window.state = state;

  // ─── Safe DOM Helpers ───
  const setElText = (id, text) => {
    const el = document.getElementById(id);
    if (el) el.innerText = (text !== undefined && text !== null) ? text : "—";
  };

  const setElHtml = (id, html) => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = html;
  };

  const formatPrice = (val) => {
    if (val === undefined || val === null || isNaN(val)) return "0.00";
    return Number(val).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  };

  const formatVolume = (vol) => {
    if (!vol || isNaN(vol)) return "—";
    const v = Number(vol);
    if (v >= 1e9) return (v / 1e9).toFixed(2) + "B";
    if (v >= 1e6) return (v / 1e6).toFixed(2) + "M";
    if (v >= 1e3) return (v / 1e3).toFixed(1) + "K";
    return v.toLocaleString();
  };

  const escapeHtml = (str) => {
    if (!str) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  };

  const normalizeTicker = (sym) => {
    if (!sym) return "NVDA";
    const s = String(sym).trim().toUpperCase();
    if (s === "BTC") return "BTC-USD";
    return s;
  };

  const normalizeTimeframe = (tf) => {
    if (!tf) return "1d";
    const s = String(tf).trim().toLowerCase();
    if (s === "1w" || s === "1wk") return "1wk";
    if (s === "1m" || s === "1mo") return "1mo";
    return "1d";
  };

  // ═══════════════════════════════════════════════════════════════════════════
  // 1. CHART INITIALIZATION (CALLED ONCE)
  // ═══════════════════════════════════════════════════════════════════════════

  function initChart() {
    if (state.chartInstance) return; // Prevent double creation

    const container = document.getElementById("chart-container");
    if (!container) return;

    if (typeof LightweightCharts === "undefined") {
      console.warn("LightweightCharts library is not loaded on window.");
      return;
    }

    try {
      state.chartInstance = LightweightCharts.createChart(container, {
        width: container.clientWidth || 800,
        height: container.clientHeight || 430,
        layout: {
          background: { type: "solid", color: "#0c101a" },
          textColor: "#94a3b8",
          fontSize: 11,
          fontFamily: "'JetBrains Mono', monospace",
        },
        grid: {
          vertLines: { color: "rgba(28, 35, 51, 0.45)" },
          horzLines: { color: "rgba(28, 35, 51, 0.45)" },
        },
        crosshair: {
          mode: LightweightCharts.CrosshairMode.Normal,
          vertLine: { color: "rgba(6, 182, 212, 0.45)", labelBackgroundColor: "#161c2b" },
          horzLine: { color: "rgba(6, 182, 212, 0.45)", labelBackgroundColor: "#161c2b" },
        },
        rightPriceScale: {
          borderColor: "#1c2333",
          scaleMargins: { top: 0.08, bottom: 0.22 },
        },
        timeScale: {
          borderColor: "#1c2333",
          timeVisible: true,
          secondsVisible: false,
        },
        handleScroll: { vertTouchDrag: false },
      });

      // Candlestick Series
      state.candleSeries = state.chartInstance.addCandlestickSeries({
        upColor: "#10b981",
        downColor: "#f43f5e",
        borderUpColor: "#10b981",
        borderDownColor: "#f43f5e",
        wickUpColor: "#10b981",
        wickDownColor: "#f43f5e",
      });

      // Volume Histogram Series
      state.volumeSeries = state.chartInstance.addHistogramSeries({
        color: "rgba(6, 182, 212, 0.2)",
        priceFormat: { type: "volume" },
        priceScaleId: "",
      });

      try {
        if (state.volumeSeries && state.volumeSeries.priceScale) {
          state.volumeSeries.priceScale().applyOptions({
            scaleMargins: { top: 0.82, bottom: 0 },
          });
        }
      } catch (scaleErr) {
        // Fallback for standalone overlay
      }

      // EMA Overlays
      state.ema20Series = state.chartInstance.addLineSeries({
        color: "#38bdf8",
        lineWidth: 1.5,
        title: "EMA 20",
        priceScaleId: "right",
      });

      state.ema50Series = state.chartInstance.addLineSeries({
        color: "#f59e0b",
        lineWidth: 1.5,
        title: "EMA 50",
        priceScaleId: "right",
      });

      // Responsive Resize Observer
      const ro = new ResizeObserver(() => {
        if (state.chartInstance && container && container.clientWidth > 0) {
          state.chartInstance.applyOptions({
            width: container.clientWidth,
            height: container.clientHeight,
          });
        }
      });
      ro.observe(container);
    } catch (e) {
      console.error("Error creating LightweightCharts instance:", e);
    }
  }

  // ═══════════════════════════════════════════════════════════════════════════
  // 2. ROBUST DYNAMIC EVENT LISTENERS (FORGIVING SELECTORS)
  // ═══════════════════════════════════════════════════════════════════════════

  function setupWatchlistListeners() {
    const knownTickers = ["NVDA", "AAPL", "TSLA", "MSFT", "SPY", "BTC", "BTC-USD"];
    const allButtons = document.querySelectorAll("button");

    allButtons.forEach((btn) => {
      const text = btn.textContent.trim().toUpperCase();
      const tickerAttr = btn.getAttribute("data-ticker");
      const ticker = tickerAttr || (knownTickers.includes(text) ? text : null);

      if (ticker) {
        btn.style.cursor = "pointer";
        btn.addEventListener("click", (e) => {
          e.preventDefault();
          e.__stockvision_handled = true;

          const cleanTicker = normalizeTicker(ticker);
          state.currentTicker = cleanTicker;
          updateActiveTickerPills(cleanTicker);
          loadTicker(cleanTicker, state.currentTimeframe);
        });
      }
    });
  }

  function setupTimeframeListeners() {
    const knownTfs = ["1D", "1W", "1M", "1WK", "1MO"];
    const allButtons = document.querySelectorAll("button, .tf-btn, [data-tf]");

    allButtons.forEach((btn) => {
      const text = btn.textContent.trim().toUpperCase();
      const tfAttr = btn.getAttribute("data-tf");
      const isTf = tfAttr !== null || knownTfs.includes(text) || btn.classList.contains("tf-btn");

      if (isTf) {
        btn.style.cursor = "pointer";
        btn.addEventListener("click", (e) => {
          e.preventDefault();
          e.__stockvision_handled = true;

          const rawTf = tfAttr || text;
          const cleanTf = normalizeTimeframe(rawTf);
          setTimeframe(cleanTf);
        });
      }
    });
  }

  function setupSearchListeners() {
    const searchForm = document.getElementById("search-form");
    const searchInput = document.getElementById("search-input");

    const executeSearch = () => {
      if (!searchInput) return;
      const raw = searchInput.value.trim();
      if (!raw) return;
      const cleanTicker = normalizeTicker(raw);
      searchInput.value = "";
      state.currentTicker = cleanTicker;
      updateActiveTickerPills(cleanTicker);
      loadTicker(cleanTicker, state.currentTimeframe);
    };

    if (searchForm) {
      searchForm.addEventListener("submit", (e) => {
        e.preventDefault();
        e.__stockvision_handled = true;
        executeSearch();
      });
    }

    if (searchInput) {
      searchInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          e.__stockvision_handled = true;
          executeSearch();
        }
      });
    }
  }

  function setupNavTabListeners() {
    const knownViews = ["TERMINAL", "WATCHLIST", "RETURN CALC", "METHODOLOGY"];
    const allButtons = document.querySelectorAll("button, .nav-tab, [data-view]");

    allButtons.forEach((btn) => {
      const text = btn.textContent.trim().toUpperCase();
      const viewAttr = btn.getAttribute("data-view");
      const isTab = viewAttr !== null || knownViews.includes(text) || btn.classList.contains("nav-tab");

      if (isTab) {
        btn.style.cursor = "pointer";
        btn.addEventListener("click", (e) => {
          e.preventDefault();
          e.__stockvision_handled = true;

          let cleanView = (viewAttr || text).toLowerCase().trim();
          if (cleanView === "return calc" || cleanView === "returncalc") cleanView = "calc";
          if (["terminal", "watchlist", "calc", "methodology"].includes(cleanView)) {
            switchView(cleanView);
          }
        });
      }
    });
  }

  function setupIndicatorListeners() {
    const toggles = document.querySelectorAll(".indicator-toggle, [data-indicator]");

    toggles.forEach((btn) => {
      btn.style.cursor = "pointer";
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        e.__stockvision_handled = true;

        const ind = btn.getAttribute("data-indicator");
        if (!ind) return;

        const isActive = btn.classList.contains("active");
        const nextActive = !isActive;
        btn.classList.toggle("active", nextActive);

        if (nextActive) {
          btn.className = "indicator-toggle active flex items-center gap-1.5 px-2 py-1 text-[11px] font-medium rounded bg-darkCard text-slate-300 border border-slate-700";
        } else {
          btn.className = "indicator-toggle flex items-center gap-1.5 px-2 py-1 text-[11px] font-medium rounded bg-darkSurface text-slate-500 border border-darkBorder";
        }

        state.indicatorVisibility[ind] = nextActive;
        applyIndicatorVisibility();
      });
    });
  }

  function setupSyncListeners() {
    const syncButtons = document.querySelectorAll(".sync-pill, [data-interval]");

    syncButtons.forEach((btn) => {
      btn.style.cursor = "pointer";
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        e.__stockvision_handled = true;

        syncButtons.forEach((b) => {
          b.className = "sync-pill px-2 py-0.5 text-[10px] font-mono font-medium rounded text-slate-400 hover:text-slate-200";
          b.classList.remove("active");
        });

        btn.className = "sync-pill active px-2 py-0.5 text-[10px] font-mono font-semibold rounded text-cyanAccent bg-darkElevated";
        btn.classList.add("active");

        const val = parseInt(btn.getAttribute("data-interval"), 10);
        setPollInterval(isNaN(val) ? 15000 : val);
      });
    });
  }

  function setupRefreshListeners() {
    const refreshBtn = document.getElementById("manual-refresh-btn");
    if (refreshBtn) {
      refreshBtn.style.cursor = "pointer";
      refreshBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.__stockvision_handled = true;

        const svg = refreshBtn.querySelector("svg");
        if (svg) svg.classList.add("animate-spin-fast");
        setTimeout(() => {
          if (svg) svg.classList.remove("animate-spin-fast");
        }, 700);

        if (state.activeTab === "terminal") {
          loadTicker(state.currentTicker, state.currentTimeframe);
        } else if (state.activeTab === "watchlist") {
          fetchWatchlist();
        } else if (state.activeTab === "calc") {
          evaluateReturnCalc();
        }
        resetCountdown();
      });
    }

    const wlBtn = document.getElementById("refresh-watchlist-btn");
    if (wlBtn) {
      wlBtn.style.cursor = "pointer";
      wlBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.__stockvision_handled = true;
        fetchWatchlist();
      });
    }

    const addInput = document.getElementById("watchlist-add-input");
    const addBtn = document.getElementById("watchlist-add-btn");
    const addWatchlistSymbol = () => {
      if (!addInput) return;
      const raw = addInput.value.trim();
      if (!raw) return;
      const clean = normalizeTicker(raw);
      addInput.value = "";
      if (!state.watchlistTickers.includes(clean)) {
        state.watchlistTickers.push(clean);
        saveWatchlist(state.watchlistTickers);
      }
      fetchWatchlist();
    };

    if (addBtn) {
      addBtn.style.cursor = "pointer";
      addBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.__stockvision_handled = true;
        addWatchlistSymbol();
      });
    }

    if (addInput) {
      addInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          e.__stockvision_handled = true;
          addWatchlistSymbol();
        }
      });
    }
  }

  // Global Document Delegation Catch-All (Guarantees every click triggers action)
  function setupGlobalDelegation() {
    document.addEventListener("click", (e) => {
      if (e.__stockvision_handled) return;

      const btn = e.target.closest("button");
      if (!btn) return;

      const text = btn.textContent.trim().toUpperCase();
      const knownTickers = ["NVDA", "AAPL", "TSLA", "MSFT", "SPY", "BTC", "BTC-USD"];
      const tickerAttr = btn.getAttribute("data-ticker");

      // 1. Ticker Pill Click (only in terminal subbar / watchlist pills)
      if (tickerAttr || knownTickers.includes(text) || btn.classList.contains("ticker-pill")) {
        e.preventDefault();
        const sym = tickerAttr || (knownTickers.includes(text) ? text : null);
        if (sym) {
          const cleanTicker = normalizeTicker(sym);
          state.currentTicker = cleanTicker;
          updateActiveTickerPills(cleanTicker);
          loadTicker(cleanTicker, state.currentTimeframe);
          return;
        }
      }

      // 2. Timeframe Pill Click
      const tfAttr = btn.getAttribute("data-tf");
      const knownTfs = ["1D", "1W", "1M", "1WK", "1MO"];
      if (tfAttr || knownTfs.includes(text) || btn.classList.contains("tf-btn")) {
        e.preventDefault();
        const rawTf = tfAttr || text;
        const cleanTf = normalizeTimeframe(rawTf);
        setTimeframe(cleanTf);
        return;
      }

      // 3. Navigation Tab Click
      const viewAttr = btn.getAttribute("data-view");
      const knownViews = ["TERMINAL", "WATCHLIST", "RETURN CALC", "METHODOLOGY"];
      if (viewAttr || knownViews.includes(text) || btn.classList.contains("nav-tab")) {
        e.preventDefault();
        let cleanView = (viewAttr || text).toLowerCase().trim();
        if (cleanView === "return calc" || cleanView === "returncalc") cleanView = "calc";
        if (["terminal", "watchlist", "calc", "methodology"].includes(cleanView)) {
          switchView(cleanView);
          return;
        }
      }
    });
  }

  function setupCalcListeners() {
    const evalBtn = document.getElementById("calc-evaluate-btn");
    const tickerInput = document.getElementById("calc-ticker-input");
    const returnInput = document.getElementById("calc-target-return");
    const horizonSelect = document.getElementById("calc-horizon-select");
    const inspectBtn = document.getElementById("calc-inspect-btn");

    if (evalBtn) {
      evalBtn.style.cursor = "pointer";
      evalBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.__stockvision_handled = true;
        evaluateReturnCalc();
      });
    }

    [tickerInput, returnInput].forEach((inp) => {
      if (inp) {
        inp.addEventListener("keydown", (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            e.__stockvision_handled = true;
            evaluateReturnCalc();
          }
        });
      }
    });

    if (horizonSelect) {
      horizonSelect.addEventListener("change", () => {
        evaluateReturnCalc();
      });
    }

    document.querySelectorAll(".calc-quick-ticker, [data-calc-ticker]").forEach((btn) => {
      btn.style.cursor = "pointer";
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        e.__stockvision_handled = true;
        const sym = btn.getAttribute("data-calc-ticker") || btn.textContent.trim();
        if (tickerInput && sym) {
          tickerInput.value = normalizeTicker(sym);
        }
        evaluateReturnCalc();
      });
    });

    if (inspectBtn) {
      inspectBtn.style.cursor = "pointer";
      inspectBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.__stockvision_handled = true;
        const sym = state.calcEvaluatedTicker || (tickerInput ? normalizeTicker(tickerInput.value) : state.currentTicker);
        switchView("terminal");
        loadTicker(sym, state.currentTimeframe);
      });
    }
  }

  function setupAllListeners() {
    setupWatchlistListeners();
    setupTimeframeListeners();
    setupSearchListeners();
    setupNavTabListeners();
    setupIndicatorListeners();
    setupSyncListeners();
    setupRefreshListeners();
    setupCalcListeners();
    setupGlobalDelegation();
  }

  // ═══════════════════════════════════════════════════════════════════════════
  // 3. UI STATE MUTATORS
  // ═══════════════════════════════════════════════════════════════════════════

  function updateActiveTickerPills(symbol) {
    const cleanSym = normalizeTicker(symbol);
    const knownTickers = ["NVDA", "AAPL", "TSLA", "MSFT", "SPY", "BTC", "BTC-USD"];

    document.querySelectorAll("button").forEach((b) => {
      const tickerAttr = b.getAttribute("data-ticker");
      const text = b.textContent.trim().toUpperCase();
      const isTickerBtn = b.classList.contains("ticker-pill") || b.classList.contains("watchlist-btn") || tickerAttr !== null || knownTickers.includes(text);

      if (!isTickerBtn) return;

      const sym = (tickerAttr || text).toUpperCase();
      const isMatch = (sym === cleanSym) || (cleanSym === "BTC-USD" && (sym === "BTC" || text === "BTC"));

      if (isMatch) {
        b.className = "ticker-pill active px-2.5 py-1 text-xs font-mono font-semibold rounded bg-cyanAccent/10 text-cyanAccent border border-cyanAccent/30 shadow-[0_0_8px_rgba(6,182,212,0.15)]";
        b.classList.add("active", "border-emeraldAccent", "text-emeraldAccent");
      } else {
        b.className = "ticker-pill px-2.5 py-1 text-xs font-mono font-semibold rounded bg-darkCard text-slate-400 hover:text-slate-100 hover:bg-darkElevated border border-darkBorder";
        b.classList.remove("active", "border-emeraldAccent", "text-emeraldAccent");
      }
    });
  }

  function setTimeframe(tf) {
    const cleanTf = normalizeTimeframe(tf);
    state.currentTimeframe = cleanTf;

    document.querySelectorAll(".tf-btn, [data-tf]").forEach((b) => {
      const rawTf = (b.getAttribute("data-tf") || b.textContent.trim()).toLowerCase();
      const normTf = normalizeTimeframe(rawTf);

      if (normTf === cleanTf) {
        b.className = "tf-btn active px-2.5 py-1 text-xs font-mono font-bold rounded bg-cyanAccent text-darkBase";
        b.classList.add("active");
      } else {
        b.className = "tf-btn px-2.5 py-1 text-xs font-mono font-semibold rounded text-slate-400 hover:text-slate-100";
        b.classList.remove("active");
      }
    });

    const displayTf = cleanTf === "1wk" ? "1W" : (cleanTf === "1mo" ? "1M" : "1D");
    setElText("timeframe-badge", displayTf);

    loadTicker(state.currentTicker, cleanTf);
    resetCountdown();
  }

  function switchView(viewName) {
    let cleanView = (viewName || "terminal").toLowerCase().trim();
    if (cleanView === "return calc" || cleanView === "returncalc") cleanView = "calc";
    state.activeTab = cleanView;

    // Update nav tab highlights
    document.querySelectorAll(".nav-tab, [data-view]").forEach((btn) => {
      let v = (btn.getAttribute("data-view") || btn.textContent.trim()).toLowerCase().trim();
      if (v === "return calc" || v === "returncalc") v = "calc";
      if (v === cleanView) {
        btn.className = "nav-tab px-3 py-1.5 text-xs font-semibold rounded-md bg-darkBorder text-white";
      } else {
        btn.className = "nav-tab px-3 py-1.5 text-xs font-medium rounded-md text-slate-400 hover:text-white";
      }
    });

    // Hide all view containers
    ["terminal", "watchlist", "calc", "methodology"].forEach((v) => {
      const el = document.getElementById(`view-${v}`);
      if (el) {
        el.classList.add("hidden");
        if (v === "terminal") el.classList.remove("flex");
      }
    });

    // Show selected view
    const target = document.getElementById(`view-${cleanView}`);
    if (target) {
      target.classList.remove("hidden");
      if (cleanView === "terminal") target.classList.add("flex");
    }

    // Show terminal subbar only on terminal view
    const subbar = document.getElementById("terminal-subbar");
    if (subbar) {
      subbar.style.display = cleanView === "terminal" ? "flex" : "none";
    }

    if (cleanView === "terminal") {
      if (state.chartInstance) {
        setTimeout(() => {
          const c = document.getElementById("chart-container");
          if (c && state.chartInstance && c.clientWidth > 0) {
            if (typeof state.chartInstance.resize === "function") {
              state.chartInstance.resize(c.clientWidth, c.clientHeight);
            } else {
              state.chartInstance.applyOptions({ width: c.clientWidth, height: c.clientHeight });
            }
            state.chartInstance.timeScale().fitContent();
          }
        }, 50);
      }
    } else if (cleanView === "watchlist") {
      fetchWatchlist();
    } else if (cleanView === "calc") {
      evaluateReturnCalc();
    }
  }

  const switchTab = switchView;

  function applyIndicatorVisibility() {
    if (state.ema20Series) {
      state.ema20Series.applyOptions({ visible: state.indicatorVisibility.ema20 });
    }
    if (state.ema50Series) {
      state.ema50Series.applyOptions({ visible: state.indicatorVisibility.ema50 });
    }
    if (state.candleSeries && state.supportLine) {
      if (!state.indicatorVisibility.support) {
        state.candleSeries.removePriceLine(state.supportLine);
        state.supportLine = null;
      }
    }
    if (state.candleSeries && state.resistanceLine) {
      if (!state.indicatorVisibility.resistance) {
        state.candleSeries.removePriceLine(state.resistanceLine);
        state.resistanceLine = null;
      }
    }
  }

  // ═══════════════════════════════════════════════════════════════════════════
  // 4. DATA PIPELINE & FALLBACK ENGINE
  // ═══════════════════════════════════════════════════════════════════════════

  function generateFallbackData(symbol, timeframe) {
    const sym = normalizeTicker(symbol);
    const tf = normalizeTimeframe(timeframe);
    const n = 120;
    const ohlcv = [];
    const seed = (sym.charCodeAt(0) * 17) + sym.length * 31;
    let price = 100 + (seed % 350);

    const today = new Date();
    for (let i = n - 1; i >= 0; i--) {
      const d = new Date(today);
      d.setDate(d.getDate() - i);
      const dateStr = d.toISOString().slice(0, 10);

      const changePct = (Math.sin(i * 0.4 + seed) * 0.02) + 0.001;
      const open = price;
      price = price * (1 + changePct);
      const close = price;
      const spread = price * 0.015;
      const high = Math.max(open, close) + spread * Math.abs(Math.cos(i));
      const low = Math.min(open, close) - spread * Math.abs(Math.sin(i));
      const volume = Math.floor(10000000 + Math.abs(Math.sin(i * 2)) * 30000000);

      ohlcv.push({
        time: dateStr,
        open: Number(open.toFixed(2)),
        high: Number(high.toFixed(2)),
        low: Number(low.toFixed(2)),
        close: Number(close.toFixed(2)),
        volume: volume,
      });
    }

    const currPrice = ohlcv[ohlcv.length - 1].close;
    const prevPrice = ohlcv[ohlcv.length - 2].close;
    const deltaAbs = currPrice - prevPrice;
    const deltaPct = (deltaAbs / prevPrice) * 100;
    const atr = currPrice * 0.025;

    return {
      ticker: sym,
      timeframe: tf,
      current_price: Number(currPrice.toFixed(2)),
      change_abs: Number(deltaAbs.toFixed(2)),
      change_pct: Number(deltaPct.toFixed(2)),
      volume: ohlcv[ohlcv.length - 1].volume,
      ohlcv: ohlcv,
      patterns: [
        { pattern: "Hammer", direction: "bullish", confidence: 78.5, timeframe: tf.toUpperCase(), date: ohlcv[ohlcv.length - 2].time },
        { pattern: "Bullish Engulfing", direction: "bullish", confidence: 84.0, timeframe: tf.toUpperCase(), date: ohlcv[ohlcv.length - 8].time },
      ],
      support_resistance: {
        support: Number((currPrice - 2.5 * atr).toFixed(2)),
        resistance: Number((currPrice + 3.0 * atr).toFixed(2)),
      },
      ml: {
        current_price: Number(currPrice.toFixed(2)),
        win_probability: 68.4,
        verdict: "STRONG BUY",
        target_1: Number((currPrice + 2.0 * atr).toFixed(2)),
        target_2: Number((currPrice + 3.5 * atr).toFixed(2)),
        stop_loss: Number((currPrice - 1.5 * atr).toFixed(2)),
        rrr: 1.33,
        var_95: -2.85,
        rsi: 58.2,
        atr: Number(atr.toFixed(2)),
        macd: { histogram: 0.842 },
        bollinger: { upper: Number((currPrice + 1.8 * atr).toFixed(2)), lower: Number((currPrice - 1.8 * atr).toFixed(2)) },
        trend_score: 0.42,
        factor_breakdown: {
          trend_alignment: { name: "MTF Trend Alignment", weight: 30, score: 75.0 },
          relative_strength: { name: "Relative Strength vs SPY", weight: 20, score: 45.0 },
          mean_reversion: { name: "RSI / Bollinger Reversion", weight: 25, score: 30.0 },
          pattern_quality: { name: "Candlestick Patterns", weight: 15, score: 65.0 },
          volume_surge: { name: "Volume Surge Profile", weight: 10, score: 50.0 },
        },
      },
    };
  }

  function setChartLoading(isLoading) {
    const loader = document.getElementById("chart-loading-overlay");
    if (loader) {
      loader.classList.toggle("hidden", !isLoading);
    }
  }

  function setChartEmpty(show, title, desc) {
    const emptyEl = document.getElementById("chart-empty-state");
    if (!emptyEl) return;
    emptyEl.classList.toggle("hidden", !show);
    if (show) {
      setElText("chart-empty-title", title || "NO MARKET DATA AVAILABLE");
      setElText("chart-empty-desc", desc || "Unable to load OHLCV bars for the requested symbol.");
    }
  }

  function updateDataSourceBanner(source, lastUpdated) {
    const banner = document.getElementById("data-source-banner");
    const textEl = document.getElementById("data-source-banner-text");
    const updatedEl = document.getElementById("data-source-updated");
    if (!banner || !textEl) return;

    if (source === "cached") {
      banner.className = "flex items-center justify-between px-3 py-1.5 rounded-md border text-[11px] font-mono bg-amberAccent/10 border-amberAccent/30 text-amberAccent";
      textEl.innerText = "CACHED DATA: Displaying recent cached market bars";
      if (updatedEl) updatedEl.innerText = lastUpdated ? `Snapshot: ${String(lastUpdated).slice(0, 19).replace("T", " ")} UTC` : "";
    } else if (source === "synthetic") {
      banner.className = "flex items-center justify-between px-3 py-1.5 rounded-md border text-[11px] font-mono bg-roseAccent/10 border-roseAccent/30 text-roseAccent";
      textEl.innerText = "SIMULATED DATA: Live provider unreachable — trading signals disabled";
      if (updatedEl) updatedEl.innerText = lastUpdated ? `${String(lastUpdated).slice(0, 19).replace("T", " ")} UTC` : "";
    } else {
      banner.className = "hidden items-center justify-between px-3 py-1.5 rounded-md border text-[11px] font-mono";
      textEl.innerText = "";
      if (updatedEl) updatedEl.innerText = "";
    }
  }

  async function loadTicker(symbol, timeframe) {
    if (!symbol) return;
    const sym = normalizeTicker(symbol);
    const tf = normalizeTimeframe(timeframe || state.currentTimeframe || "1d");

    // Cancel any in-flight market-data request to prevent stale overwrites
    if (state.activeController) {
      try {
        state.activeController.abort();
      } catch (e) {}
    }
    const controller = new AbortController();
    state.activeController = controller;

    state.currentTicker = sym;
    state.currentTimeframe = tf;
    const currentRequestId = ++state.requestId;

    // Immediately update UI states so user gets instant visual feedback
    updateActiveTickerPills(sym);
    setElText("ticker-label", sym);
    setElText("timeframe-badge", tf === "1wk" ? "1W" : (tf === "1mo" ? "1M" : "1D"));
    setChartEmpty(false);
    setChartLoading(true);

    if (state.activeTab !== "terminal") {
      switchView("terminal");
    }

    try {
      const url = `${API_BASE}/api/market-data?ticker=${encodeURIComponent(sym)}&timeframe=${encodeURIComponent(tf)}`;
      const res = await fetch(url, {
        headers: { "Accept": "application/json" },
        signal: controller.signal,
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || `HTTP ${res.status}`);
      }
      const data = await res.json();

      // Guard against race conditions if user clicked multiple tickers rapidly
      if (currentRequestId === state.requestId) {
        setChartLoading(false);
        renderTerminal(data);
      }
    } catch (err) {
      if (err && err.name === "AbortError") {
        return; // Superseded by newer request
      }
      console.warn(`Live fetch failed for ${sym}:`, err);
      if (currentRequestId === state.requestId) {
        setChartLoading(false);
        setChartEmpty(true, `UNABLE TO LOAD ${sym}`, err.message || "Ticker not found or upstream provider unavailable.");
        updateDataSourceBanner("synthetic", new Date().toISOString());
      }
    }

    state.secondsSinceUpdate = 0;
    updateCounterDisplay();
    resetCountdown();
  }

  // Globally accessible bindings
  window.loadTicker = loadTicker;
  window.selectTicker = loadTicker;
  window.switchView = switchView;
  window.switchTab = switchView;
  window.setTimeframe = setTimeframe;

  // ═══════════════════════════════════════════════════════════════════════════
  // 5. TERMINAL VIEW RENDERERS
  // ═══════════════════════════════════════════════════════════════════════════

  function renderTerminal(data) {
    if (!data) return;

    updateDataSourceBanner(data.data_source || "live", data.last_updated);

    // 1. Price Banner
    setElText("ticker-label", data.ticker || state.currentTicker);
    setElText("current-price", `$${formatPrice(data.current_price)}`);
    setElText("volume-stat", `Vol: ${formatVolume(data.volume)}`);

    const priceChg = document.getElementById("price-change");
    if (priceChg) {
      const isPos = (data.change_abs || 0) >= 0;
      const sign = isPos ? "+" : "";
      priceChg.innerText = `${sign}${(data.change_abs || 0).toFixed(2)} (${sign}${(data.change_pct || 0).toFixed(2)}%)`;
      priceChg.className = isPos
        ? "font-mono text-xs font-bold px-2 py-0.5 rounded bg-emeraldAccent/15 text-emeraldAccent border border-emeraldAccent/25"
        : "font-mono text-xs font-bold px-2 py-0.5 rounded bg-roseAccent/15 text-roseAccent border border-roseAccent/25";
    }

    // 2. Chart Rendering
    const ohlcv = data.ohlcv || [];
    if (!ohlcv.length) {
      setChartEmpty(true, "EMPTY OHLCV SERIES", `No price bars returned for ${data.ticker || state.currentTicker}.`);
    } else {
      setChartEmpty(false);
      renderChartData(ohlcv, data.support_resistance);
    }

    // 3. Patterns Feed
    renderPatterns(data.patterns || []);

    // 4. ML Confluence Sidebar (Cards 1, 2, 3)
    if (data.ml) {
      renderMLMetrics(data.ml, data.support_resistance);
    }
  }

  // ═══════════════════════════════════════════════════════════════════════════
  // 5B. RETURN CALC PAGE CONTROLLER
  // ═══════════════════════════════════════════════════════════════════════════

  async function evaluateReturnCalc() {
    const tickerInput = document.getElementById("calc-ticker-input");
    const returnInput = document.getElementById("calc-target-return");
    const horizonSelect = document.getElementById("calc-horizon-select");

    const sym = normalizeTicker(tickerInput ? tickerInput.value : state.currentTicker);
    if (tickerInput) tickerInput.value = sym;
    state.calcEvaluatedTicker = sym;

    let targetReturn = 10.0;
    if (returnInput && returnInput.value !== "") {
      const parsed = parseFloat(returnInput.value);
      if (!isNaN(parsed)) targetReturn = parsed;
    }

    let horizonDays = 30;
    if (horizonSelect && horizonSelect.value) {
      const parsedH = parseInt(horizonSelect.value, 10);
      if (!isNaN(parsedH) && parsedH > 0) horizonDays = parsedH;
    }

    setElText("calc-res-ticker", sym);
    setElText("calc-res-status", "EVALUATING");

    const recBody = document.getElementById("calc-recommendations-body");
    if (recBody) {
      recBody.innerHTML = `
        <tr>
          <td colspan="7" class="py-8 text-center font-mono text-xs text-slate-400">
            Scanning liquid universe for higher-return candidates...
          </td>
        </tr>
      `;
    }

    // Fetch feasibility for selected ticker + higher-return recommendations in parallel
    try {
      const [marketRes, recRes] = await Promise.all([
        fetch(`${API_BASE}/api/market-data?ticker=${encodeURIComponent(sym)}&timeframe=1d&target_return=${encodeURIComponent(targetReturn)}&horizon_days=${encodeURIComponent(horizonDays)}`),
        fetch(`${API_BASE}/api/recommend-returns?target_return=${encodeURIComponent(targetReturn)}&horizon_days=${encodeURIComponent(horizonDays)}&exclude_ticker=${encodeURIComponent(sym)}`),
      ]);

      if (marketRes.ok) {
        const marketData = await marketRes.json();
        renderCalcReport(marketData);
      }

      if (recRes.ok) {
        const recData = await recRes.json();
        renderCalcRecommendations(recData.recommendations || []);
      }
    } catch (err) {
      console.warn("Return Calc evaluation failed:", err);
      if (recBody) {
        recBody.innerHTML = `
          <tr>
            <td colspan="7" class="py-8 text-center font-mono text-xs text-roseAccent">
              Unable to reach quantitative screener API.
            </td>
          </tr>
        `;
      }
    }
  }

  function renderCalcReport(data) {
    if (!data) return;
    const ml = data.ml || {};
    const f = data.feasibility || {};

    setElText("calc-res-ticker", data.ticker || state.calcEvaluatedTicker);
    setElText("calc-res-price", data.current_price ? `$${formatPrice(data.current_price)}` : "—");

    const mlVerdictEl = document.getElementById("calc-res-ml-verdict");
    if (mlVerdictEl) {
      const v = ml.verdict || "NEUTRAL";
      mlVerdictEl.innerText = v;
      mlVerdictEl.className = "font-mono text-[10px] font-bold px-2 py-0.5 rounded border uppercase " + getVerdictClass(v);
    }

    const statusEl = document.getElementById("calc-res-status");
    if (statusEl) {
      const st = f.verdict || "EVALUATING";
      statusEl.innerText = st;
      if (st.includes("ACHIEVABLE")) {
        statusEl.className = "font-mono text-xs font-bold px-2.5 py-0.5 rounded border bg-emeraldAccent/15 text-emeraldAccent border-emeraldAccent/30 uppercase";
      } else if (st.includes("STRETCH") || st.includes("MODERATE")) {
        statusEl.className = "font-mono text-xs font-bold px-2.5 py-0.5 rounded border bg-cyanAccent/15 text-cyanAccent border-cyanAccent/30 uppercase";
      } else {
        statusEl.className = "font-mono text-xs font-bold px-2.5 py-0.5 rounded border bg-roseAccent/15 text-roseAccent border-roseAccent/30 uppercase";
      }
    }

    const expEl = document.getElementById("calc-res-expected");
    if (expEl) {
      const val = Number(f.realistic_expected_return_pct);
      if (!isNaN(val)) {
        const sign = val >= 0 ? "+" : "";
        expEl.innerText = `${sign}${val.toFixed(1)}%`;
        expEl.className = val >= 0
          ? "font-mono text-lg font-extrabold text-emeraldAccent mt-1"
          : "font-mono text-lg font-extrabold text-roseAccent mt-1";
      } else {
        expEl.innerText = "—";
      }
    }

    const hitProb = Number(f.achievement_probability);
    setElText("calc-res-hit-prob", !isNaN(hitProb) ? `${hitProb.toFixed(1)}%` : "—");
    setElText("calc-res-range", f.expected_range || "—");
    setElText("calc-res-summary", f.summary || "—");
  }

  function renderCalcRecommendations(recs) {
    const tbody = document.getElementById("calc-recommendations-body");
    if (!tbody) return;

    if (!recs || !recs.length) {
      tbody.innerHTML = `
        <tr>
          <td colspan="7" class="py-8 text-center font-mono text-xs text-slate-400">
            No higher-return alternatives found for this horizon.
          </td>
        </tr>
      `;
      return;
    }

    tbody.innerHTML = recs.map((rec) => {
      const sym = escapeHtml(rec.symbol);
      const expRet = Number(rec.expected_return_pct) || 0;
      const sign = expRet >= 0 ? "+" : "";
      const retClass = expRet >= 0 ? "text-emeraldAccent" : "text-roseAccent";
      const hitProb = Number(rec.target_hit_prob) || 0;
      const verdict = escapeHtml(rec.verdict || "NEUTRAL");

      return `
        <tr class="hover:bg-darkElevated/60 transition-colors">
          <td class="py-3 px-4">
            <div class="font-mono font-bold text-white">${sym}</div>
            <div class="text-[10px] text-slate-400 truncate max-w-[180px]" title="${escapeHtml(rec.reason || "")}">${escapeHtml(rec.reason || "")}</div>
          </td>
          <td class="py-3 px-4 font-mono text-slate-200">$${formatPrice(rec.price)}</td>
          <td class="py-3 px-4">
            <span class="font-mono text-[10px] font-bold px-2 py-0.5 rounded border uppercase ${getVerdictClass(verdict)}">${verdict}</span>
          </td>
          <td class="py-3 px-4 font-mono font-bold ${retClass}">${sign}${expRet.toFixed(1)}%</td>
          <td class="py-3 px-4 font-mono text-slate-300">${escapeHtml(rec.expected_range || "—")}</td>
          <td class="py-3 px-4 font-mono font-semibold text-cyanAccent">${hitProb.toFixed(1)}%</td>
          <td class="py-3 px-4 text-right">
            <button type="button" class="calc-open-chart-btn px-2.5 py-1 rounded bg-cyanAccent/15 text-cyanAccent border border-cyanAccent/30 hover:bg-cyanAccent hover:text-darkBase font-mono text-[11px] font-semibold transition-colors" data-open-ticker="${sym}">
              Open Chart
            </button>
          </td>
        </tr>
      `;
    }).join("");

    tbody.querySelectorAll(".calc-open-chart-btn").forEach((btn) => {
      btn.style.cursor = "pointer";
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        e.__stockvision_handled = true;
        const sym = btn.getAttribute("data-open-ticker");
        if (sym) {
          switchView("terminal");
          loadTicker(sym, state.currentTimeframe);
        }
      });
    });
  }

  function calculateEMA(data, period) {
    const result = [];
    const k = 2 / (period + 1);
    let ema = null;

    for (let i = 0; i < data.length; i++) {
      const close = data[i].close;
      if (i < period - 1) {
        continue;
      } else if (i === period - 1) {
        let sum = 0;
        for (let j = 0; j < period; j++) sum += data[j].close;
        ema = sum / period;
        result.push({ time: data[i].time, value: Number(ema.toFixed(2)) });
      } else {
        ema = close * k + ema * (1 - k);
        result.push({ time: data[i].time, value: Number(ema.toFixed(2)) });
      }
    }
    return result;
  }

  function renderChartData(ohlcv, sr) {
    initChart();

    if (!state.candleSeries || !ohlcv || !ohlcv.length) return;

    try {
      const candleData = [];
      const volumeData = [];

      for (const d of ohlcv) {
        if (!d || !d.time) continue;
        const o = Number(d.open) || 0;
        const h = Number(d.high) || o;
        const l = Number(d.low) || o;
        const c = Number(d.close) || o;
        const v = Number(d.volume) || 0;

        candleData.push({
          time: String(d.time),
          open: o,
          high: Math.max(h, o, c),
          low: Math.min(l, o, c),
          close: c,
        });

        volumeData.push({
          time: String(d.time),
          value: v,
          color: c >= o ? "rgba(16, 185, 129, 0.35)" : "rgba(244, 63, 94, 0.35)",
        });
      }

      state.candleSeries.setData(candleData);
      if (state.volumeSeries) state.volumeSeries.setData(volumeData);

      // Overlays: EMA 20 & EMA 50
      if (state.ema20Series && state.ema50Series) {
        const ema20 = calculateEMA(candleData, 20);
        const ema50 = calculateEMA(candleData, 50);
        state.ema20Series.setData(ema20);
        state.ema50Series.setData(ema50);
        applyIndicatorVisibility();
      }

      // Support & Resistance Price Lines
      if (sr && state.candleSeries) {
        if (state.supportLine) {
          state.candleSeries.removePriceLine(state.supportLine);
          state.supportLine = null;
        }
        if (state.resistanceLine) {
          state.candleSeries.removePriceLine(state.resistanceLine);
          state.resistanceLine = null;
        }

        const s = Number(sr.support);
        const r = Number(sr.resistance);

        if (state.indicatorVisibility.support && s > 0) {
          state.supportLine = state.candleSeries.createPriceLine({
            price: s,
            color: "#10b981",
            lineWidth: 1,
            lineStyle: LightweightCharts.LineStyle.Dashed,
            axisLabelVisible: true,
            title: "S1",
          });
        }
        if (state.indicatorVisibility.resistance && r > 0) {
          state.resistanceLine = state.candleSeries.createPriceLine({
            price: r,
            color: "#f43f5e",
            lineWidth: 1,
            lineStyle: LightweightCharts.LineStyle.Dashed,
            axisLabelVisible: true,
            title: "R1",
          });
        }
      }

      if (state.chartInstance) {
        state.chartInstance.timeScale().fitContent();
      }
    } catch (e) {
      console.error("Error setting chart series data:", e);
    }
  }

  function renderPatterns(patterns) {
    const list = document.getElementById("pattern-list");
    if (!list) return;

    if (!patterns || !patterns.length) {
      list.innerHTML = `
        <div class="col-span-full py-8 text-center text-xs text-slate-400">
          No candlestick formation detected within the 25-bar lookback window.
        </div>
      `;
      return;
    }

    const sorted = [...patterns].reverse();
    list.innerHTML = sorted.map((p) => {
      const isBull = p.direction === "bullish";
      const isBear = p.direction === "bearish";
      const dotBg = isBull ? "bg-emeraldAccent" : (isBear ? "bg-roseAccent" : "bg-slate-400");
      const shadowClass = isBull ? "shadow-[0_0_6px_#10b981]" : (isBear ? "shadow-[0_0_6px_#f43f5e]" : "");
      const strength = p.strength ? String(p.strength) : (p.confidence >= 75 ? "High" : (p.confidence >= 55 ? "Moderate" : "Low"));
      const strengthUpper = strength.toUpperCase();
      const confBadge = strengthUpper === "HIGH"
        ? "bg-emeraldAccent/15 text-emeraldAccent border border-emeraldAccent/30"
        : (strengthUpper === "MODERATE" ? "bg-amberAccent/15 text-amberAccent border border-amberAccent/30" : "bg-darkSurface text-slate-400 border border-darkBorder");
      const ruleMatch = p.rule_match ? escapeHtml(p.rule_match) : "";

      return `
        <div class="flex items-center justify-between p-2.5 bg-darkElevated border border-darkBorderSubtle hover:border-slate-700 rounded-lg transition-colors" title="${ruleMatch}">
          <div class="flex items-center gap-2.5 min-w-0">
            <div class="w-2 h-2 rounded-full shrink-0 ${dotBg} ${shadowClass}"></div>
            <div class="min-w-0">
              <div class="text-xs font-semibold text-slate-200 truncate">${escapeHtml(p.pattern)}</div>
              <div class="flex items-center gap-1.5 font-mono text-[10px] text-slate-400">
                <span class="bg-darkCard px-1 rounded text-cyanAccent">${escapeHtml(p.timeframe || state.currentTimeframe).toUpperCase()}</span>
                <span>${escapeHtml(p.date)}</span>
              </div>
            </div>
          </div>
          <div class="font-mono text-[10px] font-bold px-2 py-0.5 rounded-full shrink-0 ${confBadge}">
            ${escapeHtml(strengthUpper)}
          </div>
        </div>
      `;
    }).join("");
  }

  function getVerdictClass(verdict) {
    switch (verdict) {
      case "STRONG BUY":
        return "bg-emeraldAccent/15 text-emeraldAccent border-emeraldAccent/30 shadow-[0_0_16px_rgba(16,185,129,0.2)]";
      case "BUY":
        return "bg-emeraldAccent/10 text-emeraldAccent border-emeraldAccent/25";
      case "SELL":
      case "STRONG SELL":
      case "HIGH RISK SELL":
        return "bg-roseAccent/15 text-roseAccent border-roseAccent/30 shadow-[0_0_16px_rgba(244,63,94,0.2)]";
      case "UNAVAILABLE / SYNTHETIC":
      case "UNAVAILABLE":
        return "bg-amberAccent/15 text-amberAccent border-amberAccent/30";
      default:
        return "bg-slate-800/60 text-slate-300 border-slate-700";
    }
  }

  function renderMLMetrics(ml, sr) {
    if (!ml) return;

    // Card 1: Verdict & Directional Bias
    const verdictPill = document.getElementById("verdict-pill");
    if (verdictPill) {
      const verdict = ml.verdict || "NEUTRAL";
      verdictPill.innerText = verdict;
      verdictPill.className = "w-full h-10 flex items-center justify-center font-mono text-sm font-extrabold tracking-wider uppercase rounded-lg border " + getVerdictClass(verdict);
    }

    const winProb = Number(ml.win_probability) || 50.0;
    setElText("prob-value", `${winProb.toFixed(1)}%`);

    const probFill = document.getElementById("prob-fill");
    if (probFill) {
      probFill.style.width = `${Math.min(100, Math.max(0, winProb))}%`;
    }

    const mlBase = ml.ml_probability !== undefined && ml.ml_probability !== null
      ? `${Number(ml.ml_probability).toFixed(1)}%`
      : "—%";
    const techRegime = ml.technical_score !== undefined && ml.technical_score !== null
      ? `${Number(ml.technical_score).toFixed(1)}%`
      : "—%";
    setElText("prob-breakdown-sub", `Calibrated RF Base: ${mlBase} | Technical Regime: ${techRegime}`);

    // Card 2: Factor Contribution Attribution
    renderFactorBreakdown(ml.factor_breakdown);

    // Card 3: Triple-Barrier Matrix & Bounds
    setElText("target-1", ml.target_1 > 0 ? `$${formatPrice(ml.target_1)}` : "—");
    setElText("target-2", ml.target_2 > 0 ? `$${formatPrice(ml.target_2)}` : "—");
    setElText("stop-loss", ml.stop_loss > 0 ? `$${formatPrice(ml.stop_loss)}` : "—");
    setElText("rrr", ml.rrr ? `${Number(ml.rrr).toFixed(2)}x` : "1.33x");
    setElText("var-95", ml.var_95 !== undefined ? `${Number(ml.var_95).toFixed(2)}%` : "—");

    if (sr) {
      setElText("support-level", `$${formatPrice(sr.support)}`);
      setElText("resistance-level", `$${formatPrice(sr.resistance)}`);
    }

    // Technical Oscillators Sub-Section
    setElText("rsi-value", ml.rsi !== undefined ? Number(ml.rsi).toFixed(1) : "—");
    setElText("atr-value", ml.atr !== undefined ? `$${Number(ml.atr).toFixed(2)}` : "—");
    if (ml.macd && ml.macd.histogram !== undefined) {
      const h = Number(ml.macd.histogram);
      setElText("macd-value", `${h >= 0 ? "+" : ""}${h.toFixed(3)}`);
    }
    if (ml.bollinger && ml.bollinger.upper !== undefined && ml.bollinger.lower !== undefined) {
      const width = Number(ml.bollinger.upper) - Number(ml.bollinger.lower);
      setElText("bb-width", `$${width.toFixed(2)}`);
    }
    if (ml.trend_score !== undefined) {
      const ts = Number(ml.trend_score);
      setElText("trend-value", `${ts >= 0 ? "+" : ""}${ts.toFixed(3)}`);
    }
  }

  function renderFactorBreakdown(breakdown) {
    const container = document.getElementById("factor-bars-list");
    if (!container) return;

    if (!breakdown) {
      container.innerHTML = `<div class="py-4 text-center text-xs text-slate-400">Computing factor attribution...</div>`;
      return;
    }

    const factorKeys = [
      "trend_alignment",
      "relative_strength",
      "mean_reversion",
      "pattern_quality",
      "volume_surge",
    ];

    const html = factorKeys.map((key) => {
      const f = breakdown[key];
      if (!f) return "";

      const score = Number(f.score) || 0.0;
      const isPos = score >= 0;
      const scoreClass = isPos ? (score > 10 ? "text-emeraldAccent" : "text-slate-300") : "text-roseAccent";
      const bgClass = isPos ? "bg-emeraldAccent" : "bg-roseAccent";
      const sign = isPos ? "+" : "";
      const fillWidth = Math.min(100, Math.abs(score));

      return `
        <div class="flex flex-col gap-1">
          <div class="flex items-center justify-between text-xs">
            <span class="text-slate-300 font-medium">${escapeHtml(f.name)} <span class="text-[10px] text-slate-400 font-mono">(${f.weight}%)</span></span>
            <span class="font-mono text-xs font-bold ${scoreClass}">${sign}${score.toFixed(1)}%</span>
          </div>
          <div class="h-1.5 w-full bg-darkElevated rounded-full overflow-hidden border border-darkBorderSubtle">
            <div class="h-full rounded-full transition-all duration-300 ${bgClass}" style="width: ${fillWidth}%;"></div>
          </div>
        </div>
      `;
    }).join("");

    container.innerHTML = html;
  }

  // ═══════════════════════════════════════════════════════════════════════════
  // 6. WATCHLIST & BACKTEST TABS
  // ═══════════════════════════════════════════════════════════════════════════

  async function fetchWatchlist() {
    const tbody = document.getElementById("watchlist-table-body");
    if (!tbody) return;

    const tickersParam = encodeURIComponent(state.watchlistTickers.join(","));

    try {
      const res = await fetch(`${API_BASE}/api/watchlist?tickers=${tickersParam}`);
      if (!res.ok) throw new Error("API error");
      const data = await res.json();
      renderWatchlist(data.watchlist || []);
    } catch (e) {
      const items = state.watchlistTickers.map((s) => {
        const d = generateFallbackData(s, "1d");
        return {
          ticker: s,
          price: d.current_price,
          change_pct: d.change_pct,
          volume: d.volume,
          win_probability: d.ml.win_probability,
          verdict: d.ml.verdict,
          target_1: d.ml.target_1,
          stop_loss: d.ml.stop_loss,
        };
      });
      renderWatchlist(items);
    }
  }

  function renderWatchlist(items) {
    const tbody = document.getElementById("watchlist-table-body");
    if (!tbody) return;

    if (!items || !items.length) {
      tbody.innerHTML = `
        <tr>
          <td colspan="8" class="py-10 text-center font-mono text-xs text-slate-400">
            No tickers in watchlist. Add a symbol above to scan.
          </td>
        </tr>
      `;
      return;
    }

    tbody.innerHTML = items.map((item) => {
      const cleanSym = escapeHtml(item.ticker);
      const isUnavailable = item.price === "N/A" || item.price === null || item.price === undefined;
      const priceText = isUnavailable ? "N/A" : `$${formatPrice(item.price)}`;
      const hasChange = item.change_pct !== null && item.change_pct !== undefined && !isNaN(item.change_pct);
      const isPos = hasChange ? item.change_pct >= 0 : true;
      const sign = isPos ? "+" : "";
      const changeText = hasChange ? `${sign}${Number(item.change_pct).toFixed(2)}%` : "N/A";
      const changeBadge = !hasChange
        ? "bg-slate-800/60 text-slate-400 border border-slate-700"
        : (isPos
          ? "bg-emeraldAccent/15 text-emeraldAccent border border-emeraldAccent/25"
          : "bg-roseAccent/15 text-roseAccent border border-roseAccent/25");
      const verdictClass = getVerdictClass(item.verdict);
      const hasProb = item.win_probability !== null && item.win_probability !== undefined && !isNaN(item.win_probability);
      const winProb = hasProb ? Math.min(100, Math.max(0, Number(item.win_probability))) : 0;
      const probText = hasProb ? `${winProb.toFixed(1)}%` : "N/A";
      const t1 = (item.target_1 && item.target_1 !== "N/A") ? `$${formatPrice(item.target_1)}` : "N/A";
      const sl = (item.stop_loss && item.stop_loss !== "N/A") ? `$${formatPrice(item.stop_loss)}` : "N/A";

      return `
        <tr class="hover:bg-darkCard/70 transition-colors">
          <td class="py-3.5 px-4 font-mono font-bold text-white">${cleanSym}</td>
          <td class="py-3.5 px-4 font-mono font-semibold text-slate-200">${priceText}</td>
          <td class="py-3.5 px-4">
            <span class="font-mono text-[11px] font-bold px-2 py-0.5 rounded ${changeBadge}">${changeText}</span>
          </td>
          <td class="py-3.5 px-4 font-mono text-slate-300">${formatVolume(item.volume)}</td>
          <td class="py-3.5 px-4">
            <span class="font-mono text-[10px] font-bold px-2 py-0.5 rounded border uppercase ${verdictClass}">${escapeHtml(item.verdict || "NEUTRAL")}</span>
          </td>
          <td class="py-3.5 px-4">
            <div class="flex items-center gap-2.5 min-w-[130px]">
              <span class="font-mono font-bold text-cyanAccent w-12">${probText}</span>
              <div class="flex-1 h-1.5 bg-darkElevated rounded-full overflow-hidden border border-darkBorderSubtle">
                <div class="h-full bg-gradient-to-r from-roseAccent via-amberAccent to-emeraldAccent" style="width: ${winProb}%;"></div>
              </div>
            </div>
          </td>
          <td class="py-3.5 px-4 font-mono text-[11px]">
            <span class="text-emeraldAccent font-semibold">${t1}</span>
            <span class="text-slate-500 mx-1">/</span>
            <span class="text-roseAccent font-semibold">${sl}</span>
          </td>
          <td class="py-3.5 px-4 text-right">
            <div class="inline-flex items-center gap-2">
              <button type="button" class="wl-open-chart-btn px-2.5 py-1 rounded bg-cyanAccent/15 text-cyanAccent border border-cyanAccent/30 hover:bg-cyanAccent hover:text-darkBase font-mono text-[11px] font-semibold transition-colors" data-wl-ticker="${cleanSym}">
                Open Chart
              </button>
              <button type="button" class="wl-remove-btn px-2 py-1 rounded bg-darkCard text-slate-400 border border-darkBorder hover:border-roseAccent hover:text-roseAccent font-mono text-[11px] transition-colors" data-wl-remove="${cleanSym}">
                Remove
              </button>
            </div>
          </td>
        </tr>
      `;
    }).join("");

    tbody.querySelectorAll(".wl-open-chart-btn").forEach((btn) => {
      btn.style.cursor = "pointer";
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        e.__stockvision_handled = true;
        const sym = btn.getAttribute("data-wl-ticker");
        if (sym) {
          switchView("terminal");
          loadTicker(sym, state.currentTimeframe);
        }
      });
    });

    tbody.querySelectorAll(".wl-remove-btn").forEach((btn) => {
      btn.style.cursor = "pointer";
      btn.addEventListener("click", (e) => {
        e.preventDefault();
        e.__stockvision_handled = true;
        const sym = btn.getAttribute("data-wl-remove");
        if (sym) {
          state.watchlistTickers = state.watchlistTickers.filter((t) => t !== sym);
          saveWatchlist(state.watchlistTickers);
          fetchWatchlist();
        }
      });
    });
  }

  async function fetchBacktest(ticker) {
    const cleanSym = normalizeTicker(ticker);
    setElText("bt-ticker-label", cleanSym);

    try {
      const res = await fetch(`${API_BASE}/api/backtest?ticker=${encodeURIComponent(cleanSym)}`);
      if (!res.ok) throw new Error("Backtest error");
      const data = await res.json();
      renderBacktest(data);
    } catch (e) {
      const curve = [];
      let val = 1.0;
      const today = new Date();
      for (let i = 150; i >= 0; i--) {
        const d = new Date(today);
        d.setDate(d.getDate() - i * 5);
        val = val * (1 + (Math.sin(i * 0.3) * 0.025 + 0.003));
        curve.push({ date: d.toISOString().slice(0, 10), value: Number(val.toFixed(4)) });
      }
      renderBacktest({
        sharpe: 1.42,
        sortino: 1.68,
        win_rate: 61.4,
        total_trades: 84,
        max_drawdown: -14.2,
        equity_curve: curve,
      });
    }
  }

  function renderBacktest(data) {
    setElText("bt-sharpe", data.sharpe !== undefined ? Number(data.sharpe).toFixed(2) : "—");
    setElText("bt-sortino", data.sortino !== undefined ? Number(data.sortino).toFixed(2) : "—");
    setElText("bt-winrate", data.win_rate !== undefined ? `${Number(data.win_rate).toFixed(1)}%` : "—");
    setElText("bt-trades", data.total_trades !== undefined ? data.total_trades : "—");
    setElText("bt-maxdd", data.max_drawdown !== undefined ? `${Number(data.max_drawdown).toFixed(2)}%` : "—");

    const container = document.getElementById("backtest-chart-container");
    if (!container || typeof LightweightCharts === "undefined") return;

    if (state.backtestChart) {
      state.backtestChart.remove();
      state.backtestChart = null;
    }

    container.innerHTML = "";

    try {
      state.backtestChart = LightweightCharts.createChart(container, {
        width: container.clientWidth || 800,
        height: 380,
        layout: {
          background: { type: "solid", color: "#0c101a" },
          textColor: "#94a3b8",
          fontSize: 11,
          fontFamily: "'JetBrains Mono', monospace",
        },
        grid: {
          vertLines: { color: "rgba(28, 35, 51, 0.45)" },
          horzLines: { color: "rgba(28, 35, 51, 0.45)" },
        },
        rightPriceScale: { borderColor: "#1c2333" },
        timeScale: { borderColor: "#1c2333" },
      });

      state.backtestSeries = state.backtestChart.addAreaSeries({
        topColor: "rgba(6, 182, 212, 0.35)",
        bottomColor: "rgba(6, 182, 212, 0.02)",
        lineColor: "#06b6d4",
        lineWidth: 2,
      });

      if (data.equity_curve && data.equity_curve.length) {
        const chartData = data.equity_curve.map((d) => ({
          time: String(d.date),
          value: Number(d.value),
        }));
        state.backtestSeries.setData(chartData);
        state.backtestChart.timeScale().fitContent();
      }
    } catch (e) {
      console.error("Error setting backtest chart:", e);
    }
  }

  // ═══════════════════════════════════════════════════════════════════════════
  // 7. AUTO-REFRESH & POLLING MANAGEMENT
  // ═══════════════════════════════════════════════════════════════════════════

  function startAutoRefresh() {
    stopAutoRefresh();
    state.remainingSeconds = Math.round(state.pollInterval / 1000);
    updateCounterDisplay();

    if (state.pollInterval > 0) {
      state.countdownTimer = setInterval(tickSecond, 1000);
    }
  }

  function stopAutoRefresh() {
    if (state.countdownTimer) {
      clearInterval(state.countdownTimer);
      state.countdownTimer = null;
    }
  }

  function setPollInterval(intervalMs) {
    state.pollInterval = intervalMs;
    if (intervalMs === 0) {
      stopAutoRefresh();
      setElText("live-time-counter", "Sync Paused");
    } else {
      startAutoRefresh();
    }
  }

  function resetCountdown() {
    state.secondsSinceUpdate = 0;
    if (state.pollInterval > 0) {
      state.remainingSeconds = Math.round(state.pollInterval / 1000);
    }
    updateCounterDisplay();
  }

  function tickSecond() {
    state.secondsSinceUpdate++;
    state.remainingSeconds--;

    if (state.remainingSeconds <= 0) {
      state.remainingSeconds = Math.round(state.pollInterval / 1000);
      if (state.activeTab === "terminal") {
        loadTicker(state.currentTicker, state.currentTimeframe);
      } else if (state.activeTab === "watchlist") {
        fetchWatchlist();
      }
    }

    updateCounterDisplay();
  }

  function updateCounterDisplay() {
    const counter = document.getElementById("live-time-counter");
    if (!counter) return;

    if (state.pollInterval === 0) {
      counter.innerText = "Sync Paused";
    } else if (state.secondsSinceUpdate === 0) {
      counter.innerText = "Updated just now";
    } else {
      counter.innerText = `Updated ${state.secondsSinceUpdate}s ago`;
    }
  }

  // ═══════════════════════════════════════════════════════════════════════════
  // 8. BOOTSTRAP (RUNS IMMEDIATELY & SAFELY)
  // ═══════════════════════════════════════════════════════════════════════════

  function boot() {
    try {
      initChart();
      setupAllListeners();
      loadTicker(state.currentTicker, state.currentTimeframe);
      startAutoRefresh();
    } catch (e) {
      console.error("Fatal error during StockVision boot:", e);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

})();
