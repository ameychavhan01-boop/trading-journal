#!/usr/bin/env python3
"""RSI divergence scan for NSE F&O stocks, made for a 9:40 IST daily run.

Rules come from a 60-day backtest (Sep-Dec 2026) on all F&O stocks:
  - 5-minute candles, RSI 14, regular and hidden divergence
  - second swing formed today and confirmed by scan time
  - RSI gap > 12 points, Nifty moving the same way as the trade
  - price not stretched more than 0.3% beyond VWAP against the trade
  - swing at important levels: prev day high/low and old swings (strong),
    prev close and today's open (normal), pivot/CPR (bonus, no stars)
  - rating: 3 stars = a strong level plus 1+ more level, 2 stars = 1 strong level
    regular divergence needs 2-3 stars, hidden divergence needs 3 stars
  - entry: stop-entry order just beyond the trigger (the high/low between the two swings),
    valid till 10:45; setups already past their trigger at scan time are skipped
    (replay: market entry at 9:40 made ~+0.03R/trade, trigger entry ~+0.16R/trade)
  - stop just beyond the divergence swing, one target at 2.5R
  - prices rounded to each stock's NSE tick size (Kite instrument list), entry and stop
    rounded away from each other, so they can be placed as they are
  - size: Rs 400 risk per trade, exposure capped at Rs 1,00,000 (Rs 20k x 5 MIS)
Prints a short list: stock, buy/sell price, SL and target. --json saves every detail.
Educational screening only. Not investment advice.

Usage:  python3 divergence_scan.py                           # scan now
        python3 divergence_scan.py --asof "2026-12-08 09:40"  # replay a past time
"""
import argparse
import io
import json
import math
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import requests

TZ = "Asia/Kolkata"
UA = {"User-Agent": "Mozilla/5.0"}
RSI_N = 14
PIV_L, PIV_R = 5, 2              # swing = extreme of the 5 bars before and 2 after
MIN_BARS, MAX_BARS = 6, 60       # 5m bars between the two swings
MIN_GAP = 12.0                   # RSI points between the two swings
FILL_GAP = 8.0                   # weakest RSI gap allowed when filling up to 3 picks
VWAP_MAX = 0.3                   # % price may sit beyond VWAP against the trade
PDHL_TOL, LVL_TOL = 0.5, 0.25    # % distance that counts as "at the level"
MIN_RISK_PCT = 0.15              # tighter stops are noise, and charges eat them
TRIGGER_BUFFER = 0.0002          # stop-entry 0.02% beyond the trigger level
ORDER_VALID_TILL = "10:45"       # cancel unfilled stop-entry orders after this
TARGET_R = 2.5                   # one target, in multiples of the risk
RISK_RS, MAX_EXPOSURE, LEVERAGE = 400.0, 100000.0, 5.0
TOP, MIN_SHOW = 5, 3
INDEXES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX", "NIFTYFPI"}
# F&O list saved on 08 Dec 2026, used only if Kite's instrument list is down
FALLBACK = """
360ONE ABB ABCAPITAL ACUTAAS ADANIENSOL ADANIENT ADANIGREEN ADANIPORTS ADANIPOWER ALKEM AMBER
AMBUJACEM ANANDRATHI ANGELONE APARINDS APLAPOLLO APOLLOHOSP ASHOKLEY ASIANPAINT ASTRAL
ATHERENERG AUBANK AUROPHARMA AXISBANK BAJAJ-AUTO BAJAJFINSV BAJFINANCE BANDHANBNK BANKBARODA
BANKINDIA BDL BEL BHARATFORG BHARTIARTL BHEL BIOCON BLUESTARCO BOSCHLTD BPCL BRITANNIA BSE CAMS
CANBK CDSL CGPOWER CHOLAFIN CIPLA COALINDIA COCHINSHIP COFORGE COLPAL CONCOR COROMANDEL CROMPTON
CUB CUMMINSIND DABUR DATAPATTNS DELHIVERY DIVISLAB DIXON DLF DMART DRREDDY EICHERMOT ENRIN
ETERNAL FEDERALBNK FORCEMOT FORTIS GAIL GLENMARK GMRAIRPORT GODFRYPHLP GODREJCP GODREJPROP
GRASIM GVT&D HAL HAVELLS HCLTECH HDFCAMC HDFCBANK HDFCLIFE HEROMOTOCO HINDALCO HINDPETRO
HINDUNILVR HINDZINC HYUNDAI ICICIBANK ICICIGI ICICILIFE IDEA IDFCFIRSTB INDHOTEL INDIANB INDIGO
INDUSINDBK INDUSTOWER INFY INOXWIND IOC IRFC ITC JINDALSTEL JIOFIN JSWENERGY JSWSTEEL JUBLFOOD
KALYANKJIL KARURVYSYA KAYNES KEI KFINTECH KOTAKBANK KPITTECH LAURUSLABS LICHSGFIN LICI LODHA LT
LTF LTM LUPIN M&M MAHABANK MANAPPURAM MANKIND MARICO MARUTI MAXHEALTH MAZDOCK MCX MFSL MOTHERSON
MOTILALOFS MPHASIS MUTHOOTFIN NAM-INDIA NATIONALUM NAUKRI NAVINFLUOR NBCC NESTLEIND NHPC NMDC
NTPC NYKAA OBEROIRLTY OFSS OIL ONGC PAGEIND PATANJALI PAYTM PERSISTENT PETRONET PFC PGEL
PHOENIXLTD PIDILITIND PIIND PNB PNBHOUSING POLICYBZR POLYCAB POWERGRID POWERINDIA PREMIERENE
PRESTIGE RADICO RBLBANK RECLTD RELIANCE RVNL SAGILITY SAIL SBICARD SBILIFE SBIN SHREECEM
SHRIRAMFIN SIEMENS SOLARINDS SONACOMS SRF SUNPHARMA SUPREMEIND SUZLON SWIGGY SYRMA TATACONSUM
TATAELXSI TATAPOWER TATASTEEL TCS TECHM TIINDIA TITAN TMPV TORNTPHARM TRENT TVSMOTOR UJJIVANSFB
ULTRACEMCO UNIONBANK UNITDSPR UNOMINDA UPL VBL VEDL VMM VOLTAS WAAREEENER WIPRO YESBANK
ZYDUSLIFE
"""


