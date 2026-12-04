import io
import os
import sys
from statistics import mean

import analisis as an
import backtest as bt
import bot

H = 48                       # lihat 48 candle M5 ke depan (4 jam) setelah entry
SPREAD = bt.SPREAD           # 0.30 poin per posisi
TP_R = 1.5                   # TP asli = 1,5 x jarak SL awal
LEVELS = [2, 3, 4, 6, 8, 10, 12, 15, 20]   # kedalaman floating loss yang diperiksa (poin)
SPACINGS = [3.0, 5.0]        # jarak antar layer (poin)
KS = [1, 2, 3]               # jumlah layer tambahan
BUFFER = 1.0                 # keluar saat harga kembali ke rata-rata entry + 1 poin


def pct(vals, p):
    s = sorted(vals)
    return s[int(p * (len(s) - 1))] if s else 0.0


def ladder(c, signals):
    """Tanpa SL: seberapa dalam harga turun, dan apakah akhirnya TP asli tercapai."""
    n = len(c)
    rows = []
    for i, side, entry, sl, tp in signals:
        if i + H >= n:
            continue
        d = 1 if side == "BUY" else -1
        R = abs(entry - sl)
        T = TP_R * R
        first = {k: None for k in LEVELS + ["R"]}
        t_tp = None
        mae_run = mae_before_tp = 0.0
        for step, j in enumerate(range(i + 1, i + H + 1), start=1):
            adv = (entry - (c[j]["l"] if d == 1 else c[j]["h"])) * d
            fav = ((c[j]["h"] if d == 1 else c[j]["l"]) - entry) * d
            mae_run = max(mae_run, adv)
            for k in LEVELS:
                if first[k] is None and adv >= k:
                    first[k] = step
            if first["R"] is None and adv >= R:
                first["R"] = step
            if fav >= T:        # jika dalam satu candle kena rugi dan TP, rugi dianggap lebih dulu
                t_tp, mae_before_tp = step, mae_run
                break
        rows.append({"R": R, "first": first, "t_tp": t_tp, "mae_tp": mae_before_tp})
    return rows


def report_ladder(name, signals, c):
    rows = ladder(c, signals)
    n = len(rows)
    print(name)
    if n < 10:
        print("  terlalu sedikit untuk disimpulkan")
        print()
        return
    tp = [r for r in rows if r["t_tp"] is not None]
    sl_real = [
        r for r in rows
        if r["first"]["R"] is not None and (r["t_tp"] is None or r["first"]["R"] <= r["t_tp"])
    ]
    print(f"  n={n} | SL awal rata-rata {mean(r['R'] for r in rows):.1f} poin | TP asli {TP_R}R")
    print(f"  Mencapai TP asli dalam {H * 5 // 60} jam: {100 * len(tp) / n:.0f}%")
    print(f"  Menyentuh SL awal dulu sebelum TP (SL sungguhan): {100 * len(sl_real) / n:.0f}%")
    maes = [r["mae_tp"] for r in tp]
    calm = sum(1 for m in maes if m < 1.0)
    print(f"  Yang akhirnya TP: {100 * calm / len(tp):.0f}% hampir tanpa floating loss (<1 poin)")
    print(
        f"  Floating loss terdalam sebelum TP: median {pct(maes, .5):.1f}  p75 {pct(maes, .75):.1f}  "
        f"p90 {pct(maes, .9):.1f}  maks {max(maes):.1f} poin"
    )
    print("  Tangga floating loss (tanpa SL):")
    for k in LEVELS:
        touched = [
            r for r in rows
            if r["first"][k] is not None and (r["t_tp"] is None or r["first"][k] <= r["t_tp"])
        ]
        if not touched:
            print(f"   -{k:>2}: tidak ada")
            continue
        rec = sum(1 for r in touched if r["t_tp"] is not None)
        print(
            f"   -{k:>2}: {100 * len(touched) / n:3.0f}% entry sampai sini | "
            f"dari mereka akhirnya TP: {100 * rec / len(touched):.0f}%"
        )
    print()


