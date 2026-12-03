import os
import sys
from datetime import datetime, timedelta, timezone

import requests

# ===== Pengaturan (sama seperti di Pine Script) =====
SYMBOL = "XAU/USD"
INTERVAL = "15min"
SWING_LEN = 5
ATR_LEN = 14
BO_BODY = 0.5       # body BO minimal x ATR
RETEST_WIN = 20     # jendela retest (bar)
SL_BUF = 0.3        # buffer SL x ATR
RR = 2.0            # TP = RR x jarak SL
FVG_MIN = 0.2       # ukuran FVG minimal x ATR

TD_KEY = os.environ.get("TD_API_KEY", "")
TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT = os.environ.get("TG_CHAT_ID", "")
STATE_FILE = "last_signal.txt"


def send_telegram(text):
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    r = requests.post(url, data={"chat_id": TG_CHAT, "text": text}, timeout=20)
    r.raise_for_status()


def get_candles():
    r = requests.get(
        "https://api.twelvedata.com/time_series",
        params={
            "symbol": SYMBOL,
            "interval": INTERVAL,
            "outputsize": 300,
            "order": "asc",
            "timezone": "UTC",
            "apikey": TD_KEY,
        },
        timeout=30,
    )
    data = r.json()
    if data.get("status") == "error" or "values" not in data:
        raise RuntimeError(f"Data error: {data}")
    candles = []
    for v in data["values"]:
        t = datetime.strptime(v["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        candles.append(
            {
                "t": t,
                "o": float(v["open"]),
                "h": float(v["high"]),
                "l": float(v["low"]),
                "c": float(v["close"]),
            }
        )
    # buang candle yang masih berjalan (belum close)
    now = datetime.now(timezone.utc)
    if candles and candles[-1]["t"] + timedelta(minutes=15) > now:
        candles.pop()
    return candles


def calc_atr(c):
    n = len(c)
    tr = []
    for i in range(n):
        if i == 0:
            tr.append(c[i]["h"] - c[i]["l"])
        else:
            pc = c[i - 1]["c"]
            tr.append(max(c[i]["h"] - c[i]["l"], abs(c[i]["h"] - pc), abs(c[i]["l"] - pc)))
    atr = [None] * n
    if n >= ATR_LEN:
        atr[ATR_LEN - 1] = sum(tr[:ATR_LEN]) / ATR_LEN
        for i in range(ATR_LEN, n):
            atr[i] = (atr[i - 1] * (ATR_LEN - 1) + tr[i]) / ATR_LEN
    return atr


def find_signals(c):
    n = len(c)
    atr = calc_atr(c)
    L = SWING_LEN

    last_high = last_low = None
    bias = 0
    bo_level = None
    bo_bar = None
    sig_used = False
    bull_top = bull_bot = bull_bar = None
    bear_top = bear_bot = bear_bar = None
    signals = []

    for i in range(n):
        # --- mapping (pivot terkonfirmasi L bar setelahnya) ---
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

        close, open_, high, low = c[i]["c"], c[i]["o"], c[i]["h"], c[i]["l"]
        body = abs(close - open_)
        valid_body = body >= a * BO_BODY
        prev_close = c[i - 1]["c"] if i > 0 else close

        # --- BO valid ---
        bo_up = last_high is not None and close > last_high and prev_close <= last_high and valid_body
        bo_dn = last_low is not None and close < last_low and prev_close >= last_low and valid_body
        if bo_up:
            bias, bo_level, bo_bar, sig_used = 1, last_high, i, False
        if bo_dn:
            bias, bo_level, bo_bar, sig_used = -1, last_low, i, False

        # --- FVG ---
        if i >= 2:
            if low > c[i - 2]["h"] and (low - c[i - 2]["h"]) >= a * FVG_MIN and c[i - 1]["c"] > c[i - 1]["o"]:
                bull_top, bull_bot, bull_bar = low, c[i - 2]["h"], i
            if high < c[i - 2]["l"] and (c[i - 2]["l"] - high) >= a * FVG_MIN and c[i - 1]["c"] < c[i - 1]["o"]:
                bear_top, bear_bot, bear_bar = c[i - 2]["l"], high, i

        # --- sinyal ---
        in_win = bo_bar is not None and i > bo_bar and (i - bo_bar) <= RETEST_WIN
        if not in_win or sig_used:
            continue

        retest_up = bias == 1 and low <= bo_level + a * 0.2 and close > bo_level
        in_bull_z = (
            bull_top is not None and bull_bar >= bo_bar - 3 and low <= bull_top and close > bull_bot
        )
        buy = bias == 1 and (retest_up or in_bull_z) and close > open_

        retest_dn = bias == -1 and high >= bo_level - a * 0.2 and close < bo_level
        in_bear_z = (
            bear_bot is not None and bear_bar >= bo_bar - 3 and high >= bear_bot and close < bear_top
        )
        sell = bias == -1 and (retest_dn or in_bear_z) and close < open_

        if buy:
            sig_used = True
            sl = min(x["l"] for x in c[max(0, i - L + 1) : i + 1]) - a * SL_BUF
            tp = close + (close - sl) * RR
            signals.append((i, "BUY", close, sl, tp))
        elif sell:
            sig_used = True
            sl = max(x["h"] for x in c[max(0, i - L + 1) : i + 1]) + a * SL_BUF
            tp = close - (sl - close) * RR
            signals.append((i, "SELL", close, sl, tp))

    return signals


def main():
    if os.environ.get("MODE") == "test":
        send_telegram("Bot sinyal XAUUSD M15 aktif. Tes berhasil.")
        print("Tes terkirim")
        return

    candles = get_candles()
    signals = find_signals(candles)
    n = len(candles)

    last_sent = ""
    if os.path.exists(STATE_FILE):
        last_sent = open(STATE_FILE).read().strip()

    # hanya sinyal dari 2 candle close terakhir (jaga-jaga jadwal telat)
    for i, side, entry, sl, tp in signals:
        if i < n - 2:
            continue
        key = f"{candles[i]['t'].isoformat()}|{side}"
        if key == last_sent:
            print("Sinyal sudah pernah dikirim:", key)
            continue
        wib = candles[i]["t"] + timedelta(hours=7)
        text = (
            f"{side} XAUUSD (M15)\n"
            f"Entry: {entry:.2f}\n"
            f"SL: {sl:.2f}\n"
            f"TP: {tp:.2f}\n"
            f"Candle close: {wib.strftime('%d-%m %H:%M')} WIB\n"
            f"Risiko jarak SL: {abs(entry - sl):.2f} poin"
        )
        send_telegram(text)
        open(STATE_FILE, "w").write(key)
        print("Terkirim:", key)

    print("Selesai. Candle terakhir:", candles[-1]["t"], "| total sinyal di riwayat:", len(signals))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("ERROR:", e)
        sys.exit(1)