def fo_universe():
    try:
        r = requests.get("https://api.kite.trade/instruments/NFO", headers=UA, timeout=30)
        r.raise_for_status()
        df = pd.read_csv(io.StringIO(r.text), usecols=["name", "instrument_type"])
        names = sorted(set(df.loc[df.instrument_type == "FUT", "name"]) - INDEXES)
        if len(names) > 100:
            return names, "Kite instrument list"
    except Exception as exc:
        print(f"(Kite F&O list unavailable, using saved list: {exc})", file=sys.stderr)
    return FALLBACK.split(), "saved F&O list"


def tick_sizes():
    """NSE tick size per stock from Kite's instrument list; {} if it is down."""
    try:
        r = requests.get("https://api.kite.trade/instruments/NSE", headers=UA, timeout=30)
        r.raise_for_status()
        df = pd.read_csv(io.StringIO(r.text), usecols=["tradingsymbol", "tick_size", "segment"])
        df = df[(df.segment == "NSE") & (df.tick_size > 0)]
        return dict(zip(df.tradingsymbol, df.tick_size.astype(float)))
    except Exception as exc:
        print(f"(Kite tick sizes unavailable, using NSE price bands: {exc})", file=sys.stderr)
        return {}


def band_tick(price):
    """NSE tick size by price band, used only when Kite's list is down."""
    for top, tick in ((250, 0.01), (1000, 0.05), (5000, 0.1), (10000, 0.5), (20000, 1.0)):
        if price < top:
            return tick
    return 5.0


def to_tick(x, tick, how):
    n = x / tick
    n = math.ceil(n - 1e-9) if how == "up" else math.floor(n + 1e-9) if how == "down" else round(n)
    return round(n * tick, 2)