def sim_layers(c, signals, K, S):
    """Tambah layer tiap harga turun S poin, maksimal K layer. Semua posisi 0,01 lot.
    K=0: tanpa layer (SL awal, TP asli). K>=1: SL basket satu jarak S di bawah layer terakhir,
    keluar saat harga kembali ke rata-rata entry + BUFFER, atau TP asli jika belum ada layer.
    Dalam satu candle: layer dulu, lalu SL; target setelah layer baru dicek di candle berikutnya (pesimistis)."""
    n = len(c)
    out = []
    busy_until = -1
    for i, side, entry, sl, tp in signals:
        if i <= busy_until or i + H >= n:
            continue
        d = 1 if side == "BUY" else -1
        R = abs(entry - sl)
        T = TP_R * R
        sl_dist = R if K == 0 else (K + 1) * S
        sl_price = entry - d * sl_dist
        entries = [entry]
        exit_price = None
        outcome = None
        exit_j = i + H
        max_adv = worst_float = 0.0
        for j in range(i + 1, i + H + 1):
            worst = c[j]["l"] if d == 1 else c[j]["h"]
            best = c[j]["h"] if d == 1 else c[j]["l"]
            added_now = False
            while len(entries) <= K:
                lvl = entry - d * len(entries) * S
                if (worst - lvl) * d <= 0:
                    entries.append(lvl)
                    added_now = True
                else:
                    break
            adv = (entry - worst) * d
            max_adv = max(max_adv, adv)
            worst_float = min(worst_float, sum((worst - e) * d for e in entries))
            if adv >= sl_dist:
                exit_price, outcome, exit_j = sl_price, "SL", j
                break
            if added_now:
                continue    # urutan harga dalam satu candle tidak diketahui: target baru dicek candle berikutnya
            target = entry + d * T if len(entries) == 1 else mean(entries) + d * BUFFER
            if (best - target) * d >= 0:
                exit_price = target
                outcome = "TP" if len(entries) == 1 else "LAYER"
                exit_j = j
                break
        if exit_price is None:
            exit_price, outcome = c[i + H]["c"], "WAKTU"
        pnl = sum((exit_price - e) * d for e in entries) - SPREAD * len(entries)
        out.append(
            {"pnl": pnl, "outcome": outcome, "layers": len(entries) - 1, "max_adv": max_adv, "wf": -worst_float}
        )
        busy_until = exit_j
    return out


def summarize(res):
    n = len(res)
    if n == 0:
        return None
    pnl = [r["pnl"] for r in res]
    wins = [p for p in pnl if p > 0]
    loss = [-p for p in pnl if p <= 0]
    pf = (sum(wins) / sum(loss)) if loss and sum(loss) > 0 else 99.0
    eq = peak = dd = 0.0
    for p in pnl:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    share = lambda o: 100 * sum(1 for r in res if r["outcome"] == o) / n
    return {"n": n, "tp": share("TP"), "layer": share("LAYER"), "sl": share("SL"), "time": share("WAKTU"),
            "pf": pf, "net": sum(pnl), "dd": dd, "avg_sl_loss": mean([-r["pnl"] for r in res if r["outcome"] == "SL"] or [0.0])}


def report_layers(name, signals, c):
    print(name)
    if len(signals) < 10:
        print("  terlalu sedikit untuk disimpulkan")
        print()
        return
    variants = [(0, 0.0)] + [(k, s) for s in SPACINGS for k in KS]
    for K, S in variants:
        res = sim_layers(c, signals, K, S)
        m = summarize(res)
        if not m:
            continue
        label = "tanpa layer" if K == 0 else f"{K} layer, jarak {S:g}"
        print(
            f"  {label:<18}: n={m['n']} TP {m['tp']:.0f}% | layer lalu profit {m['layer']:.0f}% | "
            f"SL {m['sl']:.0f}% | waktu {m['time']:.0f}% | PF={m['pf']:.2f} net={m['net']:+.0f} DD={m['dd']:.0f} "
            f"| rata-rata rugi saat SL ${m['avg_sl_loss']:.0f}"
        )
        lay = [r for r in res if r["outcome"] == "LAYER"]
        if lay:
            depth = [r["max_adv"] for r in lay]
            wf = [r["wf"] for r in lay]
            print(
                f"      yang layer lalu profit: turun terdalam median {pct(depth, .5):.1f} p90 {pct(depth, .9):.1f} "
                f"maks {max(depth):.1f} poin | floating loss $ median {pct(wf, .5):.0f} p90 {pct(wf, .9):.0f} maks {max(wf):.0f}"
            )
    print()


