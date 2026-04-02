#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════════╗
║  SKYBLOCK BAZAAR — WEEKLY BATCH TRADING OPTIMIZER                    ║
║  Quantitative order-sheet generator for passive buy/sell strategies  ║
║                                                                      ║
║  Usage:  python weekly_optimizer.py [options]                        ║
║  Data:   Hypixel Bazaar API + sky.coflnet.com history API            ║
║  No API key required.                                                ║
╚══════════════════════════════════════════════════════════════════════╝

Core logic:
  1. Fetch all ~500 Bazaar items from Hypixel (one bulk call)
  2. Pre-filter down to serious candidates
  3. Fetch 7-day price history from Coflnet for each candidate
  4. Run: outlier trim → quantile stats → mean-reversion check →
          Bollinger bands → optimal pricing → fill probability →
          Kelly sizing → slot-efficiency ranking → portfolio construction
  5. Print order sheet + optional CSV export

Tax note (verified against Hypixel wiki):
  - Buy orders that fill: you pay EXACTLY your bid price. No tax on the buyer.
  - Sell offers that fill: you receive your ask price MINUS 1.125%.
  So round-trip tax = 1.125% on the sell side only.
"""

import argparse
import csv
import json
import math
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

import requests

# ─── ANSI COLORS ─────────────────────────────────────────────────────────────
RESET  = "\033[0m"
BOLD   = "\033[1m"
DIM    = "\033[2m"
CYAN   = "\033[36m"
GREEN  = "\033[92m"
RED    = "\033[91m"
YELLOW = "\033[33m"
WHITE  = "\033[97m"

# ─── DEFAULTS ────────────────────────────────────────────────────────────────
DEFAULTS = {
    "bankroll":           500_000_000,
    "total_slots":        48,
    "cycle_days":         5,
    "min_price":          400.0,
    "min_weekly_volume":  40_000,
    "min_margin_pct":     10.0,    # minimum net margin as % of buy price
    "whale_margin":       6_700_000.0,  # bypass volume filter if spread exceeds this
    "whale_min_volume":   50,      # whale items still need at least this much weekly vol
    "buy_percentile":     15,
    "sell_percentile":    85,
    "kelly_multiplier":   0.5,
    "max_position_pct":   0.15,
    "capital_reserve_pct":0.20,
    "outlier_trim_pct":   2.0,
    "bollinger_width":    2.5,
    "competition_factor": 0.3,
    "max_volume_fraction":0.25,
    "min_history_points": 30,
    "request_delay":      0.25,
    "blacklist":          [],
}

# Tax: only sell side pays 1.125%
SELL_TAX = 0.01125


# ─── DATA CLASSES ─────────────────────────────────────────────────────────────
@dataclass
class Config:
    bankroll:            float
    total_slots:         int
    cycle_days:          int
    min_price:           float
    min_weekly_volume:   int
    min_margin_pct:      float   # minimum net margin as % of buy price (e.g. 10.0 = 10%)
    whale_margin:        float   # coin spread threshold — bypass volume filter if exceeded
    whale_min_volume:    int     # whale items still need at least this weekly volume
    buy_percentile:      int
    sell_percentile:     int
    kelly_multiplier:    float
    max_position_pct:    float
    capital_reserve_pct: float
    outlier_trim_pct:    float
    bollinger_width:     float
    competition_factor:  float
    max_volume_fraction: float
    min_history_points:  int
    request_delay:       float
    blacklist:           list

    @property
    def deployable_capital(self) -> float:
        return self.bankroll * (1.0 - self.capital_reserve_pct)


@dataclass
class HistoryPoint:
    """One snapshot from the Coflnet history API."""
    timestamp: str
    # Coflnet naming (same inverted convention as Hypixel):
    #   buy  = top buy order = price you RECEIVE when instant-selling
    #   sell = top sell order = price you PAY when instant-buying
    receive_price: float   # was "buy"  in raw JSON
    cost_price:    float   # was "sell" in raw JSON
    buy_volume:    int
    sell_volume:   int


@dataclass
class ItemAnalysis:
    """Full analysis result for one Bazaar item."""
    tag: str

    # ── Raw snapshot from Hypixel ──────────────────────────────────────
    # From the PLAYER's perspective:
    instant_buy_cost:    float   # what you PAY to instant-buy  (Hypixel buyPrice)
    instant_sell_revenue:float   # what you GET from instant-sell (Hypixel sellPrice)
    buy_moving_week:     int     # total buy-side volume last 7d
    sell_moving_week:    int     # total sell-side volume last 7d
    buy_orders:          int
    sell_orders:         int

    # ── History ────────────────────────────────────────────────────────
    history: list = field(default_factory=list)  # List[HistoryPoint]

    # ── Stats on trimmed cost_prices (what you pay to buy) ─────────────
    cost_mean:   float = 0.0
    cost_median: float = 0.0
    cost_std:    float = 0.0
    cost_p10:    float = 0.0
    cost_p15:    float = 0.0
    cost_p20:    float = 0.0
    cost_p25:    float = 0.0

    # ── Stats on trimmed receive_prices (what you get when selling) ─────
    recv_mean:   float = 0.0
    recv_median: float = 0.0
    recv_std:    float = 0.0
    recv_p75:    float = 0.0
    recv_p80:    float = 0.0
    recv_p85:    float = 0.0
    recv_p90:    float = 0.0

    # ── Bollinger bands (on mid-price) ──────────────────────────────────
    mid_mean:      float = 0.0
    mid_std:       float = 0.0
    bollinger_upper: float = 0.0
    bollinger_lower: float = 0.0

    # ── Mean reversion ──────────────────────────────────────────────────
    median_crossings: int   = 0
    directional_bias: float = 0.0   # (last - first) / first
    is_mean_reverting: bool = False
    trending_flag:     bool = False

    # ── Volume / demand ─────────────────────────────────────────────────
    volume_ratio:          float = 1.0
    volume_balance_factor: float = 1.0
    demand_score:          float = 0.0

    # ── Anomaly ─────────────────────────────────────────────────────────
    price_anomaly: bool = False

    # ── Recommended prices ──────────────────────────────────────────────
    rec_buy_price:  float = 0.0
    rec_sell_price: float = 0.0

    # ── Spread / profit ──────────────────────────────────────────────────
    gross_spread:       float = 0.0
    net_profit_per_unit:float = 0.0  # after sell-side 1.125% tax
    margin_pct:         float = 0.0

    # ── Fill probability ─────────────────────────────────────────────────
    fill_prob_buy:       float = 0.0
    fill_prob_sell:      float = 0.0
    fill_prob_roundtrip: float = 0.0
    fill_days_buy:       float = 0.0
    fill_days_sell:      float = 0.0

    # ── Position sizing ──────────────────────────────────────────────────
    expected_fill_qty:    int   = 0
    kelly_fraction:       float = 0.0
    position_size_coins:  float = 0.0
    final_qty:            int   = 0
    capital_required:     float = 0.0

    # ── Ranking metric ───────────────────────────────────────────────────
    expected_profit:       float = 0.0
    profit_per_slot_per_day: float = 0.0

    # ── Skip reason ──────────────────────────────────────────────────────
    skip_reason: str = ""

    @property
    def display_name(self) -> str:
        return _pretty_name(self.tag)

    @property
    def total_weekly_volume(self) -> int:
        return max(self.buy_moving_week, self.sell_moving_week)


# ─── HELPERS ──────────────────────────────────────────────────────────────────
def _pretty_name(tag: str) -> str:
    """Convert ugly item IDs to readable names."""
    tag = tag.replace("ENCHANTMENT_ULTIMATE_", "").replace("ENCHANTMENT_", "")
    # Roman numeral suffix  (e.g. _1 → I, _5 → V)
    roman = {"1": "I", "2": "II", "3": "III", "4": "IV", "5": "V",
             "6": "VI", "7": "VII", "8": "VIII", "9": "IX", "10": "X"}
    parts = tag.split("_")
    if parts[-1] in roman:
        parts[-1] = roman[parts[-1]]
    return " ".join(p.capitalize() for p in parts)


def fmt_coins(n: float) -> str:
    if n is None:
        return "—"
    if abs(n) >= 1e9:
        return f"{n / 1e9:.2f}B"
    if abs(n) >= 1e6:
        return f"{n / 1e6:.2f}M"
    if abs(n) >= 1e3:
        return f"{n / 1e3:.1f}K"
    return f"{n:,.1f}"


def fmt_num(n: float, decimals: int = 1) -> str:
    if n is None:
        return "—"
    return f"{n:,.{decimals}f}"


def _percentile(data: list, p: float) -> float:
    """Linear-interpolation percentile. data must be sorted."""
    if not data:
        return 0.0
    n = len(data)
    idx = (p / 100) * (n - 1)
    lo = int(idx)
    hi = min(lo + 1, n - 1)
    frac = idx - lo
    return data[lo] + frac * (data[hi] - data[lo])


def _mean(data: list) -> float:
    if not data:
        return 0.0
    return sum(data) / len(data)


def _std(data: list, mean: float = None) -> float:
    if len(data) < 2:
        return 0.0
    m = mean if mean is not None else _mean(data)
    variance = sum((x - m) ** 2 for x in data) / (len(data) - 1)
    return math.sqrt(variance)


def _trim(data: list, pct: float) -> list:
    """Remove top and bottom pct% of values."""
    n = len(data)
    if n < 10:
        return data
    k = max(1, int(n * pct / 100))
    return sorted(data)[k: n - k]


# ─── API CLIENT ───────────────────────────────────────────────────────────────
HYPIXEL_URL  = "https://api.hypixel.net/v2/skyblock/bazaar"
COFLNET_BASE = "https://sky.coflnet.com/api"


class APIClient:
    def __init__(self, request_delay: float = 0.25):
        self.delay = request_delay
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "SkyBlockWeeklyOptimizer/1.0 (educational)",
            "Accept":     "application/json",
        })

    def _get(self, url: str, params: dict = None, retries: int = 3) -> Optional[dict]:
        for attempt in range(retries):
            try:
                resp = self.session.get(url, params=params, timeout=15)
                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code == 429:
                    wait = 2 ** attempt
                    print(f"  {YELLOW}Rate limited, waiting {wait}s...{RESET}")
                    time.sleep(wait)
                    continue
                # Non-200, non-429: skip
                return None
            except requests.RequestException as e:
                if attempt == retries - 1:
                    print(f"  {RED}Request failed ({url}): {e}{RESET}")
                time.sleep(2 ** attempt)
        return None

    def fetch_all_bazaar(self) -> dict:
        """Single bulk call — returns {tag: quick_status dict}."""
        data = self._get(HYPIXEL_URL)
        if not data or not data.get("success"):
            return {}
        products = {}
        for tag, product in data.get("products", {}).items():
            qs = product.get("quick_status", {})
            if qs:
                products[tag] = qs
        return products

    def fetch_history_7d(self, tag: str) -> list:
        """Returns list of HistoryPoint for the past 7 days."""
        end   = datetime.now(timezone.utc)
        start = end - timedelta(days=7)
        url   = f"{COFLNET_BASE}/bazaar/{tag}/history"
        params = {
            "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end":   end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        raw = self._get(url, params=params)
        time.sleep(self.delay)

        if not raw or not isinstance(raw, list):
            return []

        points = []
        for entry in raw:
            # Coflnet: "buy" = receive price, "sell" = cost price
            recv = entry.get("buy",  0.0) or 0.0
            cost = entry.get("sell", 0.0) or 0.0
            if recv <= 0 or cost <= 0:
                continue
            points.append(HistoryPoint(
                timestamp     = entry.get("timestamp", ""),
                receive_price = float(recv),
                cost_price    = float(cost),
                buy_volume    = int(entry.get("buyVolume",  0)),
                sell_volume   = int(entry.get("sellVolume", 0)),
            ))
        return points


# ─── ANALYSIS ENGINE ──────────────────────────────────────────────────────────
class WeeklyOptimizer:

    def __init__(self, cfg: Config):
        self.cfg    = cfg
        self.client = APIClient(cfg.request_delay)

    # ── Step 1: Pre-filter from bulk snapshot ─────────────────────────────────
    def _pre_filter(self, products: dict, max_candidates: int = 200) -> list:
        """
        Return list of ItemAnalysis stubs that pass cheap filters
        (no history needed yet).  Capped at max_candidates to keep
        Coflnet fetch time reasonable (~60-120 seconds).

        Scoring: demand-weighted margin = rough_net × sqrt(volume)
        This replicates BazaarTracker's "Top Demand" ranking.
        Items are sorted by this score; the top max_candidates are kept.
        """
        passing = []
        for tag, qs in products.items():
            if tag in self.cfg.blacklist:
                continue

            # Hypixel naming (market perspective, inverted):
            #   buyPrice  = top SELL order = what player PAYS to instant-buy
            #   sellPrice = top BUY order  = what player RECEIVES from instant-sell
            instant_buy_cost     = float(qs.get("buyPrice",  0) or 0)
            instant_sell_revenue = float(qs.get("sellPrice", 0) or 0)
            buy_moving_week      = int(qs.get("buyMovingWeek",  0) or 0)
            sell_moving_week     = int(qs.get("sellMovingWeek", 0) or 0)

            if instant_buy_cost <= 0 or instant_sell_revenue <= 0:
                continue
            if instant_buy_cost < self.cfg.min_price:
                continue

            # Quick spread check: profit gap after sell-side tax
            raw_gap   = instant_buy_cost - instant_sell_revenue
            rough_net = raw_gap - instant_buy_cost * SELL_TAX
            margin_pct = (rough_net / instant_buy_cost * 100) if instant_buy_cost > 0 else 0.0

            # Two-tier volume + margin filter:
            #   WHALE tier: massive coin spread → bypass normal volume, just need any activity
            #   NORMAL tier: must meet volume threshold AND margin% threshold
            is_whale = rough_net >= self.cfg.whale_margin
            if is_whale:
                if buy_moving_week < self.cfg.whale_min_volume:
                    continue
                if rough_net <= 0:
                    continue
            else:
                if buy_moving_week < self.cfg.min_weekly_volume:
                    continue
                if margin_pct < self.cfg.min_margin_pct:
                    continue

            # Score = demand-weighted margin (BazaarTracker "Top Demand")
            # Whale items get a large fixed score bonus so they always make the top-N cut.
            # Normal items: cap rough_net at 50K so high-margin/low-volume enchantment
            # books don't crowd out liquid mid-tier items. Multiply by sqrt(volume).
            if is_whale:
                score = 1e15 + rough_net  # always ranked above normal items
            else:
                capped_net = min(rough_net, 50_000.0)
                score = capped_net * math.sqrt(max(buy_moving_week, 1))

            passing.append((score, ItemAnalysis(
                tag                  = tag,
                instant_buy_cost     = instant_buy_cost,
                instant_sell_revenue = instant_sell_revenue,
                buy_moving_week      = buy_moving_week,
                sell_moving_week     = sell_moving_week,
                buy_orders           = int(qs.get("buyOrders",  0) or 0),
                sell_orders          = int(qs.get("sellOrders", 0) or 0),
            )))

        # Sort by score descending, take top N
        passing.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in passing[:max_candidates]]

    # ── Step 2: Fetch histories ───────────────────────────────────────────────
    def _fetch_histories(self, candidates: list) -> list:
        """Fetch 7-day history for each candidate; drop those with too few points."""
        enriched = []
        total = len(candidates)
        print(f"\n  Fetching 7-day history for {total} candidates...")
        for i, item in enumerate(candidates, 1):
            item.history = self.client.fetch_history_7d(item.tag)
            pct = i / total * 100
            if i % 10 == 0 or i == total:
                print(f"  {DIM}[{i:3d}/{total}] {pct:5.1f}%  last: {item.tag}{RESET}")
            if len(item.history) >= self.cfg.min_history_points:
                enriched.append(item)
        print(f"  {GREEN}{len(enriched)} items have sufficient history (≥{self.cfg.min_history_points} pts){RESET}")
        return enriched

    # ── Step 3: Full analysis pipeline ───────────────────────────────────────
    def _analyze(self, item: ItemAnalysis) -> bool:
        """
        Run the full pipeline on one item.
        Returns True if item is a valid candidate, False if it should be skipped.
        """
        cfg = self.cfg
        hist = item.history

        # Extract price series
        raw_cost_prices = [h.cost_price    for h in hist]  # what you pay to buy
        raw_recv_prices = [h.receive_price for h in hist]  # what you get selling

        # ── 4.2 Outlier trimming ──────────────────────────────────────────────
        trimmed_costs = _trim(raw_cost_prices, cfg.outlier_trim_pct)
        trimmed_recvs = _trim(raw_recv_prices, cfg.outlier_trim_pct)
        if len(trimmed_costs) < 10 or len(trimmed_recvs) < 10:
            item.skip_reason = "too few points after trimming"
            return False

        sorted_costs = sorted(trimmed_costs)
        sorted_recvs = sorted(trimmed_recvs)

        # ── 4.3 Quantile analysis ─────────────────────────────────────────────
        item.cost_mean   = _mean(trimmed_costs)
        item.cost_std    = _std(trimmed_costs, item.cost_mean)
        item.cost_median = _percentile(sorted_costs, 50)
        item.cost_p10    = _percentile(sorted_costs, 10)
        item.cost_p15    = _percentile(sorted_costs, 15)
        item.cost_p20    = _percentile(sorted_costs, 20)
        item.cost_p25    = _percentile(sorted_costs, 25)

        item.recv_mean   = _mean(trimmed_recvs)
        item.recv_std    = _std(trimmed_recvs, item.recv_mean)
        item.recv_median = _percentile(sorted_recvs, 50)
        item.recv_p75    = _percentile(sorted_recvs, 75)
        item.recv_p80    = _percentile(sorted_recvs, 80)
        item.recv_p85    = _percentile(sorted_recvs, 85)
        item.recv_p90    = _percentile(sorted_recvs, 90)

        # Mid-price stats (for Bollinger bands)
        mid_prices  = [(c + r) / 2 for c, r in zip(trimmed_costs, trimmed_recvs)]
        item.mid_mean = _mean(mid_prices)
        item.mid_std  = _std(mid_prices, item.mid_mean)

        # ── 4.5 Bollinger bands ───────────────────────────────────────────────
        if item.mid_std == 0:
            # Flat price — use ±5% as fallback
            item.mid_std = item.mid_mean * 0.05
        item.bollinger_upper = item.mid_mean + cfg.bollinger_width * item.mid_std
        item.bollinger_lower = item.mid_mean - cfg.bollinger_width * item.mid_std
        if item.bollinger_lower < 0:
            item.bollinger_lower = 0.0

        # ── 4.4 Mean reversion check ──────────────────────────────────────────
        mid_series = [(h.cost_price + h.receive_price) / 2 for h in hist]
        overall_median = _percentile(sorted(mid_series), 50)
        crossings = 0
        for k in range(1, len(mid_series)):
            prev_above = mid_series[k - 1] >= overall_median
            curr_above = mid_series[k]     >= overall_median
            if prev_above != curr_above:
                crossings += 1
        item.median_crossings = crossings

        if len(mid_series) >= 2:
            item.directional_bias = (mid_series[-1] - mid_series[0]) / max(mid_series[0], 1e-9)
        else:
            item.directional_bias = 0.0

        item.trending_flag = abs(item.directional_bias) > 0.15

        if crossings >= 4:
            item.is_mean_reverting = True
        elif crossings <= 1:
            item.skip_reason = f"trending (only {crossings} median crossings)"
            return False
        # 2-3 crossings: include but is_mean_reverting stays False (flagged)

        # ── 4.4b Volume / demand signal ───────────────────────────────────────
        bmw = item.buy_moving_week
        smw = item.sell_moving_week
        if smw > 0:
            item.volume_ratio = bmw / smw
        else:
            item.volume_ratio = 1.0

        vr = item.volume_ratio
        if vr > 1.2:
            item.volume_balance_factor = min(1.3, 1.0 + (vr - 1.2) * 0.5)
        elif vr < 0.8:
            item.volume_balance_factor = min(1.3, 1.0 + (0.8 - vr) * 0.5)
        else:
            item.volume_balance_factor = 1.0

        # ── 4.6 Optimal price calculation ─────────────────────────────────────
        # Buy order: we want to be filled at a low cost, so use lower quantile
        # of historical COST prices (what sellers were willing to accept)
        raw_buy_target  = _percentile(sorted_costs, cfg.buy_percentile)
        raw_sell_target = _percentile(sorted_recvs, cfg.sell_percentile)

        # Clamp to Bollinger bands
        rec_buy  = max(raw_buy_target,  item.bollinger_lower)
        rec_sell = min(raw_sell_target, item.bollinger_upper)

        # Round to 1 decimal
        item.rec_buy_price  = round(rec_buy,  1)
        item.rec_sell_price = round(rec_sell, 1)

        # Validate: buy order must be strictly below sell offer
        if item.rec_buy_price >= item.rec_sell_price:
            item.skip_reason = "recommended buy ≥ sell price"
            return False

        # ── Tax & spread ──────────────────────────────────────────────────────
        # Tax: only sell-side pays 1.125%
        # Total cost  = rec_buy_price       (buy order — no tax on buyer)
        # Net revenue = rec_sell_price × (1 - SELL_TAX)
        item.gross_spread        = item.rec_sell_price - item.rec_buy_price
        sell_tax_amount          = item.rec_sell_price * SELL_TAX
        item.net_profit_per_unit = item.gross_spread - sell_tax_amount
        if item.rec_buy_price > 0:
            item.margin_pct = item.net_profit_per_unit / item.rec_buy_price

        if item.net_profit_per_unit <= 0:
            item.skip_reason = "negative net profit after tax"
            return False
        # Whale items (large coin spread) are exempt from the margin% floor
        is_whale = item.net_profit_per_unit >= cfg.whale_margin
        if not is_whale and item.margin_pct * 100 < cfg.min_margin_pct:
            item.skip_reason = f"margin {item.margin_pct*100:.1f}% < min {cfg.min_margin_pct:.1f}%"
            return False

        # ── Anomaly detection ─────────────────────────────────────────────────
        current_mid = (item.instant_buy_cost + item.instant_sell_revenue) / 2
        if (current_mid > item.bollinger_upper * 1.05 or
                current_mid < item.bollinger_lower * 0.95):
            item.price_anomaly = True

        # ── 4.7 Fill probability ──────────────────────────────────────────────
        # Buy side: what % of historical COST prices were ≤ our buy order?
        # (i.e., how often was the ask at or below our bid in 7 days?)
        buy_hits = sum(1 for c in trimmed_costs if c <= item.rec_buy_price)
        price_prob_buy = buy_hits / len(trimmed_costs)

        # Sell side: what % of historical RECEIVE prices were ≥ our sell offer?
        # (i.e., how often were buyers willing to pay at or above our ask?)
        sell_hits = sum(1 for r in trimmed_recvs if r >= item.rec_sell_price)
        price_prob_sell = sell_hits / len(trimmed_recvs)

        # Volume adequacy — we'll compute after we know fill qty; bootstrap with 1.0
        # and revisit after sizing
        item.fill_prob_buy  = min(price_prob_buy,  1.0)
        item.fill_prob_sell = min(price_prob_sell, 1.0)

        # Adjust for volume imbalance signal
        if item.volume_ratio > 1.2:
            # More buyers → sell offer more likely to fill
            item.fill_prob_sell = min(1.0, item.fill_prob_sell * item.volume_balance_factor)
        elif item.volume_ratio < 0.8:
            # More sellers → buy order more likely to fill
            item.fill_prob_buy = min(1.0, item.fill_prob_buy * item.volume_balance_factor)

        item.fill_prob_roundtrip = item.fill_prob_buy * item.fill_prob_sell

        if item.fill_prob_roundtrip <= 0.0:
            item.skip_reason = "zero fill probability"
            return False

        # Estimated fill time: rough inverse of how often price visits our level
        # i.e., if price is at our level 80% of the time, expect fill in ~1 day
        # if only 20% of the time, expect fill in ~5 × (1/0.2) = ... capped at cycle
        item.fill_days_buy  = min(cfg.cycle_days, (1.0 / max(item.fill_prob_buy,  0.01)) * cfg.cycle_days / len(trimmed_costs) * len(trimmed_costs))
        item.fill_days_sell = min(cfg.cycle_days, (1.0 / max(item.fill_prob_sell, 0.01)) * cfg.cycle_days / len(trimmed_recvs) * len(trimmed_recvs))

        # Simpler: fill_days ≈ cycle_days × (1 - fill_prob)
        item.fill_days_buy  = round(cfg.cycle_days * (1.0 - item.fill_prob_buy  * 0.8), 1)
        item.fill_days_sell = round(cfg.cycle_days * (1.0 - item.fill_prob_sell * 0.8), 1)

        # ── 4.8 Volume-weighted fill quantity ─────────────────────────────────
        # Estimate daily tradeable volume near our target prices
        avg_daily_vol = item.total_weekly_volume / 7.0
        # Volume near our buy price: scale by how competitive the price level is
        daily_vol_at_buy  = avg_daily_vol * item.fill_prob_buy
        daily_vol_at_sell = avg_daily_vol * item.fill_prob_sell
        expected_fill_buy  = int(daily_vol_at_buy  * cfg.cycle_days * cfg.competition_factor)
        expected_fill_sell = int(daily_vol_at_sell * cfg.cycle_days * cfg.competition_factor)
        # Fill qty is limited by both sides
        item.expected_fill_qty = max(1, min(expected_fill_buy, expected_fill_sell))

        # Cap at max_volume_fraction of weekly volume
        vol_cap = int(item.total_weekly_volume * cfg.max_volume_fraction)
        item.expected_fill_qty = min(item.expected_fill_qty, vol_cap)

        # ── 4.9 Kelly Criterion ───────────────────────────────────────────────
        # Kelly formula: f* = (p*b - q) / b
        #
        # Since Bazaar orders are cancellable with full refund, there's no
        # direct loss.  We model the problem as a fractional-Kelly bet on
        # the RETURN RATE of the position, not absolute coin amounts.
        #
        #   p = fill_prob_roundtrip
        #   b = win_rate / loss_rate
        #
        # win_rate  = net_profit_per_unit / rec_buy_price  (ROI per unit)
        # loss_rate = opportunity cost rate per cycle = 0.5%
        #             (what the capital earns doing nothing elsewhere)
        #
        # This keeps b in a sensible range (e.g. a 5% ROI trade with 0.5%
        # opp-cost → b = 10, not millions).

        p = item.fill_prob_roundtrip
        q = 1.0 - p

        win_rate  = item.net_profit_per_unit / max(item.rec_buy_price, 1.0)
        loss_rate = 0.005  # 0.5% opp-cost per cycle
        b = win_rate / loss_rate

        if b <= 0:
            item.skip_reason = "Kelly b ≤ 0"
            return False

        f_star = (p * b - q) / b
        if f_star <= 0:
            item.skip_reason = "negative Kelly fraction (negative EV)"
            return False

        f_half_kelly = f_star * cfg.kelly_multiplier

        # Hard clamp: min 0.5%, max max_position_pct of bankroll
        f_half_kelly = max(0.005, min(f_half_kelly, cfg.max_position_pct))

        item.kelly_fraction      = f_half_kelly
        item.position_size_coins = cfg.bankroll * f_half_kelly

        # Final quantity = min(kelly_qty, expected_fill_qty, vol_cap)
        kelly_qty      = int(item.position_size_coins / item.rec_buy_price)
        item.final_qty = min(kelly_qty, item.expected_fill_qty, vol_cap)
        item.final_qty = max(1, item.final_qty)

        item.capital_required = item.final_qty * item.rec_buy_price

        # Recompute fill probs based on actual final_qty vs available volume
        vol_factor_buy  = min(1.0, (daily_vol_at_buy  * cfg.cycle_days) / max(item.final_qty, 1))
        vol_factor_sell = min(1.0, (daily_vol_at_sell * cfg.cycle_days) / max(item.final_qty, 1))
        item.fill_prob_buy  = min(1.0, item.fill_prob_buy  * vol_factor_buy)
        item.fill_prob_sell = min(1.0, item.fill_prob_sell * vol_factor_sell)
        item.fill_prob_roundtrip = item.fill_prob_buy * item.fill_prob_sell

        # ── 4.10 Slot efficiency ──────────────────────────────────────────────
        item.expected_profit = (
            item.net_profit_per_unit * item.final_qty * item.fill_prob_roundtrip
        )
        slots_used = 2  # 1 buy order + 1 sell offer
        item.profit_per_slot_per_day = item.expected_profit / (slots_used * cfg.cycle_days)

        # Demand score (secondary ranking metric)
        item.demand_score = (
            item.net_profit_per_unit
            * math.sqrt(max(item.buy_moving_week, 1))
            * item.volume_balance_factor
        )

        return True

    # ── Step 4: Portfolio construction ────────────────────────────────────────
    def _build_portfolio(self, analyzed: list) -> list:
        """Greedy slot allocation. Returns list of selected ItemAnalysis."""
        cfg = self.cfg
        # Sort by primary metric descending
        ranked = sorted(analyzed, key=lambda x: x.profit_per_slot_per_day, reverse=True)

        slots_left   = cfg.total_slots
        capital_left = cfg.deployable_capital
        portfolio    = []

        # Minimum position: at least 10,000 coins worth (otherwise slot is wasted)
        MIN_POSITION_COINS = 10_000.0

        for item in ranked:
            slots_needed = 2  # buy + sell
            if slots_left < slots_needed:
                break

            if item.capital_required > capital_left:
                # Try scaling down qty to fit remaining capital
                affordable_qty = int(capital_left / item.rec_buy_price)
                scaled_capital = affordable_qty * item.rec_buy_price
                if affordable_qty < 1 or scaled_capital < MIN_POSITION_COINS:
                    # Too small to be worth a slot — skip, don't break
                    continue
                item.final_qty        = affordable_qty
                item.capital_required = scaled_capital
                item.expected_profit  = (
                    item.net_profit_per_unit * item.final_qty * item.fill_prob_roundtrip
                )
                item.profit_per_slot_per_day = item.expected_profit / (slots_needed * cfg.cycle_days)

            # Final guard: skip if position is too tiny to be meaningful
            if item.capital_required < MIN_POSITION_COINS:
                continue

            portfolio.append(item)
            slots_left   -= slots_needed
            capital_left -= item.capital_required

        return portfolio

    # ─── Main run ─────────────────────────────────────────────────────────────
    def run(self) -> list:
        cfg = self.cfg
        print(f"\n{GREEN}{BOLD}{'═' * 66}{RESET}")
        print(f"{GREEN}{BOLD}  SKYBLOCK BAZAAR — WEEKLY BATCH OPTIMIZER{RESET}")
        print(f"{GREEN}{BOLD}{'═' * 66}{RESET}")
        print(f"  Bankroll:   {fmt_coins(cfg.bankroll)}")
        print(f"  Slots:      {cfg.total_slots}")
        print(f"  Cycle:      {cfg.cycle_days} days")
        print(f"  Deployable: {fmt_coins(cfg.deployable_capital)}  "
              f"({(1-cfg.capital_reserve_pct)*100:.0f}% of bankroll)")
        print(f"  Data: sky.coflnet.com (attribution: https://sky.coflnet.com/data)")

        # 1. Bulk snapshot
        print(f"\n{CYAN}[1/4] Fetching all Bazaar items from Hypixel API...{RESET}")
        products = self.client.fetch_all_bazaar()
        if not products:
            print(f"{RED}  Failed to fetch Hypixel data. Check connection.{RESET}")
            sys.exit(1)
        print(f"  {GREEN}{len(products)} items fetched{RESET}")

        # 2. Pre-filter
        print(f"\n{CYAN}[2/4] Pre-filtering candidates...{RESET}")
        candidates = self._pre_filter(products)
        print(f"  {GREEN}{len(candidates)} candidates pass pre-filter{RESET}")
        print(f"  {DIM}Normal:  price ≥ {cfg.min_price:,.0f}, vol ≥ {cfg.min_weekly_volume:,}, "
              f"margin ≥ {cfg.min_margin_pct:.1f}%{RESET}")
        print(f"  {DIM}Whale:   spread ≥ {fmt_coins(cfg.whale_margin)}, vol ≥ {cfg.whale_min_volume:,} "
              f"(volume filter bypassed){RESET}")

        if not candidates:
            print(f"{RED}  No candidates. Loosen filters.{RESET}")
            sys.exit(1)

        # 3. Fetch histories
        print(f"\n{CYAN}[3/4] Fetching 7-day price histories...{RESET}")
        enriched = self._fetch_histories(candidates)

        if not enriched:
            print(f"{RED}  No items have sufficient history.{RESET}")
            sys.exit(1)

        # 4. Analysis
        print(f"\n{CYAN}[4/4] Running analysis pipeline...{RESET}")
        valid   = []
        skipped = []
        for item in enriched:
            ok = self._analyze(item)
            if ok:
                valid.append(item)
            else:
                skipped.append(item)

        print(f"  {GREEN}{len(valid)} items passed full analysis{RESET}")
        print(f"  {DIM}{len(skipped)} items skipped{RESET}")

        # 5. Portfolio
        portfolio = self._build_portfolio(valid)

        return portfolio, valid, skipped


# ─── OUTPUT FORMATTING ────────────────────────────────────────────────────────
def print_order_sheet(portfolio: list, all_valid: list, cfg: Config):
    if not all_valid and not portfolio:
        print(f"\n{RED}  No items made it into the portfolio.{RESET}")
        return

    # Build display list: top 24 items by profit_per_slot_per_day (= 48 slots).
    # Items the algorithm auto-selected get a ✔ marker; the rest are candidates.
    selected_tags = {i.tag for i in portfolio}
    ranked_all    = sorted(all_valid, key=lambda x: x.profit_per_slot_per_day, reverse=True)
    display       = ranked_all[:24]  # top 24 = 48 slots

    auto_capital = sum(i.capital_required for i in portfolio)
    auto_profit  = sum(i.expected_profit  for i in portfolio)
    auto_slots   = len(portfolio) * 2

    print(f"\n{BOLD}{WHITE}{'═' * 116}{RESET}")
    print(f"{BOLD}{WHITE}  ═══  WEEKLY ORDER SHEET — TOP 24 CANDIDATES (48 SLOTS)  ═══{RESET}")
    print(f"  Cycle: {cfg.cycle_days}d  │  "
          f"Bankroll: {fmt_coins(cfg.bankroll)}  │  "
          f"Auto-selected: {auto_slots}/{cfg.total_slots} slots  │  "
          f"Auto capital: {fmt_coins(auto_capital)} ({auto_capital/cfg.bankroll*100:.1f}%)  │  "
          f"Auto profit: {fmt_coins(auto_profit)}")
    print(f"  {DIM}✔ = auto-selected by algorithm   · = candidate (you decide){RESET}")
    print(f"{'─' * 116}")

    hdr = (f"  {'Sl':>2}  {'S':>1}  {'Item':<26} {'Act':>4}  "
           f"{'Price':>12}  {'Qty':>8}  "
           f"{'Fill%':>5}  {'~Days':>5}  "
           f"{'Margin':>10}  {'Est.Profit':>12}  {'$/Slot/Day':>11}")
    print(f"{BOLD}{CYAN}{hdr}{RESET}")
    print(f"  {'─' * 112}")

    slot_num = 1
    for item in display:
        is_selected = item.tag in selected_tags
        sel_marker  = f"{GREEN}✔{RESET}" if is_selected else f"{DIM}·{RESET}"
        row_dim     = "" if is_selected else DIM

        buy_color  = GREEN if item.fill_prob_buy  >= 0.80 else YELLOW
        sell_color = GREEN if item.fill_prob_sell >= 0.80 else YELLOW
        anomaly    = f" {YELLOW}⚠{RESET}"  if item.price_anomaly else ""
        trend_flag = f" {YELLOW}↗{RESET}"  if item.trending_flag else ""
        mr_flag    = f" {CYAN}↺{RESET}"   if item.is_mean_reverting else ""
        whale_flag = f" {WHITE}🐳{RESET}"  if item.net_profit_per_unit >= cfg.whale_margin else ""

        name = item.display_name[:26]

        buy_row = (f"{row_dim}  {slot_num:>2}  {sel_marker}  {name:<26} {GREEN}BUY{RESET}{row_dim}   "
                   f"{fmt_num(item.rec_buy_price, 1):>12}  "
                   f"{item.final_qty:>8,}  "
                   f"{buy_color}{item.fill_prob_buy*100:>4.0f}%{RESET}{row_dim}  "
                   f"{item.fill_days_buy:>5.1f}  "
                   f"{'—':>10}  {'—':>12}  {'—':>11}{RESET}")
        print(buy_row)

        sell_row = (f"{row_dim}  {slot_num+1:>2}  {sel_marker}  {name:<26} {RED}SELL{RESET}{row_dim}  "
                    f"{fmt_num(item.rec_sell_price, 1):>12}  "
                    f"{item.final_qty:>8,}  "
                    f"{sell_color}{item.fill_prob_sell*100:>4.0f}%{RESET}{row_dim}  "
                    f"{item.fill_days_sell:>5.1f}  "
                    f"{fmt_coins(item.net_profit_per_unit):>10}  "
                    f"{fmt_coins(item.expected_profit):>12}  "
                    f"{fmt_coins(item.profit_per_slot_per_day):>11}"
                    f"{anomaly}{trend_flag}{mr_flag}{whale_flag}{RESET}")
        print(sell_row)
        slot_num += 2

    print(f"{'─' * 116}")

    # Summary (based on auto-selected portfolio)
    annual_roi = (auto_profit / cfg.bankroll) * (365 / cfg.cycle_days) * 100 if auto_profit else 0
    print(f"\n{BOLD}{CYAN}  SUMMARY  {DIM}(auto-selected slots only){RESET}")
    print(f"  Total estimated profit this cycle: {GREEN}{fmt_coins(auto_profit)}{RESET} "
          f"({auto_profit/cfg.bankroll*100:.2f}% of bankroll)")
    print(f"  Annualized ROI ({cfg.cycle_days}-day cycles):    {GREEN}~{annual_roi:.0f}%{RESET}")

    # Best and worst
    by_conf = sorted(portfolio, key=lambda x: x.fill_prob_roundtrip, reverse=True)
    if by_conf:
        best = by_conf[0]
        worst = by_conf[-1]
        print(f"  Highest confidence: {CYAN}{best.display_name}{RESET} "
              f"({best.fill_prob_buy*100:.0f}% buy / {best.fill_prob_sell*100:.0f}% sell)")
        if worst != best:
            print(f"  Lowest confidence:  {YELLOW}{worst.display_name}{RESET} "
                  f"({worst.fill_prob_buy*100:.0f}% buy / {worst.fill_prob_sell*100:.0f}% sell)")

    # Warnings
    anomalies = [i for i in portfolio if i.price_anomaly]
    if anomalies:
        print(f"\n  {YELLOW}⚠  Price anomalies detected (review manually):{RESET}")
        for a in anomalies:
            print(f"     {a.display_name} — current price outside 2.5σ Bollinger band")

    trending = [i for i in portfolio if i.trending_flag]
    if trending:
        print(f"\n  {YELLOW}↗  Trending items (mean reversion less reliable):{RESET}")
        for t in trending:
            bias = t.directional_bias * 100
            print(f"     {t.display_name} — {bias:+.1f}% weekly drift")

    print(f"\n  {DIM}Legend: ↺ = strong mean-reverting  ⚠ = price anomaly  ↗ = trending  🐳 = whale (volume-exempt){RESET}")


def print_detail(item: ItemAnalysis, cfg: Config):
    """Full per-item analysis view (--detail flag)."""
    print(f"\n{BOLD}{CYAN}{'═' * 60}{RESET}")
    print(f"{BOLD}{CYAN}  {item.display_name}  ({item.tag})  — 7-Day Analysis{RESET}")
    print(f"{'═' * 60}")
    print(f"  Current instant-buy cost:     {fmt_num(item.instant_buy_cost)}")
    print(f"  Current instant-sell revenue: {fmt_num(item.instant_sell_revenue)}")
    print(f"  Weekly buy volume:  {item.buy_moving_week:>12,}")
    print(f"  Weekly sell volume: {item.sell_moving_week:>12,}")
    print(f"  Volume ratio (buy/sell): {item.volume_ratio:.2f}  ", end="")
    if   item.volume_ratio > 1.2:  print(f"{GREEN}(bullish — more buyers){RESET}")
    elif item.volume_ratio < 0.8:  print(f"{RED}(bearish — more sellers){RESET}")
    else:                           print(f"{DIM}(balanced){RESET}")
    print()
    print(f"  Cost prices (what you pay to buy):")
    print(f"    Trimmed mean/median: {fmt_num(item.cost_mean)} / {fmt_num(item.cost_median)}")
    print(f"    Std dev: {fmt_num(item.cost_std)}")
    print(f"    P10={fmt_num(item.cost_p10)}  P15={fmt_num(item.cost_p15)}  "
          f"P20={fmt_num(item.cost_p20)}  P25={fmt_num(item.cost_p25)}")
    print(f"  Receive prices (what you get selling):")
    print(f"    Trimmed mean/median: {fmt_num(item.recv_mean)} / {fmt_num(item.recv_median)}")
    print(f"    P75={fmt_num(item.recv_p75)}  P80={fmt_num(item.recv_p80)}  "
          f"P85={fmt_num(item.recv_p85)}  P90={fmt_num(item.recv_p90)}")
    print()
    print(f"  Bollinger bands (±{cfg.bollinger_width}σ): "
          f"{fmt_num(item.bollinger_lower)}  —  {fmt_num(item.bollinger_upper)}")
    print(f"  Median crossings: {item.median_crossings}  ", end="")
    if   item.median_crossings >= 4:  print(f"{GREEN}(strongly mean-reverting ✓){RESET}")
    elif item.median_crossings >= 2:  print(f"{YELLOW}(moderate — trending risk){RESET}")
    else:                              print(f"{RED}(trending — low quality){RESET}")
    drift = item.directional_bias * 100
    print(f"  Weekly drift: {drift:+.1f}%  ", end="")
    if abs(drift) < 5:    print(f"{GREEN}(minimal){RESET}")
    elif abs(drift) < 15: print(f"{YELLOW}(moderate){RESET}")
    else:                  print(f"{RED}(significant — flag){RESET}")
    print()
    print(f"  ── Recommended Orders ──")
    print(f"  Buy order:  {fmt_num(item.rec_buy_price, 1):>12}  "
          f"(P{cfg.buy_percentile}, fill prob {item.fill_prob_buy*100:.0f}%)")
    print(f"  Sell offer: {fmt_num(item.rec_sell_price, 1):>12}  "
          f"(P{cfg.sell_percentile}, fill prob {item.fill_prob_sell*100:.0f}%)")
    print(f"  Gross spread:      {fmt_num(item.gross_spread)}")
    sell_tax = item.rec_sell_price * SELL_TAX
    print(f"  Sell tax (1.125%): {fmt_num(sell_tax)}")
    print(f"  Net profit/unit:   {GREEN}{fmt_num(item.net_profit_per_unit)}{RESET}  "
          f"({item.margin_pct*100:.2f}%)")
    print()
    print(f"  Kelly fraction:   {item.kelly_fraction*100:.2f}%  →  "
          f"{fmt_coins(item.position_size_coins)}")
    print(f"  Final quantity:   {item.final_qty:,}  units")
    print(f"  Capital required: {fmt_coins(item.capital_required)}")
    print(f"  Expected fill qty: {item.expected_fill_qty:,}")
    print(f"  Round-trip fill prob: {item.fill_prob_roundtrip*100:.1f}%")
    print(f"  Expected profit: {GREEN}{fmt_coins(item.expected_profit)}{RESET}")
    print(f"  Profit/slot/day: {GREEN}{fmt_coins(item.profit_per_slot_per_day)}{RESET}")

    if item.price_anomaly:
        print(f"\n  {YELLOW}⚠  ANOMALY: Current price is outside Bollinger bands.{RESET}")
        print(f"  {YELLOW}   Review manually before placing orders.{RESET}")


def print_skipped_summary(skipped: list):
    """Show why items were filtered out."""
    if not skipped:
        return
    from collections import Counter
    reasons = Counter(item.skip_reason for item in skipped if item.skip_reason)
    print(f"\n{DIM}  ─── Skipped Items Summary ───{RESET}")
    for reason, count in reasons.most_common():
        print(f"  {DIM}{count:>4}x  {reason}{RESET}")


def export_csv(portfolio: list, filename: str = "order_sheet.csv"):
    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "Slot", "Item", "Tag", "Action", "Price", "Qty",
            "Fill%", "Fill_Days", "Margin_Per_Unit", "Net_Profit_Per_Unit",
            "Expected_Profit", "Profit_Per_Slot_Per_Day",
            "Kelly_Fraction", "Capital_Required",
            "Mean_Reversion", "Volume_Ratio", "Price_Anomaly",
        ])
        slot = 1
        for item in portfolio:
            writer.writerow([
                slot, item.display_name, item.tag, "BUY",
                f"{item.rec_buy_price:.1f}", item.final_qty,
                f"{item.fill_prob_buy*100:.1f}", f"{item.fill_days_buy:.1f}",
                "", "",  # margin/profit on sell row
                "", "",
                f"{item.kelly_fraction*100:.2f}",
                f"{item.capital_required:.0f}",
                item.is_mean_reverting,
                f"{item.volume_ratio:.2f}",
                item.price_anomaly,
            ])
            writer.writerow([
                slot + 1, item.display_name, item.tag, "SELL",
                f"{item.rec_sell_price:.1f}", item.final_qty,
                f"{item.fill_prob_sell*100:.1f}", f"{item.fill_days_sell:.1f}",
                f"{item.gross_spread:.1f}", f"{item.net_profit_per_unit:.1f}",
                f"{item.expected_profit:.0f}",
                f"{item.profit_per_slot_per_day:.0f}",
                "", "", "", "", "",
            ])
            slot += 2
    print(f"\n  {GREEN}Order sheet exported to {filename}{RESET}")


# ─── CLI ─────────────────────────────────────────────────────────────────────
def parse_args():
    p = argparse.ArgumentParser(
        description="SkyBlock Bazaar Weekly Batch Optimizer",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    D = DEFAULTS
    p.add_argument("--bankroll",         type=float, default=D["bankroll"],            help="Total coins available")
    p.add_argument("--slots",            type=int,   default=D["total_slots"],          dest="total_slots",        help="Total order slots (buy + sell combined)")
    p.add_argument("--cycle-days",       type=int,   default=D["cycle_days"],           dest="cycle_days",         help="Days between check-ins")
    p.add_argument("--min-price",        type=float, default=D["min_price"],            dest="min_price",          help="Minimum item price to consider")
    p.add_argument("--min-volume",       type=int,   default=D["min_weekly_volume"],    dest="min_weekly_volume",  help="Minimum weekly trade volume (normal items)")
    p.add_argument("--min-margin",       type=float, default=D["min_margin_pct"],       dest="min_margin_pct",     help="Minimum net margin as %% of buy price (e.g. 10 = 10%%)")
    p.add_argument("--whale-margin",     type=float, default=D["whale_margin"],         dest="whale_margin",       help="Coin spread threshold: bypass volume filter (e.g. 1000000)")
    p.add_argument("--whale-min-volume", type=int,   default=D["whale_min_volume"],     dest="whale_min_volume",   help="Minimum weekly volume even for whale items")
    p.add_argument("--buy-pct",          type=int,   default=D["buy_percentile"],       dest="buy_percentile",     help="Buy order percentile (1-49)")
    p.add_argument("--sell-pct",         type=int,   default=D["sell_percentile"],      dest="sell_percentile",    help="Sell offer percentile (51-99)")
    p.add_argument("--kelly",            type=float, default=D["kelly_multiplier"],     dest="kelly_multiplier",   help="Kelly fraction multiplier (0.5=half-Kelly)")
    p.add_argument("--max-pos-pct",      type=float, default=D["max_position_pct"],     dest="max_position_pct",   help="Max single position as fraction of bankroll")
    p.add_argument("--reserve",          type=float, default=D["capital_reserve_pct"],  dest="capital_reserve_pct",help="Fraction of bankroll to keep in reserve")
    p.add_argument("--trim-pct",         type=float, default=D["outlier_trim_pct"],     dest="outlier_trim_pct",   help="Outlier trim percentage (each tail)")
    p.add_argument("--bollinger",        type=float, default=D["bollinger_width"],      dest="bollinger_width",    help="Bollinger band width in std devs")
    p.add_argument("--competition",      type=float, default=D["competition_factor"],   dest="competition_factor", help="Volume competition factor (0-1)")
    p.add_argument("--max-vol-fraction", type=float, default=D["max_volume_fraction"],  dest="max_volume_fraction",help="Max fraction of weekly volume to trade")
    p.add_argument("--min-history",      type=int,   default=D["min_history_points"],   dest="min_history_points", help="Minimum history data points required")
    p.add_argument("--blacklist",        nargs="*",  default=[],                                                   help="Item tags to always skip")
    p.add_argument("--export-csv",       action="store_true",                           dest="export_csv",         help="Export order sheet to CSV")
    p.add_argument("--csv-file",         type=str,   default="order_sheet.csv",         dest="csv_file",           help="CSV output filename")
    p.add_argument("--detail",           type=str,   default=None,                                                 help="Show detailed analysis for ITEM_TAG")
    p.add_argument("--show-skipped",     action="store_true",                           dest="show_skipped",       help="Show summary of why items were skipped")
    return p.parse_args()


# ─── MAIN ─────────────────────────────────────────────────────────────────────
def main():
    args = parse_args()

    cfg = Config(
        bankroll            = args.bankroll,
        total_slots         = args.total_slots,
        cycle_days          = args.cycle_days,
        min_price           = args.min_price,
        min_weekly_volume   = args.min_weekly_volume,
        min_margin_pct      = args.min_margin_pct,
        whale_margin        = args.whale_margin,
        whale_min_volume    = args.whale_min_volume,
        buy_percentile      = args.buy_percentile,
        sell_percentile     = args.sell_percentile,
        kelly_multiplier    = args.kelly_multiplier,
        max_position_pct    = args.max_position_pct,
        capital_reserve_pct = args.capital_reserve_pct,
        outlier_trim_pct    = args.outlier_trim_pct,
        bollinger_width     = args.bollinger_width,
        competition_factor  = args.competition_factor,
        max_volume_fraction = args.max_volume_fraction,
        min_history_points  = args.min_history_points,
        request_delay       = DEFAULTS["request_delay"],
        blacklist           = [b.upper() for b in (args.blacklist or [])],
    )

    optimizer = WeeklyOptimizer(cfg)
    portfolio, all_valid, skipped = optimizer.run()

    # Optional per-item detail view (printed before the order sheet)
    if args.detail:
        tag = args.detail.upper()
        matches = [i for i in all_valid if i.tag.upper() == tag]
        if not matches:
            matches = [i for i in skipped if i.tag.upper() == tag]
        if matches:
            print_detail(matches[0], cfg)
        else:
            print(f"{RED}  Item '{tag}' not found in analysis results.{RESET}")

    print_order_sheet(portfolio, all_valid, cfg)

    if args.show_skipped:
        print_skipped_summary(skipped)

    if args.export_csv:
        export_csv(portfolio, args.csv_file)

    print(f"\n  {DIM}Runtime complete. Data attribution: https://sky.coflnet.com/data{RESET}\n")


if __name__ == "__main__":
    main()
