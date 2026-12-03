import os
import sys
from datetime import datetime, timedelta, timezone

import requests

# ===== Pengaturan SCALPING M5 =====
SYMBOL = "XAU/USD"
INTERVAL = "5min"
CANDLE_MIN = 5          # panjang candle (menit), harus sama dengan INTERVAL
SWING_LEN = 3           # mapping swing lebih pendek untuk scalping
ATR_LEN = 14
BO_BODY = 0.3           # body BO minimal x ATR
RETEST_WIN = 12         # jendela retest (bar) = sekitar 1 jam
FVG_MIN = 0.1           # ukuran FVG minimal x ATR
SL_ATR = 1.2            # jarak SL minimal dari entry (x ATR)
SL_BUF = 0.1            # buffer SL di luar low/high candle sinyal (x ATR)
RR = 1.5                # TP = RR x jarak SL
MAX_SL_POINTS = 8.0     # sinyal dengan SL lebih jauh dari ini TIDAK dikirim
MAX_AGE_BARS = 3        # sinyal dari 6 candle terakhir (30 menit) masih dikirim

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