def run(c5):
    from datetime import timedelta

    atr5 = bot.calc_atr(c5)
    events = an.bo_events_m15(an.to_m15(c5))
    sig_a = bot.find_signals(c5)
    sig_b = an.signals_m15_m5(c5, atr5, events)

    wib = lambda t: (t + timedelta(hours=7)).strftime("%d-%m %H:%M")
    print(f"Data: {len(c5)} candle M5, {wib(c5[0]['t'])} sampai {wib(c5[-1]['t'])} WIB")
    print("Satuan: poin = $1 gerak harga = 10 pips jika 1 pip = $0,10. Semua posisi 0,01 lot.")
    print(f"Tiap entry diikuti {H} candle M5. Jika satu candle kena dua level, dianggap sisi rugi dulu.")
    print("Layering = menambah posisi saat rugi. Perhatikan SL dan DD, bukan hanya persen menang.")
    print()
    print("=== BAGIAN 1: tangga floating loss ===")
    print()
    report_ladder("B. Arah M15 BO + retest M5", sig_b, c5)
    report_ladder("A. Bot sekarang (M5 BO + FVG)", sig_a, c5)
    print("=== BAGIAN 2: simulasi layering ===")
    print()
    report_layers("B. Arah M15 BO + retest M5", sig_b, c5)
    report_layers("A. Bot sekarang (M5 BO + FVG)", sig_a, c5)

    import random

    # pembanding: acak, tiap percobaan dihitung terpisah lalu digabung
    print("C. PEMBANDING: masuk acak (5 percobaan)")
    for K, S in [(0, 0.0)] + [(k, s) for s in SPACINGS for k in KS]:
        allres = []
        for seed in range(1, 6):
            rr = random.Random(seed)
            sigs = []
            for i in range(30, len(c5) - 1, 12):
                a = atr5[i]
                if a is None:
                    continue
                x = c5[i]
                if rr.choice(["BUY", "SELL"]) == "BUY":
                    sl = min(x["l"], x["c"] - bot.SL_ATR * a) - bot.SL_BUF * a
                    sigs.append((i, "BUY", x["c"], sl, x["c"] + bot.RR * (x["c"] - sl)))
                else:
                    sl = max(x["h"], x["c"] + bot.SL_ATR * a) + bot.SL_BUF * a
                    sigs.append((i, "SELL", x["c"], sl, x["c"] - bot.RR * (sl - x["c"])))
            allres += sim_layers(c5, sigs, K, S)
        m = summarize(allres)
        label = "tanpa layer" if K == 0 else f"{K} layer, jarak {S:g}"
        print(
            f"  {label:<18}: n={m['n']} TP {m['tp']:.0f}% | layer lalu profit {m['layer']:.0f}% | "
            f"SL {m['sl']:.0f}% | PF={m['pf']:.2f} net={m['net']:+.0f} DD={m['dd']:.0f} "
            f"| rata-rata rugi saat SL ${m['avg_sl_loss']:.0f}"
        )
    print()
    print("Kalau pembanding acak juga terlihat bagus dengan layering, itu efek layering, bukan entry-nya.")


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
        chunk = ""
        for line in text.splitlines(keepends=True):
            if len(chunk) + len(line) > 3800:
                bot.send_telegram(chunk)
                chunk = ""
            chunk += line
        if chunk.strip():
            bot.send_telegram(chunk)
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