def candles(sym, asof):
    ysym = sym.replace("^", "%5E") if sym.startswith("^") else sym.replace("&", "%26") + ".NS"
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ysym}?interval=5m&range=1mo"
    for attempt in range(3):
        try:
            res = requests.get(url, headers=UA, timeout=20).json()["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            idx = pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert(TZ)
            df = pd.DataFrame({"o": q["open"], "h": q["high"], "l": q["low"], "c": q["close"],
                               "v": q["volume"]}, index=idx).dropna()
            df = df[(df.index.second == 0) & (df.index.minute % 5 == 0)]
            df = df[~df.index.duplicated(keep="last")].astype(float)
            return sym, df[df.index + pd.Timedelta(minutes=5) <= asof]  # completed bars only
        except Exception:
            time.sleep(1 + attempt)
    return sym, None


def rsi(close, n=RSI_N):
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)


def pivots(a, kind):
    out = []
    for i in range(PIV_L, len(a) - PIV_R):
        left, right = a[i - PIV_L:i], a[i + 1:i + PIV_R + 1]
        if kind == "low" and a[i] < left.min() and a[i] <= right.min():
            out.append(i)
        elif kind == "high" and a[i] > left.max() and a[i] >= right.max():
            out.append(i)
    return out


def key_levels(d, today):
    past = d[d.index.date < today]
    days = sorted(set(past.index.date))
    if len(days) < 2:
        return None
    y = past[past.index.date == days[-1]]
    H, L, C = y.h.max(), y.l.min(), y.c.iloc[-1]
    P, BC = (H + L + C) / 3, (H + L) / 2
    swings = []
    for dd in days[-10:-1]:                      # day highs/lows of the 9 days before yesterday
        day = past[past.index.date == dd]
        swings += [day.h.max(), day.l.min()]
    recent = past[past.index.date >= days[-min(10, len(days))]]
    m15 = recent.resample("15min").agg({"h": "max", "l": "min"}).dropna()
    for col, fn in (("h", np.max), ("l", np.min)):  # major 15m swings: 3 hours each side
        a = m15[col].values
        swings += [a[i] for i in range(12, len(a) - 12) if a[i] == fn(a[i - 12:i + 13])]
    return {"PDH": H, "PDL": L, "Prev close": C, "Old swing": swings,
            "Pivot/CPR": [P, BC, 2 * P - BC, 2 * P - L, 2 * P - H, P + (H - L), P - (H - L)]}


def level_hits(p, lv, open_today, first_bar):
    def near(x, tol):
        return x > 0 and abs(p - x) / x * 100 <= tol
    hits = [k for k in ("PDH", "PDL") if near(lv[k], PDHL_TOL)]
    if any(near(x, LVL_TOL) for x in lv["Old swing"]):
        hits.append("Old swing")
    if near(lv["Prev close"], LVL_TOL):
        hits.append("Prev close")
    open_is_close = abs(open_today - lv["Prev close"]) / lv["Prev close"] * 100 < 0.1
    if not first_bar and not open_is_close and near(open_today, LVL_TOL):
        hits.append("Today open")             # a 9:15 swing always sits at the open: not counted
    if any(near(x, LVL_TOL) for x in lv["Pivot/CPR"]):
        hits.append("Pivot/CPR")
    strong = sum(h in ("PDH", "PDL", "Old swing") for h in hits)
    normal = sum(h in ("Prev close", "Today open") for h in hits)
    stars = 3 if strong and strong + normal >= 2 else 2 if strong else 1 if hits else 0
    return hits, stars


def charges(entry, exit_, qty, side):
    """Zerodha equity intraday: brokerage, STT, exchange, SEBI, stamp duty, GST."""
    buy, sell = (entry, exit_) if side == "LONG" else (exit_, entry)
    bt, st = buy * qty, sell * qty
    brk = min(20, 0.0003 * bt) + min(20, 0.0003 * st)
    exch, sebi = 0.0000297 * (bt + st), 1e-6 * (bt + st)
    return brk + exch + sebi + 0.00025 * st + 0.00003 * bt + 0.18 * (brk + exch + sebi)


