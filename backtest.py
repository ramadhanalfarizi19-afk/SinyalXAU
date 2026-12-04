import os
import random
import sys
from datetime import datetime, timedelta, timezone
from statistics import mean, pstdev

import requests

import bot  # memakai find_signals dan calc_atr dari bot.py

SPREAD = 0.30     # biaya per transaksi (poin). 1 poin kira-kira $1 per 0,01 lot
SL_ATR = 1.2      # SL = 1,2 x ATR (sama untuk strategi klasik)
RR = 1.5          # TP = 1,5 x jarak SL
MAX_HOLD = 24     # tutup paksa setelah 24 candle (2 jam)


def get_data():
    r = requests.get(
        "https://api.twelvedata.com/time_series",
        params={
            "symbol": "XAU/USD",
            "interval": "5min",
            "outputsize": 5000,
            "order": "asc",
            "timezone": "UTC",
            "apikey": os.environ.get("TD_API_KEY", ""),
        },
        timeout=60,
    )
    data = r.json()
    if data.get("status") == "error" or "values" not in data:
        raise RuntimeError(f"Data error: {data}")
    out = []
    for v in data["values"]:
        t = datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        out.append({"t": t, "o": float(v["open"]), "h": float(v["high"]), "l": float(v["low"]), "c": float(v["close"])})
    return out


def make(i, side, c, a):
    entry = c[i]["c"]
    if side == "BUY":
        sl = entry - SL_ATR * a
        return (i, side, entry, sl, entry + RR * (entry - sl))
    sl = entry + SL_ATR * a
    return (i, side, entry, sl, entry - RR * (sl - entry))


def ema(vals, p):
    k = 2 / (p + 1)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def rsi_calc(vals, p=14):
    out = [None] * len(vals)
    if len(vals) <= p:
        return out
    gains = [max(vals[i] - vals[i - 1], 0) for i in range(1, p + 1)]
    losses = [max(vals[i - 1] - vals[i], 0) for i in range(1, p + 1)]
    ag, al = sum(gains) / p, sum(losses) / p
    out[p] = 100 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(p + 1, len(vals)):
        d = vals[i] - vals[i - 1]
        ag = (ag * (p - 1) + max(d, 0)) / p
        al = (al * (p - 1) + max(-d, 0)) / p
        out[i] = 100 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def sig_ema(c, atr):
    closes = [x["c"] for x in c]
    e20, e50 = ema(closes, 20), ema(closes, 50)
    out = []
    for i in range(60, len(c)):
        a, x = atr[i], c[i]
        if a is None:
            continue
        if e20[i] > e50[i] and x["c"] > e50[i] and x["l"] <= e20[i] and x["c"] > e20[i] and x["c"] > x["o"]:
            out.append(make(i, "BUY", c, a))
        elif e20[i] < e50[i] and x["c"] < e50[i] and x["h"] >= e20[i] and x["c"] < e20[i] and x["c"] < x["o"]:
            out.append(make(i, "SELL", c, a))
    return out


def sig_bb(c, atr):
    closes = [x["c"] for x in c]
    rsi = rsi_calc(closes, 14)
    out = []
    for i in range(30, len(c)):
        a = atr[i]
        if a is None or rsi[i] is None:
            continue
        w = closes[i - 19 : i + 1]
        m, sd = mean(w), pstdev(w)
        if closes[i] < m - 2 * sd and rsi[i] < 30:
            out.append(make(i, "BUY", c, a))
        elif closes[i] > m + 2 * sd and rsi[i] > 70:
            out.append(make(i, "SELL", c, a))
    return out


def sig_donchian(c, atr):
    out = []
    for i in range(21, len(c)):
        a = atr[i]
        if a is None:
            continue
        hh = max(x["h"] for x in c[i - 20 : i])
        ll = min(x["l"] for x in c[i - 20 : i])
        if c[i]["c"] > hh:
            out.append(make(i, "BUY", c, a))
        elif c[i]["c"] < ll:
            out.append(make(i, "SELL", c, a))
    return out


def sig_random(c, atr, seed):
    rnd = random.Random(seed)
    out = []
    for i in range(30, len(c) - 1, 12):
        a = atr[i]
        if a is None:
            continue
        out.append(make(i, rnd.choice(["BUY", "SELL"]), c, a))
    return out


