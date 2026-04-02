# Hypixel SkyBlock Bazaar Trader

A quantitative trading toolkit for the Hypixel SkyBlock Bazaar. Two main tools:

1. **`weekly_optimizer.py`** — CLI batch optimizer. Fetches live bazaar data, runs statistical analysis on 7-day price history, and outputs a ranked order sheet of the top 24 candidates (48 slots) for the week.
2. **`bazaar.py`** — Real-time flip finder for identifying instant buy/sell spread opportunities.
3. **`index.html`** — React dashboard (work in progress) — dark terminal aesthetic, visualises the optimizer output with charts and an interactive order sheet.

---

## How It Works

### Data Sources
- **Hypixel API** (`api.hypixel.net/skyblock/bazaar`) — live snapshots of all bazaar products (buy/sell order books, moving week volume)
- **sky.coflnet.com** — 7-day per-item price history (bazaar buy/sell price timeseries)

### Weekly Optimizer Pipeline

```
Fetch all items → Pre-filter → Fetch histories → Full analysis → Portfolio allocation → Order sheet
```

**Step 1 — Pre-filter** (fast, no history needed):
- Normal items: price ≥ min, weekly volume ≥ threshold, rough margin ≥ margin%
- Whale items: coin spread ≥ whale threshold (bypasses volume filter — catches rare/expensive items like ultimate enchantment books)
- Top 200 candidates forwarded to history fetch

**Step 2 — Full analysis** per item:
- Trim outliers from 7-day price history
- Compute Bollinger bands (mean ± N×stddev)
- Buy target = P15 of trimmed history, sell target = P85
- Fill probability = fraction of historical prices at/beyond target × volume adequacy
- Kelly criterion (half-Kelly) for position sizing
- Capped by `max_position_pct` and available capital
- Primary ranking metric: `profit_per_slot_per_day = expected_profit / (2 × cycle_days)`

**Step 3 — Portfolio allocation**:
- Greedy: fill slots in rank order, scale down qty if capital is tight
- Auto-selects up to `total_slots / 2` items

**Step 4 — Order sheet**:
- Shows **top 24 items** (48 slots) regardless of capital constraints
- `✔` = auto-selected by algorithm, `·` = candidate (your call)
- You pick the final mix manually

### Two-Tier Filter (Normal vs Whale)

| | Normal | Whale |
|---|---|---|
| Trigger | default | coin spread ≥ `--whale-margin` (default 1M) |
| Volume required | ≥ `--min-weekly-volume` (default 10,000) | ≥ `--whale-min-volume` (default 50) |
| Margin required | ≥ `--min-margin-pct` % (default 10%) | any positive |
| Example | Sugar Cane, Enchanted Iron | Chimera I, Soul Eater V |
| Flag in output | — | 🐳 |

### Demand / Signal Flags

| Flag | Meaning |
|---|---|
| `↺` | Mean-reverting — price oscillates around a stable mean, high fill confidence |
| `↗` | Trending — price moving directionally, sell target may be conservative |
| `⚠` | Price anomaly — current price is outside 2.5σ Bollinger band |
| `🐳` | Whale — volume-exempt, large coin spread item |

---

## Installation

```bash
pip install requests
```

No other dependencies. Python 3.9+.

---

## Usage

### Weekly Optimizer

```bash
# Basic run (uses all defaults)
python3 weekly_optimizer.py

# Custom bankroll and slots
python3 weekly_optimizer.py --bankroll 1000000000 --slots 48

# Tighter filters
python3 weekly_optimizer.py --min-margin-pct 15 --min-weekly-volume 20000

# Adjust whale threshold
python3 weekly_optimizer.py --whale-margin 5000000 --whale-min-volume 10

# Export to CSV
python3 weekly_optimizer.py --export-csv

# Show detail for a specific item
python3 weekly_optimizer.py --detail ENCHANTMENT_ULTIMATE_CHIMERA_1

# Show all skipped items and why
python3 weekly_optimizer.py --show-skipped
```

### All CLI Flags