def scan_stock(sym, d, today, nifty_chg, tick=None):
    if d is None or len(d) < 300:
        return []
    is_today = d.index.date == today
    if is_today.sum() < PIV_L:
        return []
    first = int(np.argmax(is_today))
    lv = key_levels(d, today)
    if lv is None:
        return []
    t = d.iloc[first:]
    vwap = ((t.h + t.l + t.c) / 3 * t.v).sum() / t.v.sum() if t.v.sum() > 0 else np.nan
    r = rsi(d.c).values
    lo, hi, cl = d.l.values, d.h.values, d.c.values
    price, out = cl[-1], []
    for kind in ("low", "high"):
        side = "LONG" if kind == "low" else "SHORT"
        a = lo if kind == "low" else hi
        piv = pivots(a, kind)
        best = {}
        for i2 in reversed([i for i in piv if i >= first]):   # latest swing today first
            for i1 in reversed([i for i in piv if i < i2]):
                if i2 - i1 > MAX_BARS:
                    break
                if i2 - i1 < MIN_BARS:
                    continue
                p1, p2, r1, r2 = a[i1], a[i2], r[i1], r[i2]
                if kind == "low":
                    typ = "Regular" if p2 < p1 and r2 > r1 else "Hidden" if p2 > p1 and r2 < r1 else None
                else:
                    typ = "Regular" if p2 > p1 and r2 < r1 else "Hidden" if p2 < p1 and r2 > r1 else None
                if typ is None or (typ in best and best[typ]["i2"] != i2):
                    continue
                mid = a[i1 + 1:i2]                 # no candle beyond the two swings in between
                if kind == "low" and (mid < min(p1, p2) * 0.999).any():
                    continue
                if kind == "high" and (mid > max(p1, p2) * 1.001).any():
                    continue
                if typ not in best or abs(r2 - r1) > best[typ]["gap"]:
                    neck = hi[i1:i2 + 1].max() if kind == "low" else lo[i1:i2 + 1].min()
                    best[typ] = dict(i1=i1, i2=i2, p2=p2, r1=r1, r2=r2, gap=abs(r2 - r1), neck=neck)
        for typ, s in best.items():
            i2, p2 = s["i2"], s["p2"]
            sgn = 1 if side == "LONG" else -1
            tk = tick or band_tick(p2)
            stop_dir, entry_dir = ("down", "up") if side == "LONG" else ("up", "down")
            stop = to_tick(p2 * (1 - sgn * 0.0005), tk, stop_dir)
            if (side == "LONG" and (lo[i2 + 1:] <= stop).any()) or (side == "SHORT" and (hi[i2 + 1:] >= stop).any()):
                continue                           # swing already broken
            # Entry = stop-entry order just beyond the trigger (the high/low between the two swings).
            # Backtest: entering at market even 5-10 min late loses most of the edge; the trigger does not.
            entry = to_tick(s["neck"] * (1 + sgn * TRIGGER_BUFFER), tk, entry_dir)
            risk = sgn * (entry - stop)
            if risk <= 0:
                continue
            triggered = bool(sgn * (price - s["neck"]) > 0)   # already beyond the trigger: too late
            qty = int(min(RISK_RS / risk, MAX_EXPOSURE / entry))
            if qty < 1:
                continue
            risk_pct = risk / entry * 100
            vwap_dist = sgn * (vwap - price) / price * 100 if vwap == vwap else 0.0
            hits, stars = level_hits(p2, lv, t.o.iloc[0], i2 == first)
            nifty_ok = nifty_chg is None or sgn * nifty_chg > 0
            need = 3 if typ == "Hidden" else 2
            problems = []
            if s["gap"] <= MIN_GAP:
                problems.append(f"RSI gap only {s['gap']:.1f}")
            if stars < need:
                problems.append("needs 3 stars" if need == 3 else "no strong level")
            if vwap_dist > VWAP_MAX:
                problems.append(f"{vwap_dist:.1f}% beyond VWAP")
            target = to_tick(entry + sgn * TARGET_R * risk, tk, "near")
            out.append(dict(
                stock=sym, side=side, type=typ, stars=stars, levels=hits, gap=round(s["gap"], 1),
                rsi1=round(s["r1"], 1), rsi2=round(s["r2"], 1),
                swing_time=d.index[i2].strftime("%H:%M"), swing_price=round(p2, 2),
                swing1_time=d.index[s["i1"]].strftime("%d %b %H:%M"), trigger=round(s["neck"], 2),
                triggered=triggered, price=round(price, 2), tick=tk,
                entry=entry, stop=stop, target=target, qty=qty, risk_rs=round(qty * risk),
                margin_rs=round(qty * entry / LEVERAGE), charges_rs=round(charges(entry, target, qty, side)),
                risk_pct=round(risk_pct, 2), nifty_ok=bool(nifty_ok), risk_ok=bool(risk_pct >= MIN_RISK_PCT),
                problems=problems))
    return out