def simulate(c, signals):
    """Satu posisi dalam satu waktu. Jika SL dan TP kena di candle yang sama, dianggap SL dulu."""
    trades = []
    busy_until = -1
    for i, side, entry, sl, tp in signals:
        if i <= busy_until:
            continue
        end = min(i + MAX_HOLD, len(c) - 1)
        exit_price, exit_j = c[end]["c"], end
        for j in range(i + 1, end + 1):
            hi, lo = c[j]["h"], c[j]["l"]
            if side == "BUY":
                if lo <= sl:
                    exit_price, exit_j = sl, j
                    break
                if hi >= tp:
                    exit_price, exit_j = tp, j
                    break
            else:
                if hi >= sl:
                    exit_price, exit_j = sl, j
                    break
                if lo <= tp:
                    exit_price, exit_j = tp, j
                    break
        gross = (exit_price - entry) if side == "BUY" else (entry - exit_price)
        trades.append((i, gross))
        busy_until = exit_j
    return trades


def stats(trades, spread):
    if not trades:
        return "n=0"
    pnl = [g - spread for _, g in trades]
    wins = [p for p in pnl if p > 0]
    loss = [-p for p in pnl if p <= 0]
    pf = (sum(wins) / sum(loss)) if loss and sum(loss) > 0 else float("inf")
    eq, peak, dd = 0.0, 0.0, 0.0
    for p in pnl:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return f"n={len(pnl)} win={100 * len(wins) / len(pnl):.0f}% PF={pf:.2f} net={sum(pnl):+.1f} maxDD={dd:.1f}"


def report(name, trades, n_candles):
    cut = int(n_candles * 0.6)
    late = [t for t in trades if t[0] >= cut]
    print(name)
    print("  Semua data, tanpa spread :", stats(trades, 0.0))
    print(f"  Semua data, spread {SPREAD}   :", stats(trades, SPREAD))
    print(f"  40% terakhir, spread {SPREAD}:", stats(late, SPREAD))
    print()


def run(c):
    atr = bot.calc_atr(c)
    n = len(c)
    wib = lambda t: (t + timedelta(hours=7)).strftime("%d-%m %H:%M")
    print(f"Data: {n} candle M5, {wib(c[0]['t'])} sampai {wib(c[-1]['t'])} WIB")
    print(f"Aturan: SL {SL_ATR}xATR, TP {RR}xSL, maks tahan {MAX_HOLD} candle, spread {SPREAD} poin")
    print("PF = untung kotor / rugi kotor. PF di atas 1 dan n di atas 100 baru layak dilirik.")
    print("net dan maxDD dalam poin (kira-kira dolar per 0,01 lot).")
    print()

    report("1. BO + FVG (bot sekarang)", simulate(c, bot.find_signals(c)), n)
    report("2. EMA20/50 tren + pullback", simulate(c, sig_ema(c, atr)), n)
    report("3. Bollinger + RSI (balik arah)", simulate(c, sig_bb(c, atr)), n)
    report("4. Donchian 20 breakout", simulate(c, sig_donchian(c, atr)), n)

    rand_trades = []
    for seed in range(1, 6):
        rand_trades += simulate(c, sig_random(c, atr, seed))
    report("5. PEMBANDING: masuk acak (gabungan 5 percobaan)", rand_trades, n)
    print("Kalau strategi tidak jauh lebih baik dari pembanding acak, anggap belum ada keunggulan.")


class Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, x):
        for s in self.streams:
            s.write(x)

    def flush(self):
        for s in self.streams:
            s.flush()


def main():
    import io

    buf = io.StringIO()
    real = sys.stdout
    sys.stdout = Tee(real, buf)
    ok = True
    try:
        run(get_data())
    except Exception as e:
        print("ERROR:", e)
        ok = False
    sys.stdout = real

    # kirim hasil ke Telegram supaya tidak perlu membuka log GitHub
    text = buf.getvalue()
    if os.environ.get("TG_TOKEN") and os.environ.get("TG_CHAT_ID"):
        for k in range(0, len(text), 3800):
            bot.send_telegram(text[k : k + 3800])
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
