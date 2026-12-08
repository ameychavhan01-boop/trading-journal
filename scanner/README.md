# F&O RSI divergence scanner

Scans all NSE F&O stocks (~218) at **9:40 IST** and lists up to 5 RSI divergence setups:
stock, buy/sell price, stop loss and target. It runs every trading day as a Claude cloud
scheduled task, and the list arrives in the Claude app. You can also run it yourself.

```bash
python3 scanner/divergence_scan.py                           # scan now
python3 scanner/divergence_scan.py --asof "2026-12-08 09:40"  # replay a past time (last ~4 weeks)
python3 scanner/divergence_scan.py --json details.json       # also save every detail (levels, RSI, qty)
```

Needs Python 3 with `pandas`, `numpy`, `requests`, and network access to
`query1.finance.yahoo.com` (5-minute candles) and `api.kite.trade` (F&O stock list and tick sizes).

Example (replay of 4 Dec 2026, 9:40):

```
📊 RSI divergence · Fri 4 Dec · 9:40

1. TIINDIA 🔴 SELL now 2,248.3
   - SL 2,273.3 · Target 2,185.8
2. PNB 🔴 SELL now 145.75
   - SL 146.26 · Target 144.48
3. UPL ⚠️ 🔴 SELL now 565.65
   - SL 569.05 · Target 557.15

Enter at market now (next candle) · price = 9:35 candle close · ⚠️ = weaker pick
```

## Rules

| Item | Rule |
|---|---|
| Stocks | All F&O stocks (Kite instrument list; saved list if Kite is down) |
| Chart | 5-minute candles, RSI 14 |
| Divergence | Regular (needs ⭐⭐ or ⭐⭐⭐) and hidden (needs ⭐⭐⭐); second swing formed today |
| Must pass | RSI gap > 12, Nifty moving the same way (vs today's open), price not >0.3% beyond VWAP against the trade, stop ≥ 0.15% away |
| Levels | Strong: prev day high/low (±0.5%), old swings from the last 10 days (±0.25%). Normal: prev close, today's open. Bonus: pivot/CPR (no stars) |
| Rating | ⭐⭐⭐ = strong level + 1 more level, ⭐⭐ = 1 strong level |
| Entry | At market on the next candle once the divergence is confirmed. Only divergences confirmed by the 9:35 candle are shown; ones confirmed earlier are skipped as late, so some days show fewer than 3 |
| Stop / target | Just beyond the divergence swing / one target at 2.5R |
| Prices | Rounded to each stock's NSE tick size (Kite list); SL rounded away from the entry, so Kite accepts it as it is |
| Size | ₹400 risk per trade (2% of ₹20k), max ₹1L exposure (5x MIS). Qty = ₹400 ÷ (entry − SL) |
| List | Top 5 by stars, regular before hidden, then RSI gap. Filled up to 3 with weaker fresh setups (marked ⚠️) when there are any |

## Backtest notes

Next-candle entry right after the divergence is confirmed made about +0.15R per trade in the
backtest. Entering 5 minutes late made +0.09R, and 10 minutes late +0.04R, so don't chase.

The replay below was run with the earlier trigger entry ("buy above" the high between the two
swings), before the switch to next-candle entry. It has not been re-run with next-candle entry.

## Replay with the earlier trigger entry (49 trading days, Sep–Dec 2026)

| Result | Value |
|---|---|
| Setups shown | 4.4 per day |
| Orders filled | 1.7 per day |
| Net per filled trade (after charges, 2.5R target) | +0.12R |
| Total | +₹4,054 |
| Target / stop / closed at 15:15 | 4% / 15% / 81% |
| By month | Sep −₹455, Oct +₹6,120, Nov −₹1,126, Dec −₹485 |

Why trigger entries: entering at market even 5–10 minutes after the divergence forms lost most
of the edge in the backtest (+0.15R at once, +0.09R after 5 min, +0.04R after 10 min).

The profit came almost entirely from October; November and December were slightly negative.
Treat this as a screening tool and paper trade it first. Educational only, not investment advice.