def fmt(x, tick):
    return f"{x:,.{2 if tick < 0.1 else 1 if tick < 1 else 0}f}"


def main():
    ap = argparse.ArgumentParser(description="RSI divergence scan for NSE F&O stocks")
    ap.add_argument("--asof", help='IST time "YYYY-MM-DD HH:MM" to replay (default: now)')
    ap.add_argument("--json", help="also save every candidate to this JSON file")
    args = ap.parse_args()
    asof = pd.Timestamp(args.asof, tz=TZ) if args.asof else pd.Timestamp.now(tz=TZ)
    today = asof.date()
    names, source = fo_universe()
    ticks = tick_sizes()
    with ThreadPoolExecutor(12) as ex:
        data = dict(ex.map(lambda s: candles(s, asof), names + ["^NSEI"]))
    nifty = data.pop("^NSEI")
    ok = {k: v for k, v in data.items() if v is not None and len(v)}
    if len(ok) < len(names) * 0.5:
        sys.exit(f"Data problem: candles loaded for only {len(ok)} of {len(names)} stocks. Try again in a minute.")
    head = f"📊 RSI divergence · {asof:%a} {asof.day} {asof:%b} · {asof.hour}:{asof:%M}"
    if not any((v.index.date == today).any() for v in ok.values()):
        print(f"{head}\n\nMarket closed today (holiday or weekend). No scan 🏖️")
        return
    nt = None if nifty is None else nifty[nifty.index.date == today]
    nifty_chg = None if nt is None or nt.empty else (nt.c.iloc[-1] / nt.o.iloc[0] - 1) * 100

    rows = []
    for sym, d in ok.items():
        try:
            rows += scan_stock(sym, d, today, nifty_chg, ticks.get(sym))
        except Exception as exc:
            print(f"({sym} skipped: {exc})", file=sys.stderr)

    def rank(x):
        return (-x["stars"], x["type"] != "Regular", -x["gap"])
    tradable = [x for x in rows if x["nifty_ok"] and x["risk_ok"]]
    late = [x for x in tradable if x["triggered"] and not x["problems"]]
    waiting = [x for x in tradable if not x["triggered"]]
    good = sorted([x for x in waiting if not x["problems"]], key=rank)
    picks = good[:TOP]
    if len(picks) < MIN_SHOW:                      # fill to 3 with the next best, marked weaker
        spare = sorted([x for x in waiting if x["problems"] and x["gap"] > FILL_GAP],
                       key=lambda x: (len(x["problems"]),) + rank(x))
        picks += spare[:MIN_SHOW - len(picks)]

    print(f"{head}\n")
    if nifty_chg is None:
        print("⚠️ Nifty data missing today, so the Nifty filter was skipped\n")
    if not picks:
        print("No clean setup today. No setup = no trade ✅")
    else:
        for k, x in enumerate(picks, 1):
            mark = " ⚠️" if x["problems"] else ""
            way = "🟢 BUY above" if x["side"] == "LONG" else "🔴 SELL below"
            print(f"{k}. {x['stock']}{mark} {way} {fmt(x['entry'], x['tick'])}\n"
                  f"   - SL {fmt(x['stop'], x['tick'])} · Target {fmt(x['target'], x['tick'])}")
        weak = " · ⚠️ = weaker pick" if any(x["problems"] for x in picks) else ""
        print(f"\nOrder valid till {ORDER_VALID_TILL}{weak}")
    print(f"(scanned {len(ok)} stocks · {len(rows)} divergences · {len(good)} passed · {len(late)} already "
          f"triggered · {source})", file=sys.stderr)
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"asof": str(asof), "nifty_chg": nifty_chg, "picks": picks, "all": rows}, f, indent=1, default=str)


if __name__ == "__main__":
    main()
