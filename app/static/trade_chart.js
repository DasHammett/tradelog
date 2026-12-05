// Shared 1-minute trade chart (LightweightCharts v5), used by the trade page and the journal.
// All timestamps from the backend are UTC seconds; they are displayed in US/Eastern.
(function () {
  const etTime = t => new Date(t * 1000).toLocaleTimeString("en-US", {
    timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false,
  });

  // Cyan = buy, magenta = sell: visible over green/red candles on the dark background
  // and distinct from the EMA (green/amber) and VWAP (white) lines.
  const FILL_COLORS = { BUY: "#22d3ee", SELL: "#e879f9" };

  /**
   * Draw data (the /chart JSON) into containerEl and return the chart.
   * options: priceHeight, macdHeight (px), fills (subset to draw),
   *          range {from, to}, interactive (false = no scroll / zoom)
   */
  function render(containerEl, data, options = {}) {
    const priceHeight = options.priceHeight || 380;
    const macdHeight  = options.macdHeight  || 130;
    const interactive = options.interactive !== false;
    const LC = LightweightCharts;

    const chart = LC.createChart(containerEl, {
      width:  containerEl.clientWidth,
      height: priceHeight + macdHeight + 30,
      layout: {
        background: { color: "#0f172a" },
        textColor:  "#f1f5f9",
        panes: { separatorColor: "#334155", separatorHoverColor: "#475569", enableResize: interactive },
      },
      grid:            { vertLines: { color: "#1e293b" }, horzLines: { color: "#1e293b" } },
      crosshair:       { mode: LC.CrosshairMode.Normal },
      rightPriceScale: { borderColor: "#334155" },
      localization:    { timeFormatter: etTime },
      timeScale: {
        borderColor: "#334155", timeVisible: true, secondsVisible: false,
        tickMarkFormatter: etTime,
      },
      handleScroll: interactive,
      handleScale:  interactive,
    });

    const quiet = { priceLineVisible: false, lastValueVisible: false };
    const line = (color, width, pane, extra = {}) =>
      chart.addSeries(LC.LineSeries, { color, lineWidth: width, ...quiet, ...extra }, pane);

    // ── Pane 0: Volume ──
    const volSeries = chart.addSeries(
      LC.HistogramSeries, { priceFormat: { type: "volume" }, priceScaleId: "vol", ...quiet }, 0);
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    volSeries.setData(data.volume);

    // ── Pane 0: Candlesticks ──
    const candles = chart.addSeries(LC.CandlestickSeries, {
      upColor: "#22c55e", downColor: "#ef4444",
      borderUpColor: "#22c55e", borderDownColor: "#ef4444",
      wickUpColor: "#22c55e", wickDownColor: "#ef4444",
      priceScaleId: "right",
      // Static (journal) charts: the day's last price would be noise on a zoomed trade
      priceLineVisible: interactive, lastValueVisible: interactive,
    }, 0);
    chart.priceScale("right").applyOptions({ scaleMargins: { top: 0.05, bottom: 0.25 } });
    candles.setData(data.candles);

    // ── Pane 0: Fills — one short horizontal segment per fill, at the actual fill price ──
    (options.fills || data.fills || []).forEach(f => {
      line(FILL_COLORS[f.side] || "#ffffff", 3, 0, { crosshairMarkerVisible: false, priceScaleId: "right" })
        .setData([{ time: f.start, value: f.price }, { time: f.end, value: f.price }]);
    });

    // ── Pane 0: VWAP (session, anchored 04:00 ET), EMA 9, EMA 20 ──
    line("#ffffff", 2,   0, { priceScaleId: "right" }).setData(data.vwap);
    line("#86efac", 1.5, 0, { priceScaleId: "right" }).setData(data.ema9);
    line("#f59e0b", 1.5, 0, { priceScaleId: "right" }).setData(data.ema20);

    // ── Pane 1: MACD ──
    chart.addSeries(LC.HistogramSeries, { ...quiet }, 1).setData(data.histogram);
    line("#38bdf8", 1.5, 1).setData(data.macd_line);
    line("#f97316", 1.5, 1).setData(data.signal_line);

    const panes = chart.panes();
    if (panes[0]) panes[0].setHeight(priceHeight);
    if (panes[1]) panes[1].setHeight(macdHeight);

    try {
      chart.timeScale().setVisibleRange(options.range || { from: data.view_from, to: data.view_to });
    } catch (e) {
      chart.timeScale().fitContent();
    }

    // Follow the container width (window resize, sidebar collapse)
    const observer = new ResizeObserver(() => {
      if (containerEl.clientWidth) chart.applyOptions({ width: containerEl.clientWidth });
    });
    observer.observe(containerEl);
    const remove = chart.remove.bind(chart);
    chart.remove = () => { observer.disconnect(); remove(); };

    return chart;
  }

  window.TradelogChart = { render, etTime };
})();
