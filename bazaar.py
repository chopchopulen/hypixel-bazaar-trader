#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════╗
║  SKYBLOCK BAZAAR TRADING ALGORITHM                               ║
║  Quantitative analysis engine for Hypixel SkyBlock Bazaar        ║
║  Data source: sky.coflnet.com API (free, no key required)        ║
╚══════════════════════════════════════════════════════════════════╝

Usage:
    pip install requests tabulate colorama
    python skyblock_bazaar_trader.py

Features:
    • Bazaar flip finder with tax-adjusted ROI
    • Technical indicators: RSI, MACD, SMA crossovers
    • Volume analysis and trend detection
    • Signal aggregation (STRONG BUY / BUY / HOLD / SELL / STRONG SELL)
    • Historical backtesting framework
    • Auto-refresh mode with configurable interval
    • Exportable results (CSV)
"""

import requests
import time
import json
import csv
import sys
import os
from datetime import datetime, timedelta
from dataclasses import dataclass, field
from typing import Optional
from enum import Enum

# ─── CONFIGURATION ──────────────────────────────────────────────────────────
API_BASE = "https://sky.coflnet.com/api"
HYPIXEL_BAZAAR = "https://api.hypixel.net/v2/skyblock/bazaar"
TAX_RATE = 0.01125        # 1.125% per side
TOTAL_TAX = TAX_RATE * 2  # 2.25% round-trip
REQUEST_DELAY = 0.3        # seconds between API calls (be nice to the API)
RSI_PERIOD = 14
SMA_SHORT = 7
SMA_LONG = 21
MACD_FAST = 12
MACD_SLOW = 26

# Minimum thresholds for flip detection
MIN_WEEKLY_VOLUME = 40_000
MIN_ROI = 0.05  # 5% minimum ROI after tax
MIN_PRICE = 2000   # Minimum coin value per item (filters out 1-coin junk)


# ─── DATA CLASSES ───────────────────────────────────────────────────────────
class Signal(Enum):
    STRONG_BUY = "STRONG BUY"
    BUY = "BUY"
    HOLD = "HOLD"
    SELL = "SELL"
    STRONG_SELL = "STRONG SELL"


class VolumeTrend(Enum):
    SURGING = "SURGING"
    RISING = "RISING"
    NEUTRAL = "NEUTRAL"
    FALLING = "FALLING"
    CRASHING = "CRASHING"


@dataclass
class BazaarItem:
    tag: str
    buy_price: float = 0.0       # Highest buy order (what you sell at instantly)
    sell_price: float = 0.0      # Lowest sell order (what you buy at instantly)
    buy_volume: int = 0
    sell_volume: int = 0
    buy_moving_week: int = 0
    sell_moving_week: int = 0
    buy_orders: int = 0
    sell_orders: int = 0

    # Computed fields
    spread: Optional[float] = None
    profit_per_unit: Optional[float] = None
    roi: Optional[float] = None

    # Technical indicators
    rsi: Optional[float] = None
    macd: Optional[float] = None
    sma_short: Optional[float] = None
    sma_long: Optional[float] = None
    volume_trend: VolumeTrend = VolumeTrend.NEUTRAL
    signal: Signal = Signal.HOLD

    # History
    price_history: list = field(default_factory=list)
    volume_history: list = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.tag.replace("_", " ").title()

    def compute_spread(self):
        if self.sell_price > 0:
            self.spread = (self.buy_price - self.sell_price) / self.sell_price
        # Profit after tax
        revenue = self.buy_price * (1 - TAX_RATE)
        cost = self.sell_price * (1 + TAX_RATE)
        self.profit_per_unit = revenue - cost
        if cost > 0:
            self.roi = self.profit_per_unit / cost


# ─── TECHNICAL ANALYSIS ────────────────────────────────────────────────────
def calc_sma(prices: list, period: int) -> Optional[float]:
    if len(prices) < period:
        return None
    return sum(prices[-period:]) / period


def calc_ema(prices: list, period: int) -> Optional[float]:
    if len(prices) < period:
        return None
    k = 2 / (period + 1)
    ema_val = sum(prices[:period]) / period
    for price in prices[period:]:
        ema_val = price * k + ema_val * (1 - k)
    return ema_val


def calc_rsi(prices: list, period: int = RSI_PERIOD) -> Optional[float]:
    if len(prices) < period + 1:
        return None
    gains = losses = 0
    for i in range(len(prices) - period, len(prices)):
        diff = prices[i] - prices[i - 1]
        if diff > 0:
            gains += diff
        else:
            losses -= diff
    avg_gain = gains / period
    avg_loss = losses / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def calc_macd(prices: list) -> Optional[float]:
    fast = calc_ema(prices, MACD_FAST)
    slow = calc_ema(prices, MACD_SLOW)
    if fast is None or slow is None:
        return None
    return fast - slow


def detect_volume_trend(volumes: list) -> VolumeTrend:
    if len(volumes) < 6:
        return VolumeTrend.NEUTRAL
    recent = sum(volumes[-3:]) / 3
    older = sum(volumes[-6:-3]) / 3
    if older == 0:
        return VolumeTrend.NEUTRAL
    change = (recent - older) / older
    if change > 0.25:
        return VolumeTrend.SURGING
    if change > 0.10:
        return VolumeTrend.RISING
    if change < -0.25:
        return VolumeTrend.CRASHING
    if change < -0.10:
        return VolumeTrend.FALLING
    return VolumeTrend.NEUTRAL


def compute_signal(item: BazaarItem) -> Signal:
    """Aggregate all indicators into a single trading signal."""
    score = 0

    # RSI
    if item.rsi is not None:
        if item.rsi < 30:
            score += 2  # Oversold = bullish
        elif item.rsi < 40:
            score += 1
        elif item.rsi > 70:
            score -= 2  # Overbought = bearish
        elif item.rsi > 60:
            score -= 1

    # MACD
    if item.macd is not None:
        score += 1 if item.macd > 0 else -1

    # SMA crossover
    if item.sma_short is not None and item.sma_long is not None:
        if item.sma_short > item.sma_long:
            score += 1  # Golden cross
        else:
            score -= 1  # Death cross

    # Volume trend
    if item.volume_trend == VolumeTrend.SURGING:
        score += 1
    elif item.volume_trend == VolumeTrend.CRASHING:
        score -= 1

    # ROI for flip potential
    if item.roi is not None and item.roi > 0.02:
        score += 1

    # Map score to signal
    if score >= 3:
        return Signal.STRONG_BUY
    if score >= 1:
        return Signal.BUY
    if score <= -3:
        return Signal.STRONG_SELL
    if score <= -1:
        return Signal.SELL
    return Signal.HOLD


# ─── API CLIENT ─────────────────────────────────────────────────────────────
class CoflnetClient:
    """Wrapper for the sky.coflnet.com Bazaar API + Hypixel bulk API."""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "SkyBlockBazaarTrader/1.0 (Educational Project)",
            "Accept": "application/json",
        })

    def get_all_bazaar_items(self) -> dict:
        """
        Fetch ALL bazaar items in a single API call from Hypixel.
        Returns dict of {product_id: quick_status_data}.
        No API key required for the bazaar endpoint.
        """
        try:
            resp = self.session.get(HYPIXEL_BAZAAR, timeout=15)
            if resp.status_code == 200:
                data = resp.json()
                if data.get("success") and data.get("products"):
                    return data["products"]
            return {}
        except Exception as e:
            print(f"  {RED}Error fetching Hypixel API: {e}{RESET}")
            return {}

    def get_snapshot(self, item_tag: str) -> Optional[dict]:
        """Get current bazaar snapshot for an item."""
        try:
            resp = self.session.get(f"{API_BASE}/bazaar/{item_tag}/snapshot", timeout=10)
            if resp.status_code == 200:
                return resp.json()
            return None
        except Exception:
            return None

    def get_history_day(self, item_tag: str) -> Optional[list]:
        """Get last 24h of bazaar history."""
        try:
            resp = self.session.get(f"{API_BASE}/bazaar/{item_tag}/history/day", timeout=10)
            if resp.status_code == 200:
                return resp.json()
            return None
        except Exception:
            return None

    def get_history(self, item_tag: str, days: int = 7) -> Optional[list]:
        """Get custom range of bazaar history."""
        try:
            end = datetime.utcnow()
            start = end - timedelta(days=days)
            resp = self.session.get(
                f"{API_BASE}/bazaar/{item_tag}/history",
                params={
                    "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                },
                timeout=15,
            )
            if resp.status_code == 200:
                return resp.json()
            return None
        except Exception:
            return None


# ─── CORE ENGINE ────────────────────────────────────────────────────────────
class BazaarTrader:
    """Main trading analysis engine."""

    def __init__(self):
        self.client = CoflnetClient()
        self.data: dict[str, BazaarItem] = {}
        self.last_update: Optional[datetime] = None

    def fetch_all_snapshots(self):
        """Fetch current prices for ALL bazaar items in one bulk API call."""
        print(f"\n{'─' * 60}")
        print(f"  Fetching ALL bazaar items from Hypixel API...")
        print(f"{'─' * 60}")

        products = self.client.get_all_bazaar_items()
        if not products:
            print(f"  {RED}Failed to fetch from Hypixel API. Retrying with Coflnet...{RESET}")
            return

        fetched = 0
        for tag, product in products.items():
            qs = product.get("quick_status", {})
            if not qs:
                continue
            item = BazaarItem(
                tag=tag,
                buy_price=qs.get("buyPrice", 0),
                sell_price=qs.get("sellPrice", 0),
                buy_volume=qs.get("buyVolume", 0),
                sell_volume=qs.get("sellVolume", 0),
                buy_moving_week=qs.get("buyMovingWeek", 0),
                sell_moving_week=qs.get("sellMovingWeek", 0),
                buy_orders=qs.get("buyOrders", 0),
                sell_orders=qs.get("sellOrders", 0),
            )
            item.compute_spread()
            self.data[tag] = item
            fetched += 1

        self.last_update = datetime.now()
        print(f"\n  {GREEN}Done: {fetched} items loaded from Hypixel API{RESET}")

    def fetch_histories(self, top_n: int = 60):
        """Fetch 24h history for top items by volume (for technical analysis)."""
        print(f"\n  Fetching 24h history for top {top_n} items by volume...")

        sorted_items = sorted(
            self.data.values(),
            key=lambda x: x.buy_moving_week,
            reverse=True
        )[:top_n]

        loaded = 0
        for i, item in enumerate(sorted_items):
            hist = self.client.get_history_day(item.tag)
            if hist and isinstance(hist, list) and len(hist) > 2:
                item.price_history = [
                    (h.get("buy", 0) + h.get("sell", 0)) / 2
                    for h in hist
                    if h.get("buy") and h.get("sell")
                ]
                item.volume_history = [h.get("buyVolume", 0) for h in hist]
                loaded += 1

            if (i + 1) % 10 == 0:
                print(f"  ... {i + 1}/{len(sorted_items)} histories loaded")
            time.sleep(REQUEST_DELAY)

        print(f"  Done: {loaded} histories loaded")

    def analyze_all(self):
        """Run technical analysis on all items with history."""
        print("\n  Running technical analysis...")
        for item in self.data.values():
            if len(item.price_history) > 2:
                item.rsi = calc_rsi(item.price_history)
                item.macd = calc_macd(item.price_history)
                item.sma_short = calc_sma(item.price_history, SMA_SHORT)
                item.sma_long = calc_sma(item.price_history, SMA_LONG)
                item.volume_trend = detect_volume_trend(item.volume_history)
            item.signal = compute_signal(item)
        print("  Analysis complete.")

    def get_top_flips(self, min_volume: int = MIN_WEEKLY_VOLUME, min_roi: float = MIN_ROI, min_price: float = MIN_PRICE) -> list:
        """Find best flip opportunities sorted by ROI."""
        flips = [
            item for item in self.data.values()
            if item.roi is not None
            and item.roi > min_roi
            and item.buy_moving_week >= min_volume
            and max(item.buy_price, item.sell_price) >= min_price
        ]
        return sorted(flips, key=lambda x: x.roi, reverse=True)

    def get_signals(self, signal_type: Signal = None) -> list:
        """Get items matching a specific signal, or all non-HOLD signals."""
        if signal_type:
            return [i for i in self.data.values() if i.signal == signal_type]
        return [i for i in self.data.values() if i.signal != Signal.HOLD]

    def run_backtest(self, item_tag: str, days: int = 7, strategy: str = "spread"):
        """
        Simple backtesting framework.
        
        Strategies:
            'spread'  — Buy when spread > 3%, sell when < 1%
            'rsi'     — Buy when RSI < 30, sell when RSI > 70
            'sma'     — Buy on golden cross, sell on death cross
        """
        print(f"\n{'═' * 60}")
        print(f"  BACKTESTING: {item_tag} over {days} days")
        print(f"  Strategy: {strategy}")
        print(f"{'═' * 60}")

        hist = self.client.get_history(item_tag, days=days)
        if not hist or len(hist) < 30:
            print("  ⚠ Not enough historical data for backtesting")
            return None

        prices = [(h.get("buy", 0) + h.get("sell", 0)) / 2 for h in hist if h.get("buy") and h.get("sell")]
        buy_prices = [h.get("sell", 0) for h in hist if h.get("sell")]  # Cost to buy
        sell_prices = [h.get("buy", 0) for h in hist if h.get("buy")]   # Revenue from selling

        if len(prices) < 30:
            print("  ⚠ Not enough valid price points")
            return None

        trades = []
        position = None  # None = no position, float = entry price
        coins = 1_000_000  # Starting capital: 1M coins
        initial_coins = coins

        for i in range(max(SMA_LONG, RSI_PERIOD + 1), len(prices)):
            window = prices[:i + 1]
            current_buy_cost = buy_prices[i] * (1 + TAX_RATE) if i < len(buy_prices) else None
            current_sell_revenue = sell_prices[i] * (1 - TAX_RATE) if i < len(sell_prices) else None

            if current_buy_cost is None or current_sell_revenue is None:
                continue

            should_buy = False
            should_sell = False

            if strategy == "spread":
                spread = (sell_prices[i] - buy_prices[i]) / buy_prices[i] if buy_prices[i] > 0 else 0
                should_buy = spread > 0.03 and position is None
                should_sell = (spread < 0.01 or spread > 0.05) and position is not None

            elif strategy == "rsi":
                rsi = calc_rsi(window)
                if rsi is not None:
                    should_buy = rsi < 30 and position is None
                    should_sell = rsi > 70 and position is not None

            elif strategy == "sma":
                short = calc_sma(window, SMA_SHORT)
                long_ma = calc_sma(window, SMA_LONG)
                if short is not None and long_ma is not None:
                    prev_window = prices[:i]
                    prev_short = calc_sma(prev_window, SMA_SHORT)
                    prev_long = calc_sma(prev_window, SMA_LONG)
                    if prev_short and prev_long:
                        # Golden cross
                        should_buy = prev_short <= prev_long and short > long_ma and position is None
                        # Death cross
                        should_sell = prev_short >= prev_long and short < long_ma and position is not None

            if should_buy and coins > current_buy_cost:
                qty = int(coins / current_buy_cost)
                cost = qty * current_buy_cost
                position = {"qty": qty, "entry": current_buy_cost, "cost": cost, "idx": i}
                coins -= cost
                trades.append({"type": "BUY", "idx": i, "price": current_buy_cost, "qty": qty})

            elif should_sell and position is not None:
                revenue = position["qty"] * current_sell_revenue
                profit = revenue - position["cost"]
                coins += revenue
                trades.append({
                    "type": "SELL", "idx": i, "price": current_sell_revenue,
                    "qty": position["qty"], "profit": profit,
                })
                position = None

        # Close any open position at end
        if position is not None and len(sell_prices) > 0:
            final_revenue = position["qty"] * sell_prices[-1] * (1 - TAX_RATE)
            profit = final_revenue - position["cost"]
            coins += final_revenue
            trades.append({
                "type": "SELL (CLOSE)", "idx": len(prices) - 1,
                "price": sell_prices[-1] * (1 - TAX_RATE),
                "qty": position["qty"], "profit": profit,
            })

        total_return = (coins - initial_coins) / initial_coins
        winning = [t for t in trades if t["type"].startswith("SELL") and t.get("profit", 0) > 0]
        losing = [t for t in trades if t["type"].startswith("SELL") and t.get("profit", 0) <= 0]

        print(f"\n  Results:")
        print(f"  {'─' * 40}")
        print(f"  Starting Capital:  {initial_coins:>15,.0f} coins")
        print(f"  Ending Capital:    {coins:>15,.0f} coins")
        print(f"  Total Return:      {total_return:>14.2%}")
        print(f"  Total Trades:      {len(trades):>15}")
        print(f"  Winning Trades:    {len(winning):>15}")
        print(f"  Losing Trades:     {len(losing):>15}")
        if winning or losing:
            win_rate = len(winning) / (len(winning) + len(losing))
            print(f"  Win Rate:          {win_rate:>14.1%}")
        print(f"  {'─' * 40}")

        return {
            "item": item_tag,
            "strategy": strategy,
            "days": days,
            "total_return": total_return,
            "trades": len(trades),
            "win_rate": len(winning) / max(len(winning) + len(losing), 1),
            "final_coins": coins,
        }

    def export_csv(self, filename: str = "bazaar_analysis.csv"):
        """Export current analysis to CSV."""
        items = sorted(self.data.values(), key=lambda x: x.roi or 0, reverse=True)
        with open(filename, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([
                "Item", "Buy Price", "Sell Price", "Spread %", "Profit/Unit",
                "ROI %", "Weekly Vol", "RSI", "MACD", "Vol Trend", "Signal",
            ])
            for item in items:
                writer.writerow([
                    item.name,
                    f"{item.buy_price:.2f}",
                    f"{item.sell_price:.2f}",
                    f"{(item.spread or 0) * 100:.2f}",
                    f"{item.profit_per_unit or 0:.2f}",
                    f"{(item.roi or 0) * 100:.2f}",
                    item.buy_moving_week,
                    f"{item.rsi:.1f}" if item.rsi else "",
                    f"{item.macd:.4f}" if item.macd else "",
                    item.volume_trend.value,
                    item.signal.value,
                ])
        print(f"\n  Exported {len(items)} items to {filename}")


# ─── DISPLAY HELPERS ────────────────────────────────────────────────────────
def fmt(n):
    if n is None:
        return "—"
    if abs(n) >= 1e9:
        return f"{n / 1e9:.2f}B"
    if abs(n) >= 1e6:
        return f"{n / 1e6:.2f}M"
    if abs(n) >= 1e3:
        return f"{n / 1e3:.1f}K"
    return f"{n:.2f}"


def signal_color(sig: Signal) -> str:
    """ANSI color codes for terminal output."""
    colors = {
        Signal.STRONG_BUY: "\033[92m",   # bright green
        Signal.BUY: "\033[32m",           # green
        Signal.HOLD: "\033[33m",          # yellow
        Signal.SELL: "\033[31m",          # red
        Signal.STRONG_SELL: "\033[91m",   # bright red
    }
    return colors.get(sig, "")


RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
CYAN = "\033[36m"
GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[33m"


def print_header():
    print(f"""
{GREEN}╔══════════════════════════════════════════════════════════════════╗
║  ⛏  SKYBLOCK BAZAAR TRADING TERMINAL                            ║
║  Quantitative Analysis Engine v1.0                               ║
║  Data: sky.coflnet.com API                                       ║
╚══════════════════════════════════════════════════════════════════╝{RESET}
""")


def print_flips(trader: BazaarTrader, limit: int = 20):
    flips = trader.get_top_flips()[:limit]
    print(f"\n{BOLD}{CYAN}  ═══ TOP {min(limit, len(flips))} BAZAAR FLIPS (after 2.25% tax) ═══{RESET}")
    print(f"  {'Item':<28} {'Buy At':>10} {'Sell At':>10} {'Spread':>8} {'Profit':>10} {'ROI':>8} {'Week Vol':>10}")
    print(f"  {'─' * 94}")
    for item in flips:
        roi_color = GREEN if item.roi > 0.03 else YELLOW
        print(
            f"  {item.name:<28} "
            f"{CYAN}{fmt(item.sell_price):>10}{RESET} "
            f"{RED}{fmt(item.buy_price):>10}{RESET} "
            f"{fmt((item.spread or 0) * 100) + '%':>8} "
            f"{GREEN}{fmt(item.profit_per_unit):>10}{RESET} "
            f"{roi_color}{fmt((item.roi or 0) * 100) + '%':>8}{RESET} "
            f"{DIM}{fmt(item.buy_moving_week):>10}{RESET}"
        )


def print_signals(trader: BazaarTrader, limit: int = 20):
    signals = trader.get_signals()
    signals.sort(key=lambda x: {
        Signal.STRONG_BUY: 0, Signal.BUY: 1, Signal.SELL: 2, Signal.STRONG_SELL: 3
    }.get(x.signal, 4))

    print(f"\n{BOLD}{CYAN}  ═══ TRADING SIGNALS ═══{RESET}")
    print(f"  {'Item':<28} {'Price':>10} {'RSI':>6} {'MACD':>10} {'Vol Trend':>10} {'Signal':>14}")
    print(f"  {'─' * 86}")
    for item in signals[:limit]:
        sig_c = signal_color(item.signal)
        print(
            f"  {item.name:<28} "
            f"{fmt(item.buy_price):>10} "
            f"{f'{item.rsi:.1f}' if item.rsi else '—':>6} "
            f"{f'{item.macd:.4f}' if item.macd else '—':>10} "
            f"{item.volume_trend.value:>10} "
            f"{sig_c}{item.signal.value:>14}{RESET}"
        )


def print_market_summary(trader: BazaarTrader):
    items = list(trader.data.values())
    if not items:
        return

    total = len(items)
    profitable = len([i for i in items if i.roi and i.roi > 0])
    strong_buys = len([i for i in items if i.signal == Signal.STRONG_BUY])
    strong_sells = len([i for i in items if i.signal == Signal.STRONG_SELL])
    avg_spread = sum(i.spread or 0 for i in items) / total

    print(f"\n{BOLD}{CYAN}  ═══ MARKET SUMMARY ═══{RESET}")
    print(f"  Items Tracked:      {total}")
    print(f"  Profitable Flips:   {GREEN}{profitable}{RESET}")
    print(f"  Strong Buy Signals: {GREEN}{strong_buys}{RESET}")
    print(f"  Strong Sell Alerts: {RED}{strong_sells}{RESET}")
    print(f"  Avg Market Spread:  {avg_spread * 100:.2f}%")
    print(f"  Last Update:        {trader.last_update.strftime('%H:%M:%S') if trader.last_update else '—'}")


# ─── MAIN ───────────────────────────────────────────────────────────────────
def main():
    print_header()

    trader = BazaarTrader()

    # Initial data load
    trader.fetch_all_snapshots()
    trader.fetch_histories(top_n=60)
    trader.analyze_all()

    while True:
        print_market_summary(trader)
        print_flips(trader)
        print_signals(trader)

        print(f"\n{DIM}  Commands:{RESET}")
        print(f"  {CYAN}[r]{RESET} Refresh data    {CYAN}[b]{RESET} Backtest    {CYAN}[e]{RESET} Export CSV    {CYAN}[q]{RESET} Quit")
        print(f"  {CYAN}[a]{RESET} Auto-refresh (60s)")

        try:
            cmd = input(f"\n  {CYAN}>{RESET} ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print(f"\n  {DIM}Goodbye!{RESET}")
            break

        if cmd == "q":
            print(f"\n  {DIM}Goodbye! May your flips be profitable.{RESET}")
            break

        elif cmd == "r":
            trader.fetch_all_snapshots()
            trader.fetch_histories(top_n=60)
            trader.analyze_all()

        elif cmd == "b":
            print(f"\n  Enter item tag (e.g., ENCHANTED_DIAMOND): ", end="")
            try:
                tag = input().strip().upper()
            except (KeyboardInterrupt, EOFError):
                continue
            if tag not in trader.data:
                print(f"  {RED}Item not found. Try one from the list above.{RESET}")
                continue

            print(f"  Strategy [{CYAN}spread{RESET} / {CYAN}rsi{RESET} / {CYAN}sma{RESET}]: ", end="")
            try:
                strat = input().strip().lower() or "spread"
            except (KeyboardInterrupt, EOFError):
                continue

            print(f"  Days to backtest [7]: ", end="")
            try:
                days = int(input().strip() or "7")
            except (ValueError, KeyboardInterrupt, EOFError):
                days = 7

            trader.run_backtest(tag, days=days, strategy=strat)

        elif cmd == "e":
            trader.export_csv()

        elif cmd == "a":
            print(f"\n  {YELLOW}Auto-refresh mode. Press Ctrl+C to stop.{RESET}")
            try:
                while True:
                    time.sleep(60)
                    trader.fetch_all_snapshots()
                    trader.fetch_histories(top_n=60)
                    trader.analyze_all()
                    print_market_summary(trader)
                    print_flips(trader, limit=10)
                    print_signals(trader, limit=10)
            except KeyboardInterrupt:
                print(f"\n  {DIM}Auto-refresh stopped.{RESET}")


if __name__ == "__main__":
    main()