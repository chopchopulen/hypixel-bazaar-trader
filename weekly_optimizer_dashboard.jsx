/**
 * ╔══════════════════════════════════════════════════════════════════╗
 * ║  SKYBLOCK BAZAAR DASHBOARD                                       ║
 * ║  Weekly Batch Optimizer + Flip Finder (combined dashboard)       ║
 * ╚══════════════════════════════════════════════════════════════════╝
 *
 * Single-file React dashboard. No separate CSS.
 * Libraries: React hooks, recharts
 *
 * Tabs:
 *   1. Weekly Optimizer  — order sheet, item detail, run controls
 *   2. Portfolio Summary — capital allocation pie, stats
 *   3. Settings          — all 16 parameters
 *   4. Flip Finder       — stub (real-time flips from bazaar.py)
 *   5. Signals           — stub
 *   6. Full Market       — stub
 */

const { useState, useEffect, useCallback, useRef } = React;
const {
  PieChart, Pie, Cell, Tooltip: RTooltip, Legend,
  AreaChart, Area, XAxis, YAxis, CartesianGrid, ResponsiveContainer,
  BarChart, Bar,
} = Recharts;

// ─── THEME ────────────────────────────────────────────────────────────────────
const T = {
  bg:        "#0d0d0d",
  surface:   "#141414",
  surface2:  "#1a1a1a",
  border:    "#2a2a2a",
  border2:   "#333",
  cyan:      "#00e5ff",
  green:     "#00e676",
  red:       "#ff1744",
  yellow:    "#ffea00",
  white:     "#e8e8e8",
  dim:       "#555",
  dim2:      "#777",
  font:      "'Courier New', 'Consolas', monospace",
};

const PIE_COLORS = [
  "#00e5ff","#00e676","#ffea00","#ff6d00","#d500f9",
  "#2979ff","#76ff03","#ff4081","#40c4ff","#69f0ae",
  "#ffd740","#ff6e40","#e040fb","#18ffff","#b2ff59",
];

// ─── HELPERS ──────────────────────────────────────────────────────────────────
const SELL_TAX = 0.01125;