| Flag | Default | Description |
|---|---|---|
| `--bankroll` | 500M | Total coins available |
| `--slots` | 48 | Total order slots (buy + sell combined) |
| `--cycle-days` | 5 | Days between check-ins |
| `--min-price` | 400 | Minimum item price |
| `--min-weekly-volume` | 10,000 | Minimum weekly buy volume (normal items) |
| `--min-margin-pct` | 10.0 | Minimum net margin % after tax (normal items) |
| `--whale-margin` | 1,000,000 | Coin spread threshold to classify as whale item |
| `--whale-min-volume` | 50 | Minimum weekly volume for whale items |
| `--buy-percentile` | 15 | Buy order target percentile of price history |
| `--sell-percentile` | 85 | Sell order target percentile of price history |
| `--kelly-multiplier` | 0.5 | Kelly fraction (0.5 = half-Kelly) |
| `--max-position-pct` | 0.15 | Max % of bankroll in one item |
| `--capital-reserve-pct` | 0.20 | % of bankroll kept in reserve |
| `--outlier-trim-pct` | 2.0 | % trimmed from each end of price history |
| `--bollinger-width` | 2.5 | Bollinger band width (stddev multiplier) |
| `--competition-factor` | 0.3 | Fill probability penalty for competitive items |
| `--max-volume-fraction` | 0.25 | Max fraction of daily volume to trade |
| `--min-history-points` | 30 | Minimum data points required in history |
| `--blacklist` | — | Space-separated item tags to exclude |
| `--detail ITEM_TAG` | — | Print full analysis for one item |
| `--show-skipped` | — | Print all skipped items with reasons |
| `--export-csv` | — | Export order sheet to CSV |
| `--csv-file` | order_sheet.csv | CSV output path |

---

## Output Format

```
══  WEEKLY ORDER SHEET — TOP 24 CANDIDATES (48 SLOTS)  ══
  Cycle: 5d  │  Bankroll: 500.00M  │  Auto-selected: 28/48 slots  │  ...
  ✔ = auto-selected by algorithm   · = candidate (you decide)
──────────────────────────────────────────────────────────
  Sl  S  Item                       Act    Price      Qty  Fill%  ~Days  Margin  Est.Profit  $/Slot/Day
   1  ✔  Sugar Cane                 BUY      1.2   50,000   92%    0.8     —          —          —
   2  ✔  Sugar Cane                 SELL     1.4   50,000   88%    1.2   9.8K     490.0K      49.0K
   3  ·  Enchanted Cookie           BUY    240.0    2,000   71%    2.1     —          —          —
   4  ·  Enchanted Cookie           SELL   290.0    2,000   68%    2.4  95.6K     191.2K      19.1K  🐳
```

---

## React Dashboard (WIP)

Open `index.html` in a browser (requires internet for CDN libraries). Serves via any static HTTP server:

```bash
python3 -m http.server 8080
# then open http://localhost:8080
```

Tabs:
- **Weekly Optimizer** — run the full analysis in-browser, live progress log, order sheet table, click any item for detail panel (price chart, Bollinger bands, sizing breakdown)
- **Portfolio Summary** — capital allocation pie chart, profit/slot/day bar chart
- **Settings** — all 16 parameters with sliders
- **Flip Finder / Signals / Full Market** — stubs, coming soon

> Note: the dashboard replicates the full Python analysis engine in JavaScript — no backend needed.

---

## File Structure

```
├── weekly_optimizer.py          # Main CLI optimizer
├── bazaar.py                    # Real-time flip finder
├── index.html                   # React dashboard (single file, no build step)
├── weekly_optimizer_dashboard.jsx  # Dashboard source JSX (inlined into index.html)
└── order_sheet.csv              # Last exported order sheet
```

---

## Key Concepts

**Kelly Criterion** — position sizing formula that maximizes long-run growth rate. Half-Kelly (`--kelly-multiplier 0.5`) used for safety margin.

**Fill Probability** — estimated chance an order fills within the cycle. Based on what fraction of historical prices crossed the target, adjusted for volume adequacy. Roundtrip = buy_fill × sell_fill.

**Slot Efficiency** — `profit_per_slot_per_day` is the primary ranking metric. Accounts for both profit magnitude and how long the item ties up a slot.

**Mean Reversion** — items where the coefficient of variation is low and autocorrelation is negative tend to oscillate predictably. These get the `↺` flag and higher fill confidence.

---

## Attribution

Price history data: [sky.coflnet.com](https://sky.coflnet.com/data)  
Live bazaar data: Hypixel API
