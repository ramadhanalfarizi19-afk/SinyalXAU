import io
import os
import sys
from datetime import timedelta
from statistics import mean

import backtest as bt
import bot

H = 36                          # lihat 36 candle M5 ke depan (3 jam) setelah entry
LEVELS = [2, 3, 4, 6, 8, 10, 12, 15]   # level profit yang diperiksa (poin)
M15_SWING = 3
M15_BODY = 0.5                  # body BO M15 minimal x ATR M15
RETEST_M5 = 24                  # retest dicari maksimal 24 candle M5 (2 jam) setelah BO M15


def to_m15(c5):
    groups = {}
    for x in c5:
        key = x["t"].replace(minute=(x["t"].minute // 15) * 15, second=0, microsecond=0)
        groups.setdefault(key, []).append(x)
    out = []
    for key in sorted(groups):
        g = groups[key]
        if len(g) < 3:
            continue
        out.append(
            {
                "t": key,
                "o": g[0]["o"],
                "h": max(x["h"] for x in g),
                "l": min(x["l"] for x in g),
                "c": g[-1]["c"],
            }
        )
    return out


def bo_events_m15(c):
    """BO valid di M15: close menembus swing terakhir dengan body cukup besar."""
    L = M15_SWING
    atr = bot.calc_atr(c)
    last_high = last_low = None
    ev = []
    for i in range(len(c)):
        if i >= 2 * L:
            p = i - L
            win = c[p - L : p + L + 1]
            if c[p]["h"] == max(x["h"] for x in win):
                last_high = c[p]["h"]
            if c[p]["l"] == min(x["l"] for x in win):
                last_low = c[p]["l"]
        a = atr[i]
        if a is None:
            continue
        x = c[i]
        body = abs(x["c"] - x["o"])
        prev = c[i - 1]["c"] if i > 0 else x["c"]
        t_close = x["t"] + timedelta(minutes=15)
        if last_high is not None and x["c"] > last_high and prev <= last_high and body >= a * M15_BODY:
            ev.append((t_close, "BUY", last_high))
        if last_low is not None and x["c"] < last_low and prev >= last_low and body >= a * M15_BODY:
            ev.append((t_close, "SELL", last_low))
    return ev


def signals_m15_m5(c5, atr5, events):
    """Arah dari BO M15, entry di candle M5 saat harga retest level lalu ditutup searah."""
    out = []
    n = len(c5)
    for t_close, side, level in events:
        start = next((k for k, x in enumerate(c5) if x["t"] >= t_close), None)
        if start is None:
            continue
        for j in range(start, min(start + RETEST_M5, n)):
            a = atr5[j]
            if a is None:
                continue
            x = c5[j]
            if side == "BUY" and x["l"] <= level + 0.2 * a and x["c"] > level and x["c"] > x["o"]:
                sl = min(x["l"], x["c"] - bot.SL_ATR * a) - bot.SL_BUF * a
                out.append((j, "BUY", x["c"], sl, x["c"] + bot.RR * (x["c"] - sl)))
                break
            if side == "SELL" and x["h"] >= level - 0.2 * a and x["c"] < level and x["c"] < x["o"]:
                sl = max(x["h"], x["c"] + bot.SL_ATR * a) + bot.SL_BUF * a
                out.append((j, "SELL", x["c"], sl, x["c"] - bot.RR * (sl - x["c"])))
                break
    return sorted(out)


def excursions(c, signals):
    """Untuk tiap sinyal: profit mengambang maks (MFE) dan rugi mengambang maks (MAE).
    Jika SL kena, hanya candle sebelum candle SL yang dihitung (konservatif)."""
    rows = []
    n = len(c)
    for i, side, entry, sl, tp in signals:
        if i + H >= n:
            continue
        risk = abs(entry - sl)
        mfe = mae = 0.0
        stopped = False
        reached = {k: False for k in LEVELS}
        for j in range(i + 1, i + H + 1):
            hi, lo = c[j]["h"], c[j]["l"]
            fav = (hi - entry) if side == "BUY" else (entry - lo)
            adv = (entry - lo) if side == "BUY" else (hi - entry)
            if adv >= risk:
                stopped = True
                break
            mfe = max(mfe, fav)
            mae = max(mae, adv)
            for k in LEVELS:
                if fav >= k:
                    reached[k] = True
        rows.append({"risk": risk, "mfe": mfe, "mae": mae, "stopped": stopped, "reached": reached})
    return rows


def pct(vals, p):
    s = sorted(vals)
    return s[int(p * (len(s) - 1))] if s else 0.0


def f3(vals):
    if not vals:
        return "tidak ada data"
    return f"median={pct(vals, .5):.1f}  p75={pct(vals, .75):.1f}  p90={pct(vals, .9):.1f}"


def report(name, sigs, c):
    rows = excursions(c, sigs)
    n = len(rows)
    print(name)
    if n < 10:
        print(f"  sinyal terlalu sedikit untuk disimpulkan (n={n})")
        print()
        return
    stopped = [r for r in rows if r["stopped"]]
    surv = [r for r in rows if not r["stopped"]]
    print(f"  n={n} | rata-rata jarak SL = {mean(r['risk'] for r in rows):.1f} poin")
    print(f"  Kena SL dalam {H * 5 // 60} jam: {100 * len(stopped) / n:.0f}% ({len(stopped)} dari {n})")
    print("  PROFIT mengambang maks (MFE) sebelum balik arah / SL:")
    print("   semua       :", f3([r["mfe"] for r in rows]))
    print("   yang kena SL:", f3([r["mfe"] for r in stopped]))
    print("   yang selamat:", f3([r["mfe"] for r in surv]))
    print("  RUGI mengambang maks (MAE) pada yang tidak kena SL:")
    print("   ", f3([r["mae"] for r in surv]))
    print("  Peluang mencapai +k poin sebelum SL, dan lanjut ke level berikut:")
    for idx, k in enumerate(LEVELS):
        cnt = sum(1 for r in rows if r["reached"][k])
        line = f"   +{k:>2}: {100 * cnt / n:3.0f}%"
        if idx + 1 < len(LEVELS) and cnt > 0:
            nxt = sum(1 for r in rows if r["reached"][LEVELS[idx + 1]])
            line += f"  -> lanjut ke +{LEVELS[idx + 1]}: {100 * nxt / cnt:.0f}%"
        print(line)
    print()


def run(c5):
    atr5 = bot.calc_atr(c5)
    c15 = to_m15(c5)
    events = bo_events_m15(c15)
    sig_a = bot.find_signals(c5)
    sig_b = signals_m15_m5(c5, atr5, events)
    wib = lambda t: (t + timedelta(hours=7)).strftime("%d-%m %H:%M")
    print(f"Data: {len(c5)} candle M5, {wib(c5[0]['t'])} sampai {wib(c5[-1]['t'])} WIB")
    print("Satuan: poin = $1 pergerakan harga = 10 pips jika 1 pip = $0,10.")
    print(f"Tiap entry diikuti {H} candle M5 ke depan. Entry di close candle sinyal.")
    print("Ini rata-rata data lampau, bukan jaminan.")
    print()
    report("A. Bot sekarang (M5 BO + FVG)", sig_a, c5)
    report(f"B. Arah M15 BO + retest M5 ({len(events)} BO M15)", sig_b, c5)


def main():
    buf = io.StringIO()
    real = sys.stdout
    sys.stdout = bt.Tee(real, buf)
    ok = True
    try:
        run(bt.get_data())
    except Exception as e:
        print("ERROR:", e)
        ok = False
    sys.stdout = real
    text = buf.getvalue()
    if os.environ.get("TG_TOKEN") and os.environ.get("TG_CHAT_ID"):
        for k in range(0, len(text), 3800):
            bot.send_telegram(text[k : k + 3800])
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