function fmtCoins(n) {
  if (n == null || isNaN(n)) return "—";
  const abs = Math.abs(n);
  if (abs >= 1e9) return (n / 1e9).toFixed(2) + "B";
  if (abs >= 1e6) return (n / 1e6).toFixed(2) + "M";
  if (abs >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return n.toFixed(1);
}

function fmtNum(n, dp = 1) {
  if (n == null || isNaN(n)) return "—";
  return n.toLocaleString(undefined, { minimumFractionDigits: dp, maximumFractionDigits: dp });
}

function fmtPct(n, dp = 1) {
  if (n == null || isNaN(n)) return "—";
  return (n * 100).toFixed(dp) + "%";
}

function prettyName(tag) {
  if (!tag) return "";
  let s = tag.replace("ENCHANTMENT_ULTIMATE_", "").replace("ENCHANTMENT_", "");
  const roman = { "1":"I","2":"II","3":"III","4":"IV","5":"V","6":"VI","7":"VII","8":"VIII","9":"IX","10":"X" };
  const parts = s.split("_");
  if (roman[parts[parts.length - 1]]) parts[parts.length - 1] = roman[parts[parts.length - 1]];
  return parts.map(p => p.charAt(0).toUpperCase() + p.slice(1).toLowerCase()).join(" ");
}

function percentile(sorted, p) {
  if (!sorted.length) return 0;
  const idx = (p / 100) * (sorted.length - 1);
  const lo = Math.floor(idx), hi = Math.min(lo + 1, sorted.length - 1);
  return sorted[lo] + (idx - lo) * (sorted[hi] - sorted[lo]);
}

function mean(arr) { return arr.length ? arr.reduce((a, b) => a + b, 0) / arr.length : 0; }

function stddev(arr, m) {
  if (arr.length < 2) return 0;
  const mu = m ?? mean(arr);
  return Math.sqrt(arr.reduce((s, x) => s + (x - mu) ** 2, 0) / (arr.length - 1));
}

function trimOutliers(arr, pct) {
  const sorted = [...arr].sort((a, b) => a - b);
  const k = Math.max(1, Math.floor(sorted.length * pct / 100));
  return sorted.slice(k, sorted.length - k);
}

function medianCrossings(series) {
  const sorted = [...series].sort((a, b) => a - b);
  const med = percentile(sorted, 50);
  let crosses = 0;
  for (let i = 1; i < series.length; i++) {
    const prevAbove = series[i - 1] >= med;
    const currAbove = series[i] >= med;
    if (prevAbove !== currAbove) crosses++;
  }
  return crosses;
}

// ─── API ──────────────────────────────────────────────────────────────────────
const HYPIXEL_URL  = "https://api.hypixel.net/v2/skyblock/bazaar";
const COFLNET_BASE = "https://sky.coflnet.com/api";

async function fetchBazaar() {
  const r = await fetch(HYPIXEL_URL);
  if (!r.ok) throw new Error("Hypixel API error " + r.status);
  const data = await r.json();
  if (!data.success) throw new Error("Hypixel returned success=false");
  return data.products;
}

async function fetchHistory7d(tag) {
  const end   = new Date();
  const start = new Date(end - 7 * 24 * 3600 * 1000);
  const fmt   = d => d.toISOString().replace(/\.\d+Z$/, "Z");
  const url   = `${COFLNET_BASE}/bazaar/${encodeURIComponent(tag)}/history?start=${fmt(start)}&end=${fmt(end)}`;
  const r = await fetch(url);
  if (!r.ok) return [];
  const data = await r.json();
  if (!Array.isArray(data)) return [];
  return data
    .filter(e => e.buy > 0 && e.sell > 0)
    .map(e => ({
      timestamp:    e.timestamp,
      receivePrice: parseFloat(e.buy),   // what you GET selling
      costPrice:    parseFloat(e.sell),  // what you PAY buying
      buyVolume:    e.buyVolume  || 0,
      sellVolume:   e.sellVolume || 0,
    }));
}

function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

// ─── CORE ANALYSIS ENGINE ─────────────────────────────────────────────────────
function analyzeItem(tag, qs, history, cfg) {
  const instantBuyCost     = parseFloat(qs.buyPrice  || 0);
  const instantSellRevenue = parseFloat(qs.sellPrice || 0);
  const buyMovingWeek      = parseInt(qs.buyMovingWeek  || 0);
  const sellMovingWeek     = parseInt(qs.sellMovingWeek || 0);
  const buyOrders          = parseInt(qs.buyOrders  || 0);
  const sellOrders         = parseInt(qs.sellOrders || 0);

  if (history.length < cfg.minHistoryPoints) return { skip: `only ${history.length} history points` };

  const rawCosts = history.map(h => h.costPrice);
  const rawRecvs = history.map(h => h.receivePrice);

  const trimmedCosts = trimOutliers(rawCosts, cfg.outlierTrimPct);
  const trimmedRecvs = trimOutliers(rawRecvs, cfg.outlierTrimPct);
  if (trimmedCosts.length < 10 || trimmedRecvs.length < 10) return { skip: "too few points after trim" };

  const sortedCosts = [...trimmedCosts].sort((a, b) => a - b);
  const sortedRecvs = [...trimmedRecvs].sort((a, b) => a - b);

  const costMean   = mean(trimmedCosts);
  const costStd    = stddev(trimmedCosts, costMean);
  const costMedian = percentile(sortedCosts, 50);
  const costP10    = percentile(sortedCosts, 10);
  const costP15    = percentile(sortedCosts, 15);
  const costP20    = percentile(sortedCosts, 20);
  const costP25    = percentile(sortedCosts, 25);

  const recvMean   = mean(trimmedRecvs);
  const recvStd    = stddev(trimmedRecvs, recvMean);
  const recvMedian = percentile(sortedRecvs, 50);
  const recvP75    = percentile(sortedRecvs, 75);
  const recvP80    = percentile(sortedRecvs, 80);
  const recvP85    = percentile(sortedRecvs, 85);
  const recvP90    = percentile(sortedRecvs, 90);

  const midPrices = trimmedCosts.map((c, i) => (c + trimmedRecvs[i]) / 2);
  const midMean   = mean(midPrices);
  let   midStd    = stddev(midPrices, midMean);
  if (midStd === 0) midStd = midMean * 0.05;

  const bollingerUpper = midMean + cfg.bollingerWidth * midStd;
  const bollingerLower = Math.max(0, midMean - cfg.bollingerWidth * midStd);

  // Mean reversion
  const midSeries    = history.map(h => (h.costPrice + h.receivePrice) / 2);
  const crosses      = medianCrossings(midSeries);
  const dirBias      = midSeries.length >= 2
    ? (midSeries[midSeries.length - 1] - midSeries[0]) / Math.max(midSeries[0], 1e-9)
    : 0;
  const isMeanReverting = crosses >= 4;
  const trendingFlag    = Math.abs(dirBias) > 0.15;

  if (crosses <= 1) return { skip: `trending (${crosses} median crossings)` };

  // Volume ratio
  const volumeRatio = sellMovingWeek > 0 ? buyMovingWeek / sellMovingWeek : 1;
  let volumeBalanceFactor = 1.0;
  if (volumeRatio > 1.2)      volumeBalanceFactor = Math.min(1.3, 1.0 + (volumeRatio - 1.2) * 0.5);
  else if (volumeRatio < 0.8) volumeBalanceFactor = Math.min(1.3, 1.0 + (0.8 - volumeRatio) * 0.5);

  // Recommended prices
  const rawBuyTarget  = percentile(sortedCosts, cfg.buyPercentile);
  const rawSellTarget = percentile(sortedRecvs, cfg.sellPercentile);
  const recBuyPrice   = Math.round(Math.max(rawBuyTarget,  bollingerLower) * 10) / 10;
  const recSellPrice  = Math.round(Math.min(rawSellTarget, bollingerUpper) * 10) / 10;

  if (recBuyPrice >= recSellPrice) return { skip: "recommended buy ≥ sell" };

  const grossSpread       = recSellPrice - recBuyPrice;
  const sellTaxAmt        = recSellPrice * SELL_TAX;
  const netProfitPerUnit  = grossSpread - sellTaxAmt;
  const marginPct         = recBuyPrice > 0 ? netProfitPerUnit / recBuyPrice : 0;

  if (netProfitPerUnit <= 0) return { skip: "negative net profit after tax" };

  const isWhale = netProfitPerUnit >= cfg.whaleMargn;
  if (!isWhale && marginPct * 100 < cfg.minMarginPct) {
    return { skip: `margin ${(marginPct*100).toFixed(1)}% < min ${cfg.minMarginPct}%` };
  }

  // Anomaly
  const currentMid  = (instantBuyCost + instantSellRevenue) / 2;
  const priceAnomaly = currentMid > bollingerUpper * 1.05 || currentMid < bollingerLower * 0.95;

  // Fill probability
  let fillProbBuy  = trimmedCosts.filter(c => c <= recBuyPrice).length / trimmedCosts.length;
  let fillProbSell = trimmedRecvs.filter(r => r >= recSellPrice).length / trimmedRecvs.length;
  if (volumeRatio > 1.2) fillProbSell = Math.min(1, fillProbSell * volumeBalanceFactor);
  else if (volumeRatio < 0.8) fillProbBuy = Math.min(1, fillProbBuy * volumeBalanceFactor);

  const fillProbRoundtrip = fillProbBuy * fillProbSell;
  if (fillProbRoundtrip <= 0) return { skip: "zero fill probability" };

  const fillDaysBuy  = Math.round(cfg.cycleDays * (1 - fillProbBuy  * 0.8) * 10) / 10;
  const fillDaysSell = Math.round(cfg.cycleDays * (1 - fillProbSell * 0.8) * 10) / 10;

  // Fill quantity
  const avgDailyVol       = Math.max(buyMovingWeek, sellMovingWeek) / 7;
  const dailyVolAtBuy     = avgDailyVol * fillProbBuy;
  const dailyVolAtSell    = avgDailyVol * fillProbSell;
  const volCap            = Math.floor(Math.max(buyMovingWeek, sellMovingWeek) * cfg.maxVolumeFraction);
  let expectedFillQty     = Math.max(1, Math.min(
    Math.floor(dailyVolAtBuy  * cfg.cycleDays * cfg.competitionFactor),
    Math.floor(dailyVolAtSell * cfg.cycleDays * cfg.competitionFactor),
    volCap
  ));

  // Kelly
  const p         = fillProbRoundtrip;
  const q         = 1 - p;
  const winRate   = netProfitPerUnit / Math.max(recBuyPrice, 1);
  const lossRate  = 0.005;
  const b         = winRate / lossRate;
  if (b <= 0) return { skip: "Kelly b ≤ 0" };

  const fStar     = (p * b - q) / b;
  if (fStar <= 0) return { skip: "negative Kelly (negative EV)" };

  const fHalfKelly = Math.max(0.005, Math.min(fStar * cfg.kellyMultiplier, cfg.maxPositionPct));
  const positionSizeCoins = cfg.bankroll * fHalfKelly;

  const kellyQty  = Math.floor(positionSizeCoins / recBuyPrice);
  const finalQty  = Math.max(1, Math.min(kellyQty, expectedFillQty, volCap));
  const capitalRequired = finalQty * recBuyPrice;

  // Recompute fill probs with actual qty
  const volFactorBuy  = Math.min(1, (dailyVolAtBuy  * cfg.cycleDays) / Math.max(finalQty, 1));
  const volFactorSell = Math.min(1, (dailyVolAtSell * cfg.cycleDays) / Math.max(finalQty, 1));
  const adjFillProbBuy  = Math.min(1, fillProbBuy  * volFactorBuy);
  const adjFillProbSell = Math.min(1, fillProbSell * volFactorSell);
  const adjFillProbRT   = adjFillProbBuy * adjFillProbSell;

  const expectedProfit       = netProfitPerUnit * finalQty * adjFillProbRT;
  const profitPerSlotPerDay  = expectedProfit / (2 * cfg.cycleDays);
  const demandScore          = netProfitPerUnit * Math.sqrt(Math.max(buyMovingWeek, 1)) * volumeBalanceFactor;

  return {
    tag, skip: null,
    displayName:        prettyName(tag),
    instantBuyCost, instantSellRevenue,
    buyMovingWeek, sellMovingWeek, buyOrders, sellOrders,
    // Stats
    costMean, costStd, costMedian, costP10, costP15, costP20, costP25,
    recvMean, recvStd, recvMedian, recvP75, recvP80, recvP85, recvP90,
    bollingerUpper, bollingerLower, midMean, midStd,
    // Mean reversion
    medianCrossings: crosses, directionalBias: dirBias,
    isMeanReverting, trendingFlag,
    // Volume
    volumeRatio, volumeBalanceFactor, demandScore,
    // Pricing
    recBuyPrice, recSellPrice,
    grossSpread, netProfitPerUnit, marginPct,
    priceAnomaly, isWhale,
    // Fill
    fillProbBuy: adjFillProbBuy, fillProbSell: adjFillProbSell,
    fillProbRoundtrip: adjFillProbRT, fillDaysBuy, fillDaysSell,
    // Sizing
    expectedFillQty, kellyFraction: fHalfKelly,
    positionSizeCoins, finalQty, capitalRequired,
    // Ranking
    expectedProfit, profitPerSlotPerDay,
    // History for charting
    history,
    sortedCosts, sortedRecvs,
  };
}

function buildPortfolio(analyzed, cfg) {
  const ranked = [...analyzed].sort((a, b) => b.profitPerSlotPerDay - a.profitPerSlotPerDay);
  const MIN_COINS = 10000;
  let slotsLeft   = cfg.totalSlots;
  let capitalLeft = cfg.bankroll * (1 - cfg.capitalReservePct);
  const portfolio = [];

  for (const item of ranked) {
    if (slotsLeft < 2) break;
    let qty = item.finalQty;
    let cap = item.capitalRequired;

    if (cap > capitalLeft) {
      const affordableQty = Math.floor(capitalLeft / item.recBuyPrice);
      if (affordableQty < 1 || affordableQty * item.recBuyPrice < MIN_COINS) continue;
      qty = affordableQty;
      cap = qty * item.recBuyPrice;
    }
    if (cap < MIN_COINS) continue;

    const ep  = item.netProfitPerUnit * qty * item.fillProbRoundtrip;
    const pps = ep / (2 * cfg.cycleDays);
    portfolio.push({ ...item, finalQty: qty, capitalRequired: cap, expectedProfit: ep, profitPerSlotPerDay: pps });
    slotsLeft   -= 2;
    capitalLeft -= cap;
  }
  return portfolio;
}

// ─── DEFAULT CONFIG ───────────────────────────────────────────────────────────
const DEFAULT_CFG = {
  bankroll:          500000000,
  totalSlots:        48,
  cycleDays:         5,
  minPrice:          400,
  minWeeklyVolume:   10000,
  minMarginPct:      10,
  whaleMargn:        1000000,
  whaleMinVolume:    50,
  buyPercentile:     15,
  sellPercentile:    85,
  kellyMultiplier:   0.5,
  maxPositionPct:    0.15,
  capitalReservePct: 0.20,
  outlierTrimPct:    2.0,
  bollingerWidth:    2.5,
  competitionFactor: 0.3,
  maxVolumeFraction: 0.25,
  minHistoryPoints:  30,
  requestDelay:      250,
  blacklist:         [],
};

// ─── SHARED STYLES ────────────────────────────────────────────────────────────
const S = {
  page: {
    background: T.bg, color: T.white, fontFamily: T.font,
    minHeight: "100vh", padding: "0",
  },
  topBar: {
    background: T.surface, borderBottom: `1px solid ${T.border}`,
    padding: "12px 20px", display: "flex", alignItems: "center", gap: "16px",
  },
  logo: { color: T.cyan, fontWeight: "bold", fontSize: "15px", letterSpacing: "1px" },
  tabs: { display: "flex", gap: "2px", marginLeft: "20px" },
  tab: (active) => ({
    padding: "6px 14px", cursor: "pointer", fontSize: "12px",
    background: active ? T.surface2 : "transparent",
    color: active ? T.cyan : T.dim2,
    border: active ? `1px solid ${T.border2}` : "1px solid transparent",
    borderRadius: "3px", letterSpacing: "0.5px",
    transition: "all 0.15s",
  }),
  content: { padding: "20px" },
  card: {
    background: T.surface, border: `1px solid ${T.border}`,
    borderRadius: "4px", padding: "16px", marginBottom: "16px",
  },
  row: { display: "flex", gap: "16px", marginBottom: "16px", flexWrap: "wrap" },
  statBox: {
    background: T.surface2, border: `1px solid ${T.border}`,
    borderRadius: "4px", padding: "12px 16px", flex: "1", minWidth: "140px",
  },
  statLabel: { color: T.dim2, fontSize: "10px", letterSpacing: "1px", textTransform: "uppercase" },
  statValue: { color: T.white, fontSize: "20px", fontWeight: "bold", marginTop: "4px" },
  table: {
    width: "100%", borderCollapse: "collapse", fontSize: "12px",
    fontFamily: T.font,
  },
  th: {
    color: T.cyan, padding: "6px 8px", borderBottom: `1px solid ${T.border2}`,
    textAlign: "left", fontSize: "10px", letterSpacing: "1px", whiteSpace: "nowrap",
  },
  td: {
    padding: "5px 8px", borderBottom: `1px solid ${T.border}`,
    whiteSpace: "nowrap", verticalAlign: "middle",
  },
  btn: (color = T.cyan, small = false) => ({
    background: "transparent", border: `1px solid ${color}`,
    color: color, padding: small ? "4px 10px" : "7px 18px",
    cursor: "pointer", fontFamily: T.font,
    fontSize: small ? "11px" : "12px", letterSpacing: "0.5px",
    borderRadius: "3px", transition: "all 0.15s",
  }),
  input: {
    background: T.surface2, border: `1px solid ${T.border2}`,
    color: T.white, padding: "5px 8px", fontFamily: T.font, fontSize: "12px",
    borderRadius: "3px", width: "100%", boxSizing: "border-box",
  },
  label: { color: T.dim2, fontSize: "10px", letterSpacing: "0.5px", marginBottom: "4px", display: "block" },
  sectionTitle: {
    color: T.cyan, fontSize: "11px", letterSpacing: "2px",
    textTransform: "uppercase", marginBottom: "12px",
    borderBottom: `1px solid ${T.border}`, paddingBottom: "6px",
  },
  badge: (color) => ({
    background: color + "22", color, padding: "1px 6px",
    borderRadius: "3px", fontSize: "10px", fontWeight: "bold",
  }),
  progressBar: (pct, color) => ({
    width: `${Math.min(100, pct)}%`, height: "4px",
    background: color, borderRadius: "2px",
    transition: "width 0.3s",
  }),
};

// ─── PROGRESS LOG ─────────────────────────────────────────────────────────────
function ProgressLog({ lines }) {
  const ref = useRef(null);
  useEffect(() => { if (ref.current) ref.current.scrollTop = ref.current.scrollHeight; }, [lines]);
  return (
    <div ref={ref} style={{
      background: T.surface2, border: `1px solid ${T.border}`,
      borderRadius: "4px", padding: "12px", height: "200px",
      overflowY: "auto", fontSize: "11px", lineHeight: "1.6",
    }}>
      {lines.map((l, i) => (
        <div key={i} style={{ color: l.color || T.dim2 }}>{l.text}</div>
      ))}
      {!lines.length && <div style={{ color: T.dim }}>No output yet. Press Run to start.</div>}
    </div>
  );
}

// ─── FILL BAR ─────────────────────────────────────────────────────────────────
function FillBar({ pct }) {
  const color = pct >= 80 ? T.green : pct >= 55 ? T.yellow : T.red;
  return (
    <div style={{ display: "flex", alignItems: "center", gap: "6px" }}>
      <div style={{ width: "48px", height: "4px", background: T.border2, borderRadius: "2px" }}>
        <div style={S.progressBar(pct, color)} />
      </div>
      <span style={{ color, fontSize: "11px" }}>{pct.toFixed(0)}%</span>
    </div>
  );
}

// ─── ITEM DETAIL PANEL ────────────────────────────────────────────────────────
function ItemDetailPanel({ item, cfg, onClose }) {
  if (!item) return null;

  const histCosts = item.history.map(h => h.costPrice);
  const histRecvs = item.history.map(h => h.receivePrice);
  const chartData = item.history.map((h, i) => ({
    i,
    cost:    parseFloat(h.costPrice.toFixed(1)),
    recv:    parseFloat(h.receivePrice.toFixed(1)),
    mid:     parseFloat(((h.costPrice + h.receivePrice) / 2).toFixed(1)),
    bUpper:  parseFloat(item.bollingerUpper.toFixed(1)),
    bLower:  parseFloat(item.bollingerLower.toFixed(1)),
  }));

  // Price distribution histogram bins
  const allPrices  = [...item.sortedCosts];
  const binCount   = 20;
  const binMin     = allPrices[0], binMax = allPrices[allPrices.length - 1];
  const binWidth   = (binMax - binMin) / binCount || 1;
  const bins       = Array.from({ length: binCount }, (_, i) => ({
    x:     parseFloat((binMin + i * binWidth).toFixed(0)),
    count: 0,
  }));
  allPrices.forEach(p => {
    const idx = Math.min(binCount - 1, Math.floor((p - binMin) / binWidth));
    bins[idx].count++;
  });

  const flags = [];
  if (item.isMeanReverting) flags.push({ text: "↺ MEAN-REVERTING", color: T.cyan });
  if (item.trendingFlag)    flags.push({ text: "↗ TRENDING", color: T.yellow });
  if (item.priceAnomaly)    flags.push({ text: "⚠ ANOMALY", color: T.yellow });
  if (item.isWhale)         flags.push({ text: "🐳 WHALE", color: T.white });

  return (
    <div style={{
      position: "fixed", top: 0, right: 0, width: "520px", height: "100vh",
      background: T.surface, borderLeft: `1px solid ${T.border2}`,
      overflowY: "auto", zIndex: 100, padding: "20px",
    }}>
      {/* Header */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: "16px" }}>
        <div>
          <div style={{ color: T.cyan, fontSize: "14px", fontWeight: "bold" }}>{item.displayName}</div>
          <div style={{ color: T.dim2, fontSize: "10px", marginTop: "2px" }}>{item.tag}</div>
          <div style={{ display: "flex", gap: "6px", marginTop: "6px" }}>
            {flags.map((f, i) => <span key={i} style={S.badge(f.color)}>{f.text}</span>)}
          </div>
        </div>
        <button onClick={onClose} style={{ ...S.btn(T.dim2, true), fontSize: "16px", padding: "2px 8px" }}>✕</button>
      </div>

      {/* Current snapshot */}
      <div style={S.sectionTitle}>Current Market</div>
      <div style={{ ...S.row, marginBottom: "12px" }}>
        {[
          ["Instant Buy Cost", fmtCoins(item.instantBuyCost)],
          ["Instant Sell Rev", fmtCoins(item.instantSellRevenue)],
          ["Buy Vol/wk", fmtCoins(item.buyMovingWeek)],
          ["Sell Vol/wk", fmtCoins(item.sellMovingWeek)],
        ].map(([label, value]) => (
          <div key={label} style={{ ...S.statBox, minWidth: "100px", padding: "8px 10px" }}>
            <div style={S.statLabel}>{label}</div>
            <div style={{ ...S.statValue, fontSize: "14px" }}>{value}</div>
          </div>
        ))}
      </div>

      {/* Price history chart */}
      <div style={S.sectionTitle}>7-Day Price History</div>
      <ResponsiveContainer width="100%" height={160}>
        <AreaChart data={chartData} margin={{ top: 4, right: 8, left: 0, bottom: 0 }}>
          <CartesianGrid stroke={T.border} strokeDasharray="2 4" />
          <XAxis dataKey="i" hide />
          <YAxis tick={{ fill: T.dim2, fontSize: 9 }} width={55}
            tickFormatter={v => fmtCoins(v)} />
          <RTooltip
            contentStyle={{ background: T.surface2, border: `1px solid ${T.border2}`, fontSize: "11px" }}
            formatter={(v, name) => [fmtCoins(v), name]}
          />
          <Area type="monotone" dataKey="bUpper" stroke={T.dim}   fill="none"    strokeDasharray="3 3" dot={false} name="BB Upper" />
          <Area type="monotone" dataKey="bLower" stroke={T.dim}   fill="none"    strokeDasharray="3 3" dot={false} name="BB Lower" />
          <Area type="monotone" dataKey="cost"   stroke={T.red}   fill={T.red+"18"}   dot={false} name="Cost Price" />
          <Area type="monotone" dataKey="recv"   stroke={T.green} fill={T.green+"18"} dot={false} name="Recv Price" />
          <Area type="monotone" dataKey="mid"    stroke={T.cyan}  fill="none"    strokeDasharray="2 2" dot={false} name="Mid" />
        </AreaChart>
      </ResponsiveContainer>

      {/* Distribution histogram */}
      <div style={{ ...S.sectionTitle, marginTop: "16px" }}>Cost Price Distribution</div>
      <ResponsiveContainer width="100%" height={100}>
        <BarChart data={bins} margin={{ top: 0, right: 8, left: 0, bottom: 0 }}>
          <XAxis dataKey="x" tick={{ fill: T.dim2, fontSize: 8 }} tickFormatter={v => fmtCoins(v)} interval="preserveStartEnd" />
          <YAxis hide />
          <RTooltip contentStyle={{ background: T.surface2, border: `1px solid ${T.border2}`, fontSize: "10px" }} />
          <Bar dataKey="count" fill={T.cyan + "88"} name="Observations" />
        </BarChart>
      </ResponsiveContainer>

      {/* Stats */}
      <div style={{ ...S.sectionTitle, marginTop: "16px" }}>Price Statistics (Trimmed)</div>
      <table style={{ ...S.table, marginBottom: "12px" }}>
        <tbody>
          {[
            ["Cost mean / median", `${fmtCoins(item.costMean)} / ${fmtCoins(item.costMedian)}`],
            ["Cost std dev",       fmtCoins(item.costStd)],
            ["Cost P10/P15/P25",   `${fmtCoins(item.costP10)} / ${fmtCoins(item.costP15)} / ${fmtCoins(item.costP25)}`],
            ["Recv P75/P85/P90",   `${fmtCoins(item.recvP75)} / ${fmtCoins(item.recvP85)} / ${fmtCoins(item.recvP90)}`],
            ["Bollinger ±2.5σ",    `${fmtCoins(item.bollingerLower)} — ${fmtCoins(item.bollingerUpper)}`],
            ["Median crossings",   `${item.medianCrossings}  ${item.isMeanReverting ? "(✓ mean-reverting)" : item.medianCrossings <= 1 ? "(✗ trending)" : "(moderate)"}`],
            ["Weekly drift",       `${(item.directionalBias * 100).toFixed(1)}%  ${Math.abs(item.directionalBias) < 0.05 ? "(minimal)" : Math.abs(item.directionalBias) < 0.15 ? "(moderate)" : "(significant ⚠)"}`],
            ["Volume ratio",       `${item.volumeRatio.toFixed(2)}  ${item.volumeRatio > 1.2 ? "(bullish 📈)" : item.volumeRatio < 0.8 ? "(bearish 📉)" : "(balanced)"}`],
          ].map(([k, v]) => (
            <tr key={k}>
              <td style={{ ...S.td, color: T.dim2, width: "160px" }}>{k}</td>
              <td style={{ ...S.td, color: T.white }}>{v}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {/* Recommended orders */}
      <div style={S.sectionTitle}>Recommended Orders</div>
      <table style={{ ...S.table, marginBottom: "12px" }}>
        <tbody>
          {[
            ["Buy order price",    fmtCoins(item.recBuyPrice),  `P${cfg.buyPercentile}, fill ${(item.fillProbBuy*100).toFixed(0)}%`],
            ["Sell offer price",   fmtCoins(item.recSellPrice), `P${cfg.sellPercentile}, fill ${(item.fillProbSell*100).toFixed(0)}%`],
            ["Gross spread",       fmtCoins(item.grossSpread),  `${(item.marginPct*100).toFixed(2)}%`],
            ["Sell tax (1.125%)",  fmtCoins(item.recSellPrice * SELL_TAX), ""],
            ["Net profit / unit",  fmtCoins(item.netProfitPerUnit), `${(item.marginPct*100).toFixed(2)}%`],
          ].map(([k, v, note]) => (
            <tr key={k}>
              <td style={{ ...S.td, color: T.dim2, width: "160px" }}>{k}</td>
              <td style={{ ...S.td, color: T.cyan }}>{v}</td>
              <td style={{ ...S.td, color: T.dim2, fontSize: "10px" }}>{note}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {/* Sizing */}
      <div style={S.sectionTitle}>Position Sizing</div>
      <table style={S.table}>
        <tbody>
          {[
            ["Kelly fraction",      `${(item.kellyFraction * 100).toFixed(2)}%`],
            ["Position (coins)",    fmtCoins(item.positionSizeCoins)],
            ["Final quantity",      item.finalQty.toLocaleString()],
            ["Capital required",    fmtCoins(item.capitalRequired)],
            ["Round-trip fill",     `${(item.fillProbRoundtrip * 100).toFixed(1)}%`],
            ["Expected profit",     fmtCoins(item.expectedProfit)],
            ["Profit/slot/day",     fmtCoins(item.profitPerSlotPerDay)],
          ].map(([k, v]) => (
            <tr key={k}>
              <td style={{ ...S.td, color: T.dim2, width: "160px" }}>{k}</td>
              <td style={{ ...S.td, color: T.green }}>{v}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ─── WEEKLY OPTIMIZER TAB ─────────────────────────────────────────────────────
function WeeklyOptimizerTab({ cfg, onPortfolioChange }) {
  const [status, setStatus]       = useState("idle"); // idle | running | done | error
  const [log, setLog]             = useState([]);
  const [portfolio, setPortfolio] = useState([]);
  const [allValid, setAllValid]   = useState([]);
  const [skipped, setSkipped]     = useState([]);
  const [selectedItem, setSelectedItem] = useState(null);
  const [progress, setProgress]   = useState({ step: 0, total: 0, label: "" });
  const cancelRef = useRef(false);

  const addLog = (text, color = T.dim2) =>
    setLog(prev => [...prev, { text, color }]);

  const run = useCallback(async () => {
    cancelRef.current = false;
    setStatus("running");
    setLog([]);
    setPortfolio([]);
    setAllValid([]);
    setSkipped([]);
    setSelectedItem(null);

    try {
      // Step 1: Fetch Hypixel bulk
      addLog("► [1/4] Fetching Hypixel Bazaar snapshot...", T.cyan);
      const products = await fetchBazaar();
      const allTags  = Object.keys(products);
      addLog(`  ${allTags.length} items fetched`, T.green);

      // Step 2: Pre-filter
      addLog("\n► [2/4] Pre-filtering candidates...", T.cyan);
      const candidates = [];
      for (const [tag, qs] of Object.entries(products)) {
        if (cfg.blacklist.includes(tag)) continue;
        const ibc  = parseFloat(qs.buyPrice  || 0);
        const isr  = parseFloat(qs.sellPrice || 0);
        const bmw  = parseInt(qs.buyMovingWeek || 0);
        if (!ibc || !isr || ibc < cfg.minPrice) continue;
        const rawGap   = ibc - isr;
        const roughNet = rawGap - ibc * SELL_TAX;
        const mrgPct   = roughNet / ibc * 100;
        const isWhale  = roughNet >= cfg.whaleMargn;
        if (isWhale) {
          if (bmw < cfg.whaleMinVolume || roughNet <= 0) continue;
        } else {
          if (bmw < cfg.minWeeklyVolume) continue;
          if (mrgPct < cfg.minMarginPct) continue;
        }
        const capped = Math.min(roughNet, 50000);
        const score  = isWhale ? 1e15 + roughNet : capped * Math.sqrt(Math.max(bmw, 1));
        candidates.push({ score, tag, qs });
      }
      candidates.sort((a, b) => b.score - a.score);
      const top = candidates.slice(0, 200);
      addLog(`  ${top.length} candidates pass pre-filter (price ≥ ${fmtCoins(cfg.minPrice)}, margin ≥ ${cfg.minMarginPct}%)`, T.green);
      addLog(`  Whale threshold: spread ≥ ${fmtCoins(cfg.whaleMargn)} (volume-exempt)`, T.dim2);

      // Step 3: Fetch histories
      addLog(`\n► [3/4] Fetching 7-day histories for ${top.length} candidates...`, T.cyan);
      setProgress({ step: 0, total: top.length, label: "Fetching histories" });
      const enriched = [];
      for (let i = 0; i < top.length; i++) {
        if (cancelRef.current) { addLog("  Cancelled.", T.yellow); setStatus("idle"); return; }
        const { tag, qs } = top[i];
        const history = await fetchHistory7d(tag);
        if (i % 10 === 0 || i === top.length - 1)
          addLog(`  [${i + 1}/${top.length}]  ${tag}  (${history.length} pts)`, T.dim);
        if (history.length >= cfg.minHistoryPoints)
          enriched.push({ tag, qs, history });
        setProgress({ step: i + 1, total: top.length, label: tag });
        await sleep(cfg.requestDelay);
      }
      addLog(`  ${enriched.length} items with sufficient history (≥${cfg.minHistoryPoints} pts)`, T.green);

      // Step 4: Analyse
      addLog("\n► [4/4] Running analysis pipeline...", T.cyan);
      const valid = [], skipList = [];
      for (const { tag, qs, history } of enriched) {
        const result = analyzeItem(tag, qs, history, cfg);
        if (result.skip) skipList.push({ tag, reason: result.skip });
        else             valid.push(result);
      }
      addLog(`  ${valid.length} items passed full analysis`, T.green);
      addLog(`  ${skipList.length} items skipped`, T.dim2);

      // Step 5: Build portfolio
      const pf = buildPortfolio(valid, cfg);
      const totalCapital = pf.reduce((s, i) => s + i.capitalRequired, 0);
      const totalProfit  = pf.reduce((s, i) => s + i.expectedProfit,  0);
      const slotsUsed    = pf.length * 2;
      const annualRoi    = (totalProfit / cfg.bankroll) * (365 / cfg.cycleDays) * 100;

      addLog("\n══════════════════════════════════════", T.white);
      addLog(`  ${slotsUsed}/${cfg.totalSlots} slots used`, T.white);
      addLog(`  Capital deployed: ${fmtCoins(totalCapital)} (${(totalCapital / cfg.bankroll * 100).toFixed(1)}%)`, T.white);
      addLog(`  Est. profit this cycle: ${fmtCoins(totalProfit)}`, T.green);
      addLog(`  Annualized ROI: ~${annualRoi.toFixed(0)}%`, T.green);
      addLog("══════════════════════════════════════", T.white);

      setPortfolio(pf);
      setAllValid(valid);
      setSkipped(skipList);
      setStatus("done");
      if (onPortfolioChange) onPortfolioChange(pf);
    } catch (e) {
      addLog("ERROR: " + e.message, T.red);
      setStatus("error");
    }
  }, [cfg]);

  const totalCapital  = portfolio.reduce((s, i) => s + i.capitalRequired, 0);
  const totalProfit   = portfolio.reduce((s, i) => s + i.expectedProfit,  0);
  const slotsUsed     = portfolio.length * 2;
  const annualRoi     = totalProfit > 0
    ? (totalProfit / cfg.bankroll) * (365 / cfg.cycleDays) * 100 : 0;

  return (
    <div style={{ display: "flex", gap: "0" }}>
      {/* Main content */}
      <div style={{ flex: 1, minWidth: 0 }}>

        {/* Controls */}
        <div style={S.card}>
          <div style={{ display: "flex", alignItems: "center", gap: "12px", flexWrap: "wrap" }}>
            <button
              onClick={status === "running" ? () => { cancelRef.current = true; } : run}
              style={S.btn(status === "running" ? T.yellow : T.cyan)}
            >
              {status === "running" ? "⏹ CANCEL" : "▶ RUN OPTIMIZER"}
            </button>
            {status === "running" && (
              <div style={{ flex: 1, minWidth: "200px" }}>
                <div style={{ color: T.dim2, fontSize: "10px", marginBottom: "4px" }}>
                  {progress.label} ({progress.step}/{progress.total})
                </div>
                <div style={{ background: T.border, height: "4px", borderRadius: "2px" }}>
                  <div style={S.progressBar(progress.total ? progress.step / progress.total * 100 : 0, T.cyan)} />
                </div>
              </div>
            )}
            {status === "done" && (
              <span style={{ color: T.green, fontSize: "11px" }}>
                ✓ Done — {slotsUsed}/{cfg.totalSlots} slots · {fmtCoins(totalCapital)} deployed
              </span>
            )}
          </div>
        </div>

        {/* Summary row (only when done) */}
        {status === "done" && (
          <div style={S.row}>
            {[
              ["Slots Used",     `${slotsUsed} / ${cfg.totalSlots}`,     T.cyan],
              ["Capital Out",    fmtCoins(totalCapital),                  T.white],
              ["Reserve",        fmtCoins(cfg.bankroll - totalCapital),   T.dim2],
              ["Est. Profit",    fmtCoins(totalProfit),                   T.green],
              ["Annualized ROI", `~${annualRoi.toFixed(0)}%`,             T.green],
              ["Items Valid",    allValid.length,                         T.cyan],
              ["Items Skipped",  skipped.length,                          T.dim2],
            ].map(([label, value, color]) => (
              <div key={label} style={S.statBox}>
                <div style={S.statLabel}>{label}</div>
                <div style={{ ...S.statValue, color, fontSize: "16px" }}>{value}</div>
              </div>
            ))}
          </div>
        )}

        {/* Progress log (while running or idle) */}
        {(status === "idle" || status === "running") && (
          <div style={S.card}>
            <div style={S.sectionTitle}>Run Log</div>
            <ProgressLog lines={log} />
          </div>
        )}

        {/* Order Sheet table — always visible, empty slots shown as dashes */}
        {(status === "done" || status === "idle") && (
          <div style={S.card}>
            <div style={S.sectionTitle}>
              Order Sheet — {new Date().toLocaleString()}
            </div>
            <div style={{ overflowX: "auto" }}>
              <table style={S.table}>
                <thead>
                  <tr>
                    {["Sl","Item","Act","Price","Qty","Fill","~Days","Margin/Unit","Est. Profit","$/Slot/Day","Flags"].map(h => (
                      <th key={h} style={S.th}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {/* Filled slots */}
                  {portfolio.map((item, idx) => {
                    const rowStyle = () => ({
                      ...S.td,
                      background: selectedItem?.tag === item.tag ? T.surface2 + "88" : "transparent",
                      cursor: "pointer",
                    });
                    const slotBuy  = idx * 2 + 1;
                    const slotSell = idx * 2 + 2;
                    const flags = [
                      item.isMeanReverting && { text: "↺", title: "Mean-reverting",  color: T.cyan },
                      item.trendingFlag    && { text: "↗", title: "Trending",        color: T.yellow },
                      item.priceAnomaly    && { text: "⚠", title: "Price anomaly",   color: T.yellow },
                      item.isWhale         && { text: "🐳", title: "Whale",          color: T.white },
                    ].filter(Boolean);

                    return [
                      // BUY row
                      <tr key={`${item.tag}-buy`} onClick={() => setSelectedItem(selectedItem?.tag === item.tag ? null : item)}>
                        <td style={rowStyle()}><span style={{ color: T.dim2 }}>{slotBuy}</span></td>
                        <td style={rowStyle()}>
                          <span style={{ color: T.white, fontWeight: "bold" }}>{item.displayName.slice(0, 24)}</span>
                        </td>
                        <td style={rowStyle()}><span style={S.badge(T.green)}>BUY</span></td>
                        <td style={{ ...rowStyle(), color: T.white, textAlign: "right" }}>{fmtCoins(item.recBuyPrice)}</td>
                        <td style={{ ...rowStyle(), color: T.white, textAlign: "right" }}>{item.finalQty.toLocaleString()}</td>
                        <td style={rowStyle()}><FillBar pct={item.fillProbBuy * 100} /></td>
                        <td style={{ ...rowStyle(), color: T.dim2, textAlign: "right" }}>{item.fillDaysBuy}d</td>
                        <td style={{ ...rowStyle(), color: T.dim }}> — </td>
                        <td style={{ ...rowStyle(), color: T.dim }}> — </td>
                        <td style={{ ...rowStyle(), color: T.dim }}> — </td>
                        <td style={rowStyle()}>
                          <div style={{ display: "flex", gap: "3px" }}>
                            {flags.map((f, fi) => (
                              <span key={fi} title={f.title} style={{ color: f.color, cursor: "default" }}>{f.text}</span>
                            ))}
                          </div>
                        </td>
                      </tr>,
                      // SELL row
                      <tr key={`${item.tag}-sell`} onClick={() => setSelectedItem(selectedItem?.tag === item.tag ? null : item)}>
                        <td style={rowStyle()}><span style={{ color: T.dim2 }}>{slotSell}</span></td>
                        <td style={rowStyle()}>
                          <span style={{ color: T.dim2 }}>{item.displayName.slice(0, 24)}</span>
                        </td>
                        <td style={rowStyle()}><span style={S.badge(T.red)}>SELL</span></td>
                        <td style={{ ...rowStyle(), color: T.white, textAlign: "right" }}>{fmtCoins(item.recSellPrice)}</td>
                        <td style={{ ...rowStyle(), color: T.dim2, textAlign: "right" }}>{item.finalQty.toLocaleString()}</td>
                        <td style={rowStyle()}><FillBar pct={item.fillProbSell * 100} /></td>
                        <td style={{ ...rowStyle(), color: T.dim2, textAlign: "right" }}>{item.fillDaysSell}d</td>
                        <td style={{ ...rowStyle(), color: T.cyan, textAlign: "right" }}>{fmtCoins(item.netProfitPerUnit)}</td>
                        <td style={{ ...rowStyle(), color: T.green, textAlign: "right" }}>{fmtCoins(item.expectedProfit)}</td>
                        <td style={{ ...rowStyle(), color: T.green, textAlign: "right" }}>{fmtCoins(item.profitPerSlotPerDay)}</td>
                        <td style={rowStyle()} />
                      </tr>,
                    ];
                  })}
                  {/* Empty slots — pad to totalSlots */}
                  {Array.from({ length: Math.max(0, cfg.totalSlots - portfolio.length * 2) }, (_, i) => {
                    const slotNum = portfolio.length * 2 + i + 1;
                    const emptyTd = { ...S.td, color: T.dim, borderColor: T.border };
                    return (
                      <tr key={`empty-${slotNum}`} style={{ opacity: 0.35 }}>
                        <td style={emptyTd}>{slotNum}</td>
                        <td style={emptyTd}>—</td>
                        <td style={emptyTd}>—</td>
                        <td style={{ ...emptyTd, textAlign: "right" }}>—</td>
                        <td style={{ ...emptyTd, textAlign: "right" }}>—</td>
                        <td style={emptyTd}>—</td>
                        <td style={{ ...emptyTd, textAlign: "right" }}>—</td>
                        <td style={{ ...emptyTd, textAlign: "right" }}>—</td>
                        <td style={{ ...emptyTd, textAlign: "right" }}>—</td>
                        <td style={{ ...emptyTd, textAlign: "right" }}>—</td>
                        <td style={emptyTd} />
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div style={{ marginTop: "10px", color: T.dim, fontSize: "10px" }}>
              Legend: ↺ mean-reverting &nbsp;⚠ price anomaly &nbsp;↗ trending &nbsp;🐳 whale (volume-exempt) &nbsp;
              · Click any row to open item detail panel
            </div>
          </div>
        )}

        {/* Skipped items */}
        {skipped.length > 0 && status === "done" && (
          <details style={S.card}>
            <summary style={{ color: T.dim2, cursor: "pointer", fontSize: "11px", letterSpacing: "1px" }}>
              SKIPPED ITEMS ({skipped.length})
            </summary>
            <div style={{ marginTop: "10px", maxHeight: "200px", overflowY: "auto" }}>
              {(() => {
                const counts = {};
                skipped.forEach(s => { counts[s.reason] = (counts[s.reason] || 0) + 1; });
                return Object.entries(counts)
                  .sort((a, b) => b[1] - a[1])
                  .map(([reason, count]) => (
                    <div key={reason} style={{ color: T.dim2, fontSize: "11px", padding: "2px 0" }}>
                      <span style={{ color: T.dim, width: "40px", display: "inline-block" }}>{count}×</span>
                      {reason}
                    </div>
                  ));
              })()}
            </div>
          </details>
        )}

        {/* Run log (post-run) */}
        {status === "done" && log.length > 0 && (
          <details style={S.card}>
            <summary style={{ color: T.dim2, cursor: "pointer", fontSize: "11px", letterSpacing: "1px" }}>
              RUN LOG
            </summary>
            <div style={{ marginTop: "10px" }}>
              <ProgressLog lines={log} />
            </div>
          </details>
        )}

      </div>

      {/* Item detail side panel */}
      {selectedItem && (
        <ItemDetailPanel
          item={selectedItem}
          cfg={cfg}
          onClose={() => setSelectedItem(null)}
        />
      )}
    </div>
  );
}

// ─── PORTFOLIO SUMMARY TAB ────────────────────────────────────────────────────
function PortfolioSummaryTab({ portfolio, cfg }) {
  if (!portfolio || portfolio.length === 0) {
    return (
      <div style={{ ...S.card, textAlign: "center", padding: "60px", color: T.dim2 }}>
        Run the Weekly Optimizer first to see portfolio summary.
      </div>
    );
  }

  const totalCapital = portfolio.reduce((s, i) => s + i.capitalRequired, 0);
  const totalProfit  = portfolio.reduce((s, i) => s + i.expectedProfit,  0);
  const slotsUsed    = portfolio.length * 2;
  const annualRoi    = (totalProfit / cfg.bankroll) * (365 / cfg.cycleDays) * 100;
  const reserve      = cfg.bankroll - totalCapital;

  // Pie data: each item + reserve
  const pieData = [
    ...portfolio.map((item, i) => ({
      name:  item.displayName.slice(0, 20),
      value: item.capitalRequired,
      color: PIE_COLORS[i % PIE_COLORS.length],
      profit: item.expectedProfit,
      pct:   item.capitalRequired / cfg.bankroll * 100,
    })),
    { name: "Reserve", value: reserve, color: T.border2, profit: 0, pct: reserve / cfg.bankroll * 100 },
  ];

  // Profit bar chart
  const barData = [...portfolio]
    .sort((a, b) => b.profitPerSlotPerDay - a.profitPerSlotPerDay)
    .map((item, i) => ({
      name:   item.displayName.slice(0, 16),
      profit: parseFloat(item.profitPerSlotPerDay.toFixed(0)),
      fill:   PIE_COLORS[i % PIE_COLORS.length],
    }));

  // Volume ratio distribution
  const bullish  = portfolio.filter(i => i.volumeRatio > 1.2).length;
  const bearish  = portfolio.filter(i => i.volumeRatio < 0.8).length;
  const balanced = portfolio.length - bullish - bearish;

  return (
    <div>
      {/* Summary stats */}
      <div style={S.row}>
        {[
          ["Slots Used",      `${slotsUsed} / ${cfg.totalSlots}`,            T.cyan],
          ["Capital Deployed",`${fmtCoins(totalCapital)} (${(totalCapital/cfg.bankroll*100).toFixed(1)}%)`, T.white],
          ["Reserve",         `${fmtCoins(reserve)} (${(reserve/cfg.bankroll*100).toFixed(1)}%)`,           T.dim2],
          ["Est. Cycle Profit",fmtCoins(totalProfit),                         T.green],
          ["Annualized ROI",  `~${annualRoi.toFixed(0)}%`,                    T.green],
          ["Avg Kelly",       fmtPct(portfolio.reduce((s,i) => s + i.kellyFraction, 0) / portfolio.length), T.cyan],
        ].map(([label, value, color]) => (
          <div key={label} style={S.statBox}>
            <div style={S.statLabel}>{label}</div>
            <div style={{ ...S.statValue, color, fontSize: "15px" }}>{value}</div>
          </div>
        ))}
      </div>

      <div style={{ display: "flex", gap: "16px", flexWrap: "wrap" }}>
        {/* Capital allocation pie */}
        <div style={{ ...S.card, flex: "1", minWidth: "300px" }}>
          <div style={S.sectionTitle}>Capital Allocation</div>
          <ResponsiveContainer width="100%" height={280}>
            <PieChart>
              <Pie data={pieData} dataKey="value" nameKey="name"
                cx="50%" cy="50%" outerRadius={100} innerRadius={50}
                label={({ name, pct }) => pct > 3 ? `${name} ${pct.toFixed(1)}%` : ""}
                labelLine={false}
              >
                {pieData.map((entry, i) => (
                  <Cell key={i} fill={entry.color} stroke={T.surface} strokeWidth={2} />
                ))}
              </Pie>
              <RTooltip
                contentStyle={{ background: T.surface2, border: `1px solid ${T.border2}`, fontSize: "11px", fontFamily: T.font }}
                formatter={(value, name, props) => [
                  `${fmtCoins(value)} (${props.payload.pct.toFixed(1)}%)`,
                  name,
                ]}
              />
            </PieChart>
          </ResponsiveContainer>
        </div>

        {/* Profit/slot/day bar */}
        <div style={{ ...S.card, flex: "1", minWidth: "300px" }}>
          <div style={S.sectionTitle}>Profit / Slot / Day (ranked)</div>
          <ResponsiveContainer width="100%" height={280}>
            <BarChart data={barData} layout="vertical"
              margin={{ top: 0, right: 20, left: 60, bottom: 0 }}>
              <XAxis type="number" tick={{ fill: T.dim2, fontSize: 9 }}
                tickFormatter={v => fmtCoins(v)} />
              <YAxis type="category" dataKey="name" tick={{ fill: T.dim2, fontSize: 9 }} width={60} />
              <CartesianGrid stroke={T.border} strokeDasharray="2 4" horizontal={false} />
              <RTooltip
                contentStyle={{ background: T.surface2, border: `1px solid ${T.border2}`, fontSize: "11px" }}
                formatter={v => [fmtCoins(v), "$/slot/day"]}
              />
              <Bar dataKey="profit" radius={[0, 2, 2, 0]}>
                {barData.map((entry, i) => <Cell key={i} fill={entry.fill} />)}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>

      {/* Portfolio table */}
      <div style={S.card}>
        <div style={S.sectionTitle}>Position Detail</div>
        <div style={{ overflowX: "auto" }}>
          <table style={S.table}>
            <thead>
              <tr>
                {["Item","Capital","% of BR","Qty","Buy @","Sell @","Net/Unit","Est. Profit","Fill RT%","$/Slot/Day","Kelly","Flags"].map(h => (
                  <th key={h} style={S.th}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {portfolio.map((item, i) => {
                const flags = [
                  item.isMeanReverting && "↺",
                  item.trendingFlag    && "↗",
                  item.priceAnomaly    && "⚠",
                  item.isWhale         && "🐳",
                ].filter(Boolean).join(" ");
                return (
                  <tr key={item.tag}>
                    <td style={{ ...S.td, color: T.white }}>
                      <span style={{ display: "inline-block", width: "8px", height: "8px",
                        background: PIE_COLORS[i % PIE_COLORS.length], borderRadius: "50%",
                        marginRight: "6px", verticalAlign: "middle" }} />
                      {item.displayName.slice(0, 22)}
                    </td>
                    <td style={{ ...S.td, textAlign: "right", color: T.cyan }}>{fmtCoins(item.capitalRequired)}</td>
                    <td style={{ ...S.td, textAlign: "right", color: T.dim2 }}>{(item.capitalRequired / cfg.bankroll * 100).toFixed(1)}%</td>
                    <td style={{ ...S.td, textAlign: "right" }}>{item.finalQty.toLocaleString()}</td>
                    <td style={{ ...S.td, textAlign: "right", color: T.green }}>{fmtCoins(item.recBuyPrice)}</td>
                    <td style={{ ...S.td, textAlign: "right", color: T.red }}>{fmtCoins(item.recSellPrice)}</td>
                    <td style={{ ...S.td, textAlign: "right", color: T.cyan }}>{fmtCoins(item.netProfitPerUnit)}</td>
                    <td style={{ ...S.td, textAlign: "right", color: T.green }}>{fmtCoins(item.expectedProfit)}</td>
                    <td style={S.td}><FillBar pct={item.fillProbRoundtrip * 100} /></td>
                    <td style={{ ...S.td, textAlign: "right", color: T.green }}>{fmtCoins(item.profitPerSlotPerDay)}</td>
                    <td style={{ ...S.td, textAlign: "right", color: T.dim2 }}>{(item.kellyFraction * 100).toFixed(1)}%</td>
                    <td style={{ ...S.td, color: T.cyan }}>{flags}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Volume signal breakdown */}
      <div style={S.card}>
        <div style={S.sectionTitle}>Demand Signal Distribution</div>
        <div style={{ display: "flex", gap: "16px" }}>
          {[
            ["Bullish (vol ratio > 1.2)", bullish,  T.green,  "More buyers than sellers"],
            ["Balanced (0.8 – 1.2)",      balanced, T.cyan,   "Normal conditions"],
            ["Bearish (vol ratio < 0.8)", bearish,  T.yellow, "More sellers than buyers"],
          ].map(([label, count, color, sub]) => (
            <div key={label} style={{ ...S.statBox, flex: 1 }}>
              <div style={S.statLabel}>{label}</div>
              <div style={{ ...S.statValue, color, fontSize: "22px" }}>{count}</div>
              <div style={{ color: T.dim2, fontSize: "9px", marginTop: "2px" }}>{sub}</div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

// ─── SETTINGS TAB ─────────────────────────────────────────────────────────────
function SettingsTab({ cfg, onCfgChange }) {
  const set = (key, val) => onCfgChange({ ...cfg, [key]: val });

  const fields = [
    {
      group: "Portfolio",
      params: [
        { key: "bankroll",          label: "Bankroll (coins)",           type: "number", min: 1000000, max: 5000000000, step: 1000000 },
        { key: "totalSlots",        label: "Total Order Slots",          type: "number", min: 1,         max: 200,           step: 1 },
        { key: "cycleDays",         label: "Cycle Length (days)",        type: "number", min: 1,         max: 30,            step: 1 },
        { key: "capitalReservePct", label: "Capital Reserve %",          type: "pct",    min: 0,         max: 0.50,          step: 0.01 },
        { key: "maxPositionPct",    label: "Max Single Position %",      type: "pct",    min: 0.01,      max: 0.50,          step: 0.01 },
      ],
    },
    {
      group: "Filters",
      params: [
        { key: "minPrice",          label: "Min Item Price (coins)",     type: "number", min: 1,         max: 100000,       step: 100 },
        { key: "minWeeklyVolume",   label: "Min Weekly Volume",          type: "number", min: 100,       max: 1000000,     step: 1000 },
        { key: "minMarginPct",      label: "Min Margin %",               type: "number", min: 0.1,       max: 50,            step: 0.5 },
        { key: "whaleMargn",        label: "Whale Margin Threshold (coins)", type: "number", min: 10000, max: 100000000,  step: 100000 },
        { key: "whaleMinVolume",    label: "Whale Min Weekly Volume",    type: "number", min: 1,         max: 10000,        step: 10 },
        { key: "minHistoryPoints",  label: "Min History Data Points",    type: "number", min: 10,        max: 200,           step: 5 },
      ],
    },
    {
      group: "Pricing",
      params: [
        { key: "buyPercentile",     label: "Buy Order Percentile",       type: "number", min: 1,  max: 49,  step: 1 },
        { key: "sellPercentile",    label: "Sell Offer Percentile",      type: "number", min: 51, max: 99,  step: 1 },
        { key: "outlierTrimPct",    label: "Outlier Trim %",             type: "number", min: 0,  max: 10,  step: 0.5 },
        { key: "bollingerWidth",    label: "Bollinger Band Width (σ)",   type: "number", min: 1,  max: 5,   step: 0.1 },
      ],
    },
    {
      group: "Sizing & Fill",
      params: [
        { key: "kellyMultiplier",   label: "Kelly Multiplier (1=full)",  type: "number", min: 0.1, max: 1.0, step: 0.05 },
        { key: "competitionFactor", label: "Competition Factor",         type: "number", min: 0.05, max: 1.0, step: 0.05 },
        { key: "maxVolumeFraction", label: "Max Volume Fraction",        type: "number", min: 0.01, max: 1.0, step: 0.01 },
        { key: "requestDelay",      label: "API Request Delay (ms)",     type: "number", min: 100, max: 2000, step: 50 },
      ],
    },
    {
      group: "Blacklist",
      params: [
        { key: "blacklist", label: "Blacklisted Item Tags (comma-separated)", type: "text" },
      ],
    },
  ];

  return (
    <div>
      <div style={{ display: "flex", gap: "16px", flexWrap: "wrap", alignItems: "flex-start" }}>
        {fields.map(({ group, params }) => (
          <div key={group} style={{ ...S.card, flex: "1", minWidth: "280px" }}>
            <div style={S.sectionTitle}>{group}</div>
            {params.map(({ key, label, type, min, max, step }) => {
              const val = cfg[key];
              const displayVal = type === "pct" ? (val * 100).toFixed(0) : val;
              return (
                <div key={key} style={{ marginBottom: "14px" }}>
                  <label style={S.label}>
                    {label}
                    <span style={{ color: T.cyan, marginLeft: "8px" }}>
                      {type === "pct" ? `${displayVal}%` : type === "text" ? "" : typeof val === "number" ? (key === "bankroll" || key === "whaleMargn" ? fmtCoins(val) : val) : val}
                    </span>
                  </label>
                  {type === "text" ? (
                    <input
                      style={S.input}
                      value={Array.isArray(val) ? val.join(", ") : val}
                      onChange={e => {
                        const raw = e.target.value;
                        set(key, raw.split(",").map(s => s.trim().toUpperCase()).filter(Boolean));
                      }}
                    />
                  ) : (
                    <>
                      <input
                        type="range"
                        min={type === "pct" ? min * 100 : min}
                        max={type === "pct" ? max * 100 : max}
                        step={type === "pct" ? step * 100 : step}
                        value={type === "pct" ? val * 100 : val}
                        onChange={e => {
                          const n = parseFloat(e.target.value);
                          set(key, type === "pct" ? n / 100 : n);
                        }}
                        style={{ width: "100%", accentColor: T.cyan, cursor: "pointer" }}
                      />
                      <input
                        type="number"
                        min={type === "pct" ? min * 100 : min}
                        max={type === "pct" ? max * 100 : max}
                        step={type === "pct" ? step * 100 : step}
                        value={type === "pct" ? val * 100 : val}
                        onChange={e => {
                          const n = parseFloat(e.target.value);
                          if (!isNaN(n)) set(key, type === "pct" ? n / 100 : n);
                        }}
                        style={{ ...S.input, width: "100px", marginTop: "4px" }}
                      />
                    </>
                  )}
                </div>
              );
            })}
          </div>
        ))}
      </div>

      {/* Reset button */}
      <div style={{ marginTop: "8px" }}>
        <button
          onClick={() => onCfgChange({ ...DEFAULT_CFG })}
          style={S.btn(T.yellow)}
        >
          ↺ RESET TO DEFAULTS
        </button>
      </div>
    </div>
  );
}

// ─── FLIP FINDER STUB ─────────────────────────────────────────────────────────
function FlipFinderTab() {
  return (
    <div style={{ ...S.card, padding: "40px", textAlign: "center" }}>
      <div style={{ color: T.cyan, fontSize: "13px", marginBottom: "8px" }}>FLIP FINDER</div>
      <div style={{ color: T.dim2, fontSize: "12px" }}>
        Real-time arbitrage scanner (instant buy → instant sell).<br />
        Powered by <code style={{ color: T.cyan }}>bazaar.py</code> — coming soon in this dashboard.
      </div>
    </div>
  );
}

function SignalsTab() {
  return (
    <div style={{ ...S.card, padding: "40px", textAlign: "center" }}>
      <div style={{ color: T.cyan, fontSize: "13px", marginBottom: "8px" }}>SIGNALS</div>
      <div style={{ color: T.dim2, fontSize: "12px" }}>
        RSI / MACD / SMA technical indicator signals.<br />
        Powered by <code style={{ color: T.cyan }}>bazaar.py</code> — coming soon in this dashboard.
      </div>
    </div>
  );
}

function FullMarketTab() {
  return (
    <div style={{ ...S.card, padding: "40px", textAlign: "center" }}>
      <div style={{ color: T.cyan, fontSize: "13px", marginBottom: "8px" }}>FULL MARKET</div>
      <div style={{ color: T.dim2, fontSize: "12px" }}>
        Complete Bazaar item browser with live prices and volume.<br />
        Coming soon in this dashboard.
      </div>
    </div>
  );
}

// ─── ROOT APP ─────────────────────────────────────────────────────────────────
function App() {
  const [activeTab, setActiveTab]   = useState("optimizer");
  const [cfg, setCfg]               = useState({ ...DEFAULT_CFG });
  const [portfolio, setPortfolio]   = useState([]);

  const TABS = [
    { id: "optimizer",  label: "⚗ WEEKLY OPTIMIZER" },
    { id: "portfolio",  label: "◈ PORTFOLIO" },
    { id: "settings",   label: "⚙ SETTINGS" },
    { id: "flipfinder", label: "⚡ FLIP FINDER" },
    { id: "signals",    label: "~ SIGNALS" },
    { id: "market",     label: "▦ FULL MARKET" },
  ];

  return (
    <div style={S.page}>
      {/* Top bar */}
      <div style={S.topBar}>
        <div style={S.logo}>◈ SKYBLOCK BAZAAR</div>
        <div style={S.tabs}>
          {TABS.map(t => (
            <button key={t.id} onClick={() => setActiveTab(t.id)} style={S.tab(activeTab === t.id)}>
              {t.label}
            </button>
          ))}
        </div>
        <div style={{ marginLeft: "auto", color: T.dim, fontSize: "10px" }}>
          {new Date().toLocaleTimeString()}
        </div>
      </div>

      {/* Content */}
      <div style={S.content}>
        {activeTab === "optimizer"  && (
          <WeeklyOptimizerTab
            cfg={cfg}
            onPortfolioChange={setPortfolio}
          />
        )}
        {activeTab === "portfolio"  && <PortfolioSummaryTab portfolio={portfolio} cfg={cfg} />}
        {activeTab === "settings"   && <SettingsTab cfg={cfg} onCfgChange={setCfg} />}
        {activeTab === "flipfinder" && <FlipFinderTab />}
        {activeTab === "signals"    && <SignalsTab />}
        {activeTab === "market"     && <FullMarketTab />}
      </div>
    </div>
  );
}
