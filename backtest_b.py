import io
import math
import os
import random
import sys
from statistics import mean

import analisis as an
import backtest as bt
import bot

SPREAD = bt.SPREAD   # 0.30 poin
HOLD = 36            # tahan maksimal 36 candle M5 (3 jam)
VARIANTS = [
    ("1.5R", "R", 1.5),
    ("2R", "R", 2.0),
    ("3R", "R", 3.0),
    ("+8 poin", "P", 8.0),
    ("+12 poin", "P", 12.0),
    ("+15 poin", "P", 15.0),
]


def retp(signals, mode, val):
    """Ganti TP: kelipatan jarak SL (R) atau jumlah poin tetap (P)."""
    out = []
    for i, side, entry, sl, _ in signals:
        d = val * abs(entry - sl) if mode == "R" else val
        out.append((i, side, entry, sl, entry + d if side == "BUY" else entry - d))
    return out


def metrics(trades, spread):
    if not trades:
        return {"n": 0, "win": 0.0, "pf": 0.0, "net": 0.0, "dd": 0.0}
    pnl = [g - spread for _, g in trades]
    wins = [p for p in pnl if p > 0]
    loss = [-p for p in pnl if p <= 0]
    pf = (sum(wins) / sum(loss)) if loss and sum(loss) > 0 else 99.0
    eq = peak = dd = 0.0
    for p in pnl:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {"n": len(pnl), "win": 100 * len(wins) / len(pnl), "pf": pf, "net": sum(pnl), "dd": dd}


def sig_random_b(c, atr, seed):
    """Entri acak dengan aturan SL yang sama seperti skema B (pembanding)."""
    rnd = random.Random(seed)
    out = []
    for i in range(30, len(c) - 1, 12):
        a = atr[i]
        if a is None:
            continue
        x = c[i]
        if rnd.choice(["BUY", "SELL"]) == "BUY":
            sl = min(x["l"], x["c"] - bot.SL_ATR * a) - bot.SL_BUF * a
            out.append((i, "BUY", x["c"], sl, x["c"] + bot.RR * (x["c"] - sl)))
        else:
            sl = max(x["h"], x["c"] + bot.SL_ATR * a) + bot.SL_BUF * a
            out.append((i, "SELL", x["c"], sl, x["c"] - bot.RR * (sl - x["c"])))
    return out


def block(name, trades_fn, n_sig, avg_risk, n_candles):
    cut = int(n_candles * 0.6)
    margin = 98 / math.sqrt(n_sig) if n_sig > 0 else 0
    print(f"{name}")
    print(f"  sinyal={n_sig}, SL rata-rata {avg_risk:.1f} poin, margin win rate sekitar +-{margin:.0f}%")
    if n_sig < 10:
        print("  terlalu sedikit untuk disimpulkan")
        print()
        return
    for label, mode, val in VARIANTS:
        tr = trades_fn(mode, val)
        m = metrics(tr, SPREAD)
        m0 = metrics(tr, 0.0)
        ml = metrics([t for t in tr if t[0] >= cut], SPREAD)
        print(
            f"  TP {label:<8}: n={m['n']} win={m['win']:.0f}% PF={m['pf']:.2f} "
            f"net={m['net']:+.0f} DD={m['dd']:.0f} | tanpa spread PF={m0['pf']:.2f} "
            f"| 40% akhir PF={ml['pf']:.2f} (n={ml['n']})"
        )
    print()


def run(c5):
    bt.MAX_HOLD = HOLD
    atr5 = bot.calc_atr(c5)
    events = an.bo_events_m15(an.to_m15(c5))
    sig_a = bot.find_signals(c5)
    sig_b = an.signals_m15_m5(c5, atr5, events)
    sig_bc = [s for s in sig_b if abs(s[2] - s[3]) <= bot.MAX_SL_POINTS]
    n = len(c5)

    from datetime import timedelta

    wib = lambda t: (t + timedelta(hours=7)).strftime("%d-%m %H:%M")
    print(f"Data: {n} candle M5, {wib(c5[0]['t'])} sampai {wib(c5[-1]['t'])} WIB")
    print(f"Spread {SPREAD} poin, tahan maks {HOLD} candle, satu posisi dalam satu waktu.")
    print("PF di atas 1 dan n di atas 100 baru layak dilirik. net dan DD dalam poin (kira-kira $ per 0,01 lot).")
    print("1R = jarak SL. DD = penurunan terdalam.")
    print()

    def tf(sigs):
        return lambda mode, val: bt.simulate(c5, retp(sigs, mode, val))

    def risk(sigs):
        return mean(abs(s[2] - s[3]) for s in sigs) if sigs else 0.0

    block("A. Bot sekarang (M5 BO + FVG, SL maks 8 poin)", tf(sig_a), len(sig_a), risk(sig_a), n)
    block(f"B. Arah M15 BO + retest M5 ({len(events)} BO M15)", tf(sig_b), len(sig_b), risk(sig_b), n)
    block(f"B2. Seperti B, hanya yang SL <= {bot.MAX_SL_POINTS:.0f} poin", tf(sig_bc), len(sig_bc), risk(sig_bc), n)

    def rand_fn(mode, val):
        tr = []
        for seed in range(1, 6):
            tr += bt.simulate(c5, retp(sig_random_b(c5, atr5, seed), mode, val))
        return tr

    rs = sig_random_b(c5, atr5, 1)
    block("C. PEMBANDING: masuk acak, SL aturan B (gabungan 5 percobaan)", rand_fn, len(rs) * 5, risk(rs), n)
    print("B harus jauh lebih baik dari C di TP yang sama, dan tetap baik di 40% akhir.")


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
