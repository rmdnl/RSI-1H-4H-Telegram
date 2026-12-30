#!/usr/bin/env python3
"""
Bot notifikasi Telegram: RSI 14 oversold pada koin market cap teratas (pair USDT, Binance Spot).

- Ranking market cap  : CoinGecko (stablecoin dikeluarkan dari ranking)
- Candle dan harga    : public API Binance (tanpa API key)
- Dependensi          : requests

Pemakaian:
    python3 rsi_bot.py                  jalankan bot
    python3 rsi_bot.py --cek            tampilkan RSI semua koin sekali, tanpa Telegram
    python3 rsi_bot.py --test-telegram  kirim pesan uji ke Telegram
"""
import json
import logging
import os
import sys
import time
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent


def load_env(path):
    """Pembaca .env sederhana. Variabel environment yang sudah ada tidak ditimpa."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_env(BASE_DIR / ".env")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
COINGECKO_API_KEY = os.getenv("COINGECKO_API_KEY", "")
BINANCE_URL = os.getenv("BINANCE_URL", "https://data-api.binance.vision").rstrip("/")
COINGECKO_URL = "https://api.coingecko.com/api/v3"

TOP_N = int(os.getenv("TOP_N", "20"))
RSI_PERIOD = int(os.getenv("RSI_PERIOD", "14"))
TIMEFRAMES = (
    ("1h", float(os.getenv("RSI_1H_BELOW", "25"))),
    ("4h", float(os.getenv("RSI_4H_BELOW", "30"))),
)
SCAN_INTERVAL = max(15, int(os.getenv("SCAN_INTERVAL", "60")))           # detik
RANKING_INTERVAL = max(300, int(os.getenv("RANKING_INTERVAL", "900")))   # detik
CLOSED_CANDLE_ONLY = os.getenv("CLOSED_CANDLE_ONLY", "false").lower() == "true"

CANDLE_LIMIT = 200        # cukup agar RSI Wilder sama dengan chart; weight tetap 2
WEIGHT_SOFT_LIMIT = 3000  # batas Binance 6000/menit per IP, bot berhenti di separuhnya
STATE_FILE = BASE_DIR / "state.json"

# Stablecoin/fiat cadangan, di luar daftar kategori stablecoin CoinGecko
STABLE_SYMBOLS = {
    "USDT", "USDC", "FDUSD", "TUSD", "USDP", "DAI", "USDE", "USDS", "USD1", "PYUSD",
    "RLUSD", "USDD", "USDG", "BUSD", "BFUSD", "XUSD", "EUR", "EURI", "AEUR",
}
# Token wrapped/staking (duplikat koin induk) + tambahan dari .env
EXCLUDE_SYMBOLS = {"WBTC", "WBETH", "STETH", "WSTETH", "WEETH", "BNSOL"} | {
    s.strip().upper() for s in os.getenv("EXCLUDE_SYMBOLS", "").split(",") if s.strip()
}

log = logging.getLogger("rsi-bot")
session = requests.Session()
session.headers["User-Agent"] = "rsi-alert-bot/1.0"


# ---------------------------------------------------------------- HTTP

def binance_get(path, params=None):
    """GET ke Binance dengan penanganan rate limit (weight, 429, 418)."""
    for attempt in range(3):
        try:
            r = session.get(BINANCE_URL + path, params=params, timeout=15)
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
            continue

        if r.status_code in (429, 418):
            wait = int(r.headers.get("Retry-After", 60)) + 1
            log.warning("Rate limit Binance (HTTP %s), jeda %s detik", r.status_code, wait)
            time.sleep(wait)
            continue
        if r.status_code >= 500 and attempt < 2:
            time.sleep(2 ** attempt)
            continue
        r.raise_for_status()

        used = int(r.headers.get("x-mbx-used-weight-1m", 0))
        if used >= WEIGHT_SOFT_LIMIT:
            wait = 61 - time.time() % 60
            log.warning("Weight terpakai %s, jeda %.0f detik", used, wait)
            time.sleep(wait)
        return r.json()
    raise RuntimeError(f"Binance gagal setelah 3 percobaan: {path}")


def coingecko_markets(**extra):
    params = {"vs_currency": "usd", "order": "market_cap_desc", "page": 1, **extra}
    headers = {"x-cg-demo-api-key": COINGECKO_API_KEY} if COINGECKO_API_KEY else {}
    r = session.get(f"{COINGECKO_URL}/coins/markets", params=params, headers=headers, timeout=20)
    r.raise_for_status()
    return r.json()


# ---------------------------------------------------------------- Ranking

def load_universe():
    """Daftar [(rank, symbol)] TOP_N koin non-stablecoin yang punya pair USDT aktif."""
    stable_ids = {c["id"] for c in coingecko_markets(category="stablecoins", per_page=250)}
    coins = coingecko_markets(per_page=100)

    info = binance_get("/api/v3/exchangeInfo", {
        "permissions": "SPOT", "symbolStatus": "TRADING", "showPermissionSets": "false",
    })
    tradable = {s["symbol"] for s in info["symbols"]
                if s["quoteAsset"] == "USDT" and s["status"] == "TRADING"}
    prices = {p["symbol"]: float(p["price"]) for p in binance_get("/api/v3/ticker/price")}

    universe = []
    for coin in coins:
        base = coin["symbol"].upper()
        symbol = base + "USDT"
        if coin["id"] in stable_ids or base in STABLE_SYMBOLS or base in EXCLUDE_SYMBOLS:
            continue
        if symbol not in tradable:
            continue
        # Ticker bisa sama untuk koin berbeda: cocokkan harganya
        ref, price = coin.get("current_price"), prices.get(symbol)
        if ref and price and abs(price / ref - 1) > 0.10:
            log.warning("%s dilewati: harga Binance beda jauh dari CoinGecko", symbol)
            continue
        if symbol in (s for _, s in universe):
            continue
        universe.append((len(universe) + 1, symbol))
        if len(universe) == TOP_N:
            break
    return universe


# ---------------------------------------------------------------- Indikator

def rsi(closes, period=RSI_PERIOD):
    """RSI dengan smoothing Wilder (sama dengan TradingView/Binance)."""
    if len(closes) <= period:
        return None
    changes = [b - a for a, b in zip(closes, closes[1:])]
    avg_gain = sum(c for c in changes[:period] if c > 0) / period
    avg_loss = -sum(c for c in changes[:period] if c < 0) / period
    for c in changes[period:]:
        avg_gain = (avg_gain * (period - 1) + max(c, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-c, 0.0)) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def read_rsi(symbol, interval):
    """Kembalikan (rsi, waktu_buka_candle, harga_close)."""
    klines = binance_get("/api/v3/klines",
                         {"symbol": symbol, "interval": interval, "limit": CANDLE_LIMIT})
    if CLOSED_CANDLE_ONLY and klines and klines[-1][6] > time.time() * 1000:
        klines = klines[:-1]
    if not klines:
        return None, 0, ""
    return rsi([float(k[4]) for k in klines]), klines[-1][0], klines[-1][4]


# ---------------------------------------------------------------- Telegram

def send_telegram(text):
    # Jangan log URL atau exception mentah: keduanya memuat token bot.
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": text}
    for attempt in range(3):
        try:
            r = session.post(url, json=payload, timeout=15)
        except requests.RequestException as e:
            log.warning("Telegram tidak terjangkau: %s", type(e).__name__)
            time.sleep(2 ** attempt)
            continue
        if r.status_code == 200:
            return True
        if r.status_code == 429:
            time.sleep(r.json().get("parameters", {}).get("retry_after", 5) + 1)
            continue
        log.error("Telegram menolak (HTTP %s): %s", r.status_code, r.text[:200])
        return False
    return False


# ---------------------------------------------------------------- Scan

def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state):
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE_FILE)


def fmt_price(value):
    return value.rstrip("0").rstrip(".") if "." in value else value


def scan(universe, state):
    """Scan semua koin dan kirim alert. Maksimal 1 alert per koin per timeframe per candle."""
    alerts = []  # (kunci_state, candle, teks)
    for rank, symbol in universe:
        for interval, threshold in TIMEFRAMES:
            try:
                value, candle, price = read_rsi(symbol, interval)
            except Exception as e:  # satu koin gagal tidak menghentikan yang lain
                log.warning("%s %s gagal: %s", symbol, interval, e)
                continue
            key = f"{symbol}:{interval}"
            if value is None or value >= threshold or state.get(key) == candle:
                continue
            alerts.append((key, candle,
                           f"#{rank} {symbol[:-4]}/USDT | TF {interval.upper()}\n"
                           f"RSI {RSI_PERIOD}: {value:.2f} (di bawah {threshold:g})\n"
                           f"Harga: {fmt_price(price)} USDT"))

    for i in range(0, len(alerts), 15):  # jaga di bawah 4096 karakter per pesan
        batch = alerts[i:i + 15]
        if send_telegram("🔻 RSI OVERSOLD\n\n" + "\n\n".join(a[2] for a in batch)):
            state.update({key: candle for key, candle, _ in batch})
            save_state(state)
            log.info("%s alert terkirim", len(batch))
    return len(alerts)


def check_once():
    universe = load_universe()
    print(f"{'#':>3} {'PAIR':<12}" + "".join(f"{i.upper():>8}" for i, _ in TIMEFRAMES))
    for rank, symbol in universe:
        row = f"{rank:>3} {symbol:<12}"
        for interval, _ in TIMEFRAMES:
            value = read_rsi(symbol, interval)[0]
            row += f"{value:8.2f}" if value is not None else f"{'-':>8}"
        print(row)


def run():
    state = load_state()
    universe, next_ranking = [], 0.0
    while True:
        started = time.time()
        if started >= next_ranking:
            try:
                new = load_universe()
                if not new:
                    raise RuntimeError("daftar koin kosong")
                if new != universe:
                    log.info("Daftar koin: %s", ", ".join(s[:-4] for _, s in new))
                universe, next_ranking = new, started + RANKING_INTERVAL
            except Exception as e:  # pakai daftar lama, coba lagi 2 menit lagi
                log.warning("Gagal memperbarui ranking: %s", e)
                next_ranking = started + 120
        if universe:
            found = scan(universe, state)
            log.info("Scan %s koin selesai %.1f detik, %s sinyal baru",
                     len(universe), time.time() - started, found)
        time.sleep(max(1.0, SCAN_INTERVAL - (time.time() - started)))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if "--cek" in sys.argv:
        return check_once()
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        sys.exit("Isi TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID di file .env")
    if "--test-telegram" in sys.argv:
        sys.exit(0 if send_telegram("✅ Tes notifikasi bot RSI berhasil") else 1)
    try:
        run()
    except KeyboardInterrupt:
        log.info("Bot dihentikan")


if __name__ == "__main__":
    main()
