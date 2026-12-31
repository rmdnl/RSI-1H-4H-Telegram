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
    python3 rsi_bot.py --hasil          ringkasan hasil sinyal dari signals.csv
"""
import csv
import json
import logging
import os
import statistics
import sys
import time
from pathlib import Path

MIN_PYTHON = (3, 10)  # syarat requests >= 2.33
if sys.version_info < MIN_PYTHON:  # dicek sebelum import requests
    sys.exit("Bot ini butuh Python %d.%d atau lebih baru, yang dipakai %d.%d.%d"
             % (MIN_PYTHON + sys.version_info[:3]))

import requests

BASE_DIR = Path(__file__).resolve().parent


def load_env(path):
    """Pembaca .env sederhana. Variabel environment yang sudah ada tidak ditimpa."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return
    except PermissionError:
        sys.exit(f"Tidak bisa membaca {path}: jalankan sebagai user bot, "
                 "misalnya sudo -u rsibot ...")
    for line in lines:
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_env(BASE_DIR / ".env")



def env_num(name, default, cast, low, high):
    """Angka dari .env. Kosong = default, nilai salah = berhenti dengan pesan jelas."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = cast(raw)
        if not low <= value <= high:
            raise ValueError
    except ValueError:
        sys.exit(f"Konfigurasi {name} tidak valid: '{raw}' (harus angka {low} sampai {high}, "
                 "komentar ditulis di baris terpisah)")
    return value


def env_bool(name, default):
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    sys.exit(f"Konfigurasi {name} tidak valid: '{raw}' (isi true atau false)")


TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
COINGECKO_API_KEY = os.getenv("COINGECKO_API_KEY", "")
BINANCE_URL = (os.getenv("BINANCE_URL") or "https://data-api.binance.vision").rstrip("/")
COINGECKO_URL = "https://api.coingecko.com/api/v3"

TOP_N = env_num("TOP_N", 20, int, 1, 100)
RSI_PERIOD = env_num("RSI_PERIOD", 14, int, 2, 50)
TIMEFRAMES = (
    ("1h", env_num("RSI_1H_BELOW", 25.0, float, 0, 100)),
    ("4h", env_num("RSI_4H_BELOW", 30.0, float, 0, 100)),
)
SCAN_INTERVAL = max(15, env_num("SCAN_INTERVAL", 60, int, 1, 86400))           # detik
RANKING_INTERVAL = max(300, env_num("RANKING_INTERVAL", 900, int, 1, 86400))   # detik
CLOSED_CANDLE_ONLY = env_bool("CLOSED_CANDLE_ONLY", False)
ERROR_ALERT = env_bool("ERROR_ALERT", True)
EXIT_ALERT = env_bool("EXIT_ALERT", True)
SIGNAL_LOG = env_bool("SIGNAL_LOG", True)

CANDLE_LIMIT = 200        # cukup agar RSI Wilder sama dengan chart; weight tetap 2
WEIGHT_SOFT_LIMIT = 3000  # batas Binance 6000/menit per IP, bot berhenti di separuhnya
# Di bawah systemd (StateDirectory) state disimpan di luar folder kode
STATE_FILE = Path(os.getenv("STATE_DIRECTORY") or BASE_DIR) / "state.json"
MIN_CANDLES = RSI_PERIOD * 4  # koin baru listing: tunggu data cukup (temuan 10)
MAX_PRICE_DIFF = 0.30         # beda harga CoinGecko vs Binance untuk koin yang belum dikenal
MAX_FAILS = 3                 # gagal berturut-turut sebelum siklus scan dihentikan
ERROR_ALERT_AFTER = 600       # detik bermasalah terus sebelum kirim peringatan
PAGE_SIZE = 250               # maksimum per halaman CoinGecko
MAX_PAGES = 4                 # cari paling jauh sampai peringkat 1000
CANDLE_MS = {"1h": 3_600_000, "4h": 14_400_000}
ARM_EXPIRY = 50               # candle; sinyal lebih lama dari ini tidak ditunggu lagi "keluar"-nya
OUTBOX = "_outbox"            # kunci di state.json: catatan yang belum masuk signals.csv
OUTBOX_LIMIT = 1000
# Jeda minimum antar pesan: chat pribadi 1 per detik, grup/channel 20 per menit
TELEGRAM_GAP = 3.1 if TELEGRAM_CHAT_ID.startswith(("-", "@")) else 1.1

# Stablecoin/fiat cadangan, di luar daftar kategori stablecoin CoinGecko
STABLE_SYMBOLS = {
    "USDT", "USDC", "FDUSD", "TUSD", "USDP", "DAI", "USDE", "USDS", "USD1", "PYUSD",
    "RLUSD", "USDD", "USDG", "BUSD", "BFUSD", "XUSD", "EUR", "EURI", "AEUR",
}
# Token wrapped/staking (duplikat koin induk), token emas XAUT, + tambahan dari .env
EXCLUDE_SYMBOLS = {"WBTC", "WBETH", "STETH", "WSTETH", "WEETH", "BNSOL", "XAUT"} | {
    s.strip().upper() for s in os.getenv("EXCLUDE_SYMBOLS", "").split(",") if s.strip()
}

log = logging.getLogger("rsi-bot")
session = requests.Session()
session.headers["User-Agent"] = "rsi-alert-bot/1.1"
state_ok = True      # False jika state.json gagal dibaca/ditulis
state_locked = False # True jika file lama tidak boleh ditimpa
state_notice = ""    # peringatan satu kali soal state.json rusak
# Kesehatan pengiriman Telegram, terpisah dari kesehatan data pasar
telegram = {"ok": None, "last_success": None, "failing_since": None,
            "last_error": "", "outage": None}
last_skipped = None  # agar koin yang dilewati hanya dicatat saat berubah
verified_ids = set() # id CoinGecko yang harganya sudah cocok dengan Binance
telegram_ready_at = 0.0  # waktu (monotonic) paling cepat untuk pesan berikutnya


def describe(e):
    """Ringkasan error tanpa URL panjang."""
    response = getattr(e, "response", None)
    if response is not None:
        return f"HTTP {response.status_code}"
    if isinstance(e, requests.RequestException):
        return type(e).__name__
    return f"{type(e).__name__}: {e}"


# ---------------------------------------------------------------- HTTP

def binance_get(path, params=None):
    """GET ke Binance dengan penanganan rate limit (weight, 429, 418)."""
    for attempt in range(3):
        try:
            r = session.get(BINANCE_URL + path, params=params, timeout=10)
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
            continue

        if r.status_code in (429, 418):
            wait = int(r.headers.get("Retry-After", 60)) + 1
            log.warning("Rate limit Binance (HTTP %s), jeda %s detik", r.status_code, wait)
            if wait >= ERROR_ALERT_AFTER and ERROR_ALERT and TELEGRAM_TOKEN:
                send_telegram(f"⚠️ Binance memblokir sementara (HTTP {r.status_code}). "
                              f"Bot berhenti scan selama {wait // 60} menit.")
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

def ranked_coins():
    """Koin urut market cap. Halaman berikutnya hanya diambil jika masih dibutuhkan."""
    for page in range(1, MAX_PAGES + 1):
        coins = coingecko_markets(per_page=PAGE_SIZE, page=page)
        yield from coins
        if len(coins) < PAGE_SIZE:
            return


def load_universe():
    """Daftar [(rank, symbol)] TOP_N koin non-stablecoin yang punya pair USDT aktif.

    Koin yang sudah lolos (verified_ids) tidak dicek ulang harganya, supaya tidak hilang
    dari daftar saat harga bergerak tajam dan CoinGecko tertinggal.
    """
    global last_skipped
    stable_ids = {c["id"] for c in coingecko_markets(category="stablecoins", per_page=250)}
    info = binance_get("/api/v3/exchangeInfo", {
        "permissions": "SPOT", "symbolStatus": "TRADING", "showPermissionSets": "false",
    })
    tradable = {s["symbol"] for s in info["symbols"]
                if s["quoteAsset"] == "USDT" and s["status"] == "TRADING"}
    prices = {p["symbol"]: float(p["price"]) for p in binance_get("/api/v3/ticker/price")}

    universe, skipped = [], []
    for coin in ranked_coins():
        base = coin["symbol"].upper()
        symbol = base + "USDT"
        if coin["id"] in stable_ids or base in STABLE_SYMBOLS or base in EXCLUDE_SYMBOLS:
            continue
        if symbol not in tradable:
            skipped.append(f"{base} (tidak ada pair USDT)")
            continue
        # Ticker bisa sama untuk koin berbeda: cocokkan harganya saat pertama masuk
        ref, price = coin.get("current_price"), prices.get(symbol)
        if coin["id"] not in verified_ids and ref and price and abs(price / ref - 1) > MAX_PRICE_DIFF:
            skipped.append(f"{base} (harga beda jauh dari CoinGecko)")
            continue
        if symbol in (s for _, s in universe):
            continue
        universe.append((len(universe) + 1, symbol))
        verified_ids.add(coin["id"])
        if len(universe) == TOP_N:
            break
    if skipped and skipped != last_skipped:
        log.info("Dilewati %s koin: %s%s", len(skipped), ", ".join(skipped[:15]),
                 " ..." if len(skipped) > 15 else "")
    last_skipped = skipped
    if len(universe) < TOP_N:
        log.warning("Hanya %s dari %s koin yang memenuhi syarat", len(universe), TOP_N)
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
    """Kembalikan (rsi, candle, harga, rsi_close, candle_close).

    Dua nilai terakhir dihitung hanya dari candle yang sudah close.
    """
    klines = binance_get("/api/v3/klines",
                         {"symbol": symbol, "interval": interval, "limit": CANDLE_LIMIT})
    closed = klines[:-1] if klines and klines[-1][6] > time.time() * 1000 else klines
    if CLOSED_CANDLE_ONLY:
        klines = closed
    if len(klines) < MIN_CANDLES:
        return None, 0, "", None, 0
    closed_value = rsi([float(k[4]) for k in closed]) if len(closed) >= MIN_CANDLES else None
    return (rsi([float(k[4]) for k in klines]), klines[-1][0], klines[-1][4],
            closed_value, closed[-1][0] if closed else 0)


# ---------------------------------------------------------------- Telegram

def send_telegram(text):
    """Kirim satu pesan dan catat hasilnya. False = belum terkirim."""
    error = deliver(text)
    now = time.time()
    if not error:
        note_outage(now)
        telegram.update(ok=True, last_success=now, failing_since=None, last_error="")
        return True
    telegram.update(ok=False, last_error=error)
    telegram["failing_since"] = telegram["failing_since"] or now
    return False


def note_outage(now):
    """Simpan gangguan panjang agar bisa dilaporkan setelah pengiriman pulih."""
    since = telegram["failing_since"]
    if since and now - since >= ERROR_ALERT_AFTER and not telegram["outage"]:
        telegram["outage"] = (since, telegram["last_error"])


def deliver(text):
    """Kirim dengan jeda antar pesan. Kembalikan "" jika terkirim, selain itu penyebabnya."""
    global telegram_ready_at
    # Jangan log URL atau exception mentah: keduanya memuat token bot.
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": text}
    error = ""
    for attempt in range(3):
        delay = telegram_ready_at - time.monotonic()
        if delay > 60:  # diminta menunggu lama: jangan tahan scan, coba di siklus lain
            return "dibatasi Telegram (429)"
        if delay > 0:
            time.sleep(delay)
        try:
            r = session.post(url, json=payload, timeout=15)
        except requests.RequestException as e:
            error = type(e).__name__
            log.warning("Telegram tidak terjangkau: %s", error)
            time.sleep(2 ** attempt)
            continue
        finally:
            telegram_ready_at = time.monotonic() + TELEGRAM_GAP
        if r.status_code == 200:
            return ""
        error = f"HTTP {r.status_code}"
        if r.status_code == 429:
            try:
                wait = int(r.json()["parameters"]["retry_after"])
            except (ValueError, KeyError, TypeError):
                wait = 5
            log.warning("Telegram membatasi pengiriman, tunggu %s detik", wait)
            telegram_ready_at = time.monotonic() + wait + 1
            continue
        log.error("Telegram menolak (HTTP %s): %s", r.status_code, r.text[:200])
        return error
    return error


# ---------------------------------------------------------------- Scan

def valid_entry(key, value):
    key = key.removesuffix(":arm")  # ":arm" = menunggu keluar dari oversold
    return key.endswith(("USDT:1h", "USDT:4h")) and type(value) is int and value > 0


def load_state():
    """Baca state.json. File rusak dipindah ke cadangan, bukan ditimpa."""
    global state_locked, state_notice, state_ok
    try:
        raw = STATE_FILE.read_bytes()
    except FileNotFoundError:
        return {}  # pertama kali dijalankan
    except OSError as e:
        state_locked, state_ok = True, False
        log.error("%s tidak bisa dibaca, file tidak akan ditimpa: %s", STATE_FILE, e)
        state_notice = ("⚠️ state.json tidak bisa dibaca. Pengiriman sinyal ditahan. "
                        "Perbaiki izin file lalu restart bot.")
        return {}

    try:
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("isinya bukan objek JSON")
        outbox = data.pop(OUTBOX, [])
        if not isinstance(outbox, list):
            outbox = [outbox]
        rows = [r for r in outbox if isinstance(r, dict) and valid_row(r)]
        state = {k: v for k, v in data.items() if valid_entry(k, v)}
        invalid = len(data) - len(state) + len(outbox) - len(rows)
        if rows:
            state[OUTBOX] = rows
        if not invalid:
            return state
        reason = f"{invalid} entri tidak valid"
    except ValueError as e:  # termasuk JSON terpotong dan byte bukan UTF-8
        state, reason = {}, str(e)

    backup = STATE_FILE.with_name(f"state.corrupt-{time.strftime('%Y%m%d-%H%M%S')}.json")
    try:
        STATE_FILE.replace(backup)
        saved = f"Cadangan: {backup.name}"
    except OSError as e:
        state_locked, state_ok = True, False
        saved = f"Gagal membuat cadangan ({e.strerror}), file asli dibiarkan"
    log.error("%s rusak: %s. %s", STATE_FILE, reason, saved)
    effect = ("Pengiriman sinyal ditahan sampai diperbaiki dan bot di-restart." if state_locked
              else "Sinyal pada candle berjalan mungkin terkirim ulang.")
    state_notice = f"⚠️ state.json rusak ({reason}). {saved}. {effect}"
    return state


def save_state(state):
    """Gagal menulis tidak boleh mematikan bot: status tetap ada di memori."""
    global state_ok
    if state_locked:
        return
    try:
        tmp = STATE_FILE.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())  # cegah file kosong jika server mati mendadak
        tmp.replace(STATE_FILE)
        state_ok = True
    except OSError as e:
        state_ok = False
        log.error("Tidak bisa menulis %s: %s", STATE_FILE, e)


def fmt_price(value):
    return value.rstrip("0").rstrip(".") if "." in value else value


def build_jobs(universe, state):
    """(rank, symbol, interval, batas). rank None = koin di luar daftar yang masih ditunggu."""
    jobs = [(r, s, i, t) for r, s in universe for i, t in TIMEFRAMES]
    if not EXIT_ALERT:
        return jobs
    now_ms = time.time() * 1000
    listed = {(s, i) for _, s in universe for i, _ in TIMEFRAMES}
    for interval, threshold in TIMEFRAMES:
        for key in [k for k in state if k.endswith(f":{interval}:arm")]:
            symbol = key.split(":")[0]
            if now_ms - state[key] > ARM_EXPIRY * CANDLE_MS[interval]:
                del state[key]
            elif (symbol, interval) not in listed and symbol[:-4] not in EXCLUDE_SYMBOLS:
                jobs.append((None, symbol, interval, threshold))
    return jobs


def scan(universe, state, journal=None):
    """Scan semua koin dan kirim sinyal. Maksimal 1 sinyal oversold per koin per timeframe
    per candle, dan 1 sinyal keluar setelahnya.

    Mengembalikan (sinyal_baru, sinyal_terkirim, masalah_data_pasar_atau_None).
    """
    entries, exits = [], []  # (kunci_state, candle, teks, data_catatan)
    jobs = build_jobs(universe, state)
    failed = streak = 0
    last_error = ""
    for rank, symbol, interval, threshold in jobs:
        try:
            value, candle, price, closed_value, closed_candle = read_rsi(symbol, interval)
        except Exception as e:  # satu koin gagal tidak menghentikan yang lain
            failed, streak, last_error = failed + 1, streak + 1, describe(e)
            log.warning("%s %s gagal: %s", symbol, interval, last_error)
            if streak >= MAX_FAILS:
                log.warning("%s kali gagal berturut-turut, siklus ini dihentikan", streak)
                break
            continue
        streak = 0
        if value is None:
            continue
        key = f"{symbol}:{interval}"
        title = (f"#{rank} " if rank else "") + f"{symbol[:-4]}/USDT | TF {interval.upper()}"
        armed = state.get(key + ":arm") if EXIT_ALERT else None

        # Keluar dinilai dari candle yang close SETELAH sinyal oversold, tidak bergantung
        # pada candle berjalan (yang bisa saja sudah oversold lagi)
        if (armed and closed_value is not None and closed_candle >= armed
                and closed_value >= threshold):
            note = (f"\nCandle berjalan sudah di bawah {threshold:g} lagi ({value:.2f})"
                    if value < threshold else "")
            exits.append((key, candle,
                          f"{title}\nRSI {RSI_PERIOD} saat close: {closed_value:.2f} "
                          f"(kembali ke {threshold:g} atau lebih){note}\n"
                          f"Harga: {fmt_price(price)} USDT",
                          (symbol, interval, "keluar", closed_value, price)))
        if rank and value < threshold and state.get(key) != candle:
            entries.append((key, candle,
                            f"{title}\nRSI {RSI_PERIOD}: {value:.2f} (di bawah {threshold:g})\n"
                            f"Harga: {fmt_price(price)} USDT",
                            (symbol, interval, "oversold", value, price)))

    broken = streak >= MAX_FAILS or failed * 2 > len(jobs)
    problem = f"scan Binance gagal ({last_error})" if broken else None
    found = len(entries) + len(exits)
    if state_locked:  # tanpa state tersimpan, sinyal akan terkirim ulang setelah restart
        if found:
            log.error("%s sinyal ditahan karena state.json terkunci", found)
        return found, 0, problem

    sent = 0
    for kind, header, items in (("keluar", "🔺 KELUAR DARI OVERSOLD", exits),
                                ("oversold", "🔻 RSI OVERSOLD", entries)):
        for i in range(0, len(items), 15):  # jaga di bawah 4096 karakter per pesan
            batch = items[i:i + 15]
            if not send_telegram(header + "\n\n" + "\n\n".join(a[2] for a in batch)):
                break  # sisanya dicoba lagi pada scan berikutnya
            for key, candle, _, record in batch:
                if kind == "oversold":
                    state[key] = candle
                    if EXIT_ALERT:
                        state[key + ":arm"] = candle
                else:
                    state.pop(key + ":arm", None)
                if journal:
                    state.setdefault(OUTBOX, []).append(journal.make_row(*record))
            if journal:
                del state[OUTBOX][:-OUTBOX_LIMIT]
            save_state(state)  # penanda terkirim dan antrean catatan tersimpan sekaligus
            flush_outbox(state, journal)
            sent += len(batch)

    return found, sent, problem


def flush_outbox(state, journal):
    """Pindahkan antrean di state.json ke signals.csv; hapus hanya setelah CSV tersimpan."""
    if not journal or not state.get(OUTBOX):
        return
    journal.merge(state[OUTBOX])
    if journal.save():
        del state[OUTBOX]
        save_state(state)


# ---------------------------------------------------------------- Catatan hasil sinyal

OUTCOMES = (("4j", 4 * 3600), ("24j", 24 * 3600))
LOG_FIELDS = ["ts", "waktu", "pair", "tf", "jenis", "rsi", "harga",
              "harga_4j", "ubah_4j_pct", "harga_24j", "ubah_24j_pct"]


def valid_row(row):
    try:
        return (set(row) == set(LOG_FIELDS) and None not in row.values()
                and float(row["ts"]) > 0 and float(row["harga"]) > 0)
    except (ValueError, TypeError):
        return False


class SignalLog:
    """signals.csv: satu baris per sinyal terkirim, dilengkapi harga 4 dan 24 jam kemudian."""

    def __init__(self, path):
        self.path, self.rows = path, []
        self.locked = self.dirty = False
        self.ok = True
        try:
            with open(path, newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                rows = list(reader)
                header = reader.fieldnames
        except FileNotFoundError:
            return
        except (OSError, ValueError, csv.Error) as e:
            if isinstance(e, OSError):
                self.locked, self.ok = True, False
                log.error("%s tidak bisa dibaca, file tidak akan ditimpa: %s", path, e)
                return
            rows, header = [], None
        self.rows = [r for r in rows if valid_row(r)]
        if header == LOG_FIELDS and len(self.rows) == len(rows):
            return
        backup = path.with_name(f"signals.corrupt-{time.strftime('%Y%m%d-%H%M%S')}.csv")
        try:
            path.replace(backup)
            self.dirty = True
            log.error("%s rusak atau formatnya berubah. Cadangan: %s", path, backup.name)
        except OSError as e:
            self.locked, self.ok = True, False
            log.error("%s rusak dan gagal dicadangkan, dibiarkan: %s", path, e)

    @staticmethod
    def make_row(symbol, interval, kind, value, price):
        now = time.time()
        row = dict.fromkeys(LOG_FIELDS, "")
        row.update(ts=str(int(now)), waktu=clock_text(now), pair=symbol, tf=interval,
                   jenis=kind, rsi=f"{value:.2f}", harga=fmt_price(price))
        return row

    def merge(self, rows):
        """Tambahkan baris yang belum ada (aman diulang setelah restart)."""
        def identity(r):
            return r["ts"], r["pair"], r["tf"], r["jenis"]
        known = {identity(r) for r in self.rows}
        for row in rows:
            if identity(row) not in known:
                self.rows.append(dict(row))
                known.add(identity(row))
                self.dirty = True

    def update_outcomes(self, limit=10):
        """Isi harga setelah 4/24 jam. Dibatasi per siklus supaya tetap ringan."""
        now = time.time()
        for row in self.rows:
            for label, delay in OUTCOMES:
                target = int(float(row["ts"])) + delay
                if row[f"harga_{label}"] or now < target + 60:
                    continue
                if limit <= 0:
                    return
                limit -= 1
                try:
                    klines = binance_get("/api/v3/klines", {
                        "symbol": row["pair"], "interval": "1m",
                        "startTime": target * 1000, "limit": 1})
                except Exception as e:
                    if getattr(getattr(e, "response", None), "status_code", 0) != 400:
                        log.warning("Harga hasil sinyal belum bisa diambil: %s", describe(e))
                        return  # coba lagi di siklus berikutnya
                    klines = []  # pair sudah tidak ada
                # hanya pakai candle yang dekat dengan waktu target (10 menit)
                if klines and klines[0][0] - target * 1000 <= 600_000:
                    price = fmt_price(klines[0][1])
                    change = (float(price) / float(row["harga"]) - 1) * 100
                    row[f"harga_{label}"], row[f"ubah_{label}_pct"] = price, f"{change:.2f}"
                elif klines or now - target > 3600:
                    row[f"harga_{label}"] = "n/a"
                else:
                    continue
                self.dirty = True

    def save(self):
        """True jika semua baris sudah ada di disk."""
        if self.locked:
            return False
        if not self.dirty:
            return True
        try:
            tmp = self.path.with_suffix(".tmp-csv")
            with open(tmp, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=LOG_FIELDS)
                writer.writeheader()
                writer.writerows(self.rows)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(self.path)
            self.dirty, self.ok = False, True
            return True
        except OSError as e:
            self.ok = False
            log.error("Tidak bisa menulis %s: %s", self.path, e)
            return False


def summarize(rows):
    """Teks ringkasan perubahan harga setelah sinyal, per jenis dan timeframe."""
    if not rows:
        return "Belum ada sinyal tercatat."
    lines = [f"{'JENIS':<10}{'TF':<4}{'SINYAL':>7}{'SETELAH':>9}{'DATA':>6}"
             f"{'RATA2':>9}{'MEDIAN':>9}{'NAIK':>7}"]
    for kind, interval in sorted({(r["jenis"], r["tf"]) for r in rows}):
        group = [r for r in rows if (r["jenis"], r["tf"]) == (kind, interval)]
        for label, _ in OUTCOMES:
            changes = []
            for row in group:
                try:
                    changes.append(float(row[f"ubah_{label}_pct"]))
                except ValueError:
                    pass  # belum waktunya atau n/a
            text = f"{kind:<10}{interval.upper():<4}{len(group):>7}{label:>9}{len(changes):>6}"
            if changes:
                up = 100 * sum(c > 0 for c in changes) / len(changes)
                text += (f"{statistics.mean(changes):>+8.2f}%{statistics.median(changes):>+8.2f}%"
                         f"{up:>6.0f}%")
            lines.append(text)
    lines.append("\nPerubahan dihitung dari harga saat sinyal, belum termasuk fee. "
                 "NAIK = persentase sinyal yang harganya lebih tinggi.")
    return "\n".join(lines)


def data_path(name):
    return STATE_FILE.with_name(name)


class Health:
    """Satu peringatan jika masalah bertahan, satu pesan lagi saat pulih."""

    def __init__(self):
        self.since = None
        self.notified = False

    def update(self, problem):
        if problem:
            if self.since is None:
                self.since = time.time()
            if ERROR_ALERT and not self.notified and time.time() - self.since >= ERROR_ALERT_AFTER:
                self.notified = send_telegram(f"⚠️ Bot RSI bermasalah: {problem}")
        else:
            self.since = None
            if self.notified and send_telegram("✅ Bot RSI kembali normal"):
                self.notified = False


def clock_text(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(ts)) if ts else None


def report_delivery():
    """Log gangguan Telegram; setelah pulih, laporkan sekali bahwa sempat gagal."""
    global state_notice
    now = time.time()
    since = telegram["failing_since"]
    if since and now - since >= ERROR_ALERT_AFTER:
        note_outage(now)
        log.error("Pengiriman Telegram gagal sejak %s (%s)",
                  clock_text(since), telegram["last_error"])
    if not ERROR_ALERT:
        return
    if state_notice and send_telegram(state_notice):
        state_notice = ""
    if telegram["outage"]:
        start, error = telegram["outage"]
        if send_telegram(f"⚠️ Pengiriman Telegram sempat gagal sejak {clock_text(start)} "
                         f"({error}), sekarang pulih. Sinyal yang sudah tidak oversold "
                         "tidak dikirim ulang."):
            telegram["outage"] = None


def write_status(problem, pending, journal_ok=True):
    """Indikator kesehatan terpisah untuk data pasar, Telegram, dan state."""
    status = {
        "updated": clock_text(time.time()),
        "market_data": {"ok": problem is None, "problem": problem},
        "telegram": {
            "ok": telegram["ok"],  # null = belum pernah mencoba mengirim
            "last_success": clock_text(telegram["last_success"]),
            "failing_since": clock_text(telegram["failing_since"]),
            "last_error": telegram["last_error"],
            "pending_signals": pending,
        },
        "state": {"ok": state_ok},
        "signal_log": {"ok": journal_ok},
    }
    try:
        STATE_FILE.with_name("status.json").write_text(json.dumps(status, indent=2))
    except OSError as e:
        log.debug("status.json tidak tertulis: %s", e)


def check_once():
    try:
        universe = load_universe()
    except Exception as e:
        sys.exit(f"Gagal mengambil daftar koin: {describe(e)}")
    print(f"{'#':>3} {'PAIR':<12}" + "".join(f"{i.upper():>8}" for i, _ in TIMEFRAMES))
    for rank, symbol in universe:
        row = f"{rank:>3} {symbol:<12}"
        for interval, _ in TIMEFRAMES:
            try:
                value = read_rsi(symbol, interval)[0]
                row += f"{value:8.2f}" if value is not None else f"{'-':>8}"
            except Exception as e:
                log.warning("%s %s gagal: %s", symbol, interval, describe(e))
                row += f"{'ERR':>8}"
        print(row)


def run():
    state = load_state()
    save_state(state)  # ketahui sejak awal jika tidak bisa ditulis
    health = Health()
    journal = SignalLog(data_path("signals.csv")) if SIGNAL_LOG else None
    universe, next_ranking, ranking_fails, ranking_error = [], 0.0, 0, ""
    last_ranking_ok = time.time()
    while True:
        started = time.time()
        if started >= next_ranking:
            try:
                new = load_universe()
                if not new:
                    raise RuntimeError("daftar koin kosong")
                if new != universe:
                    log.info("Daftar koin: %s", ", ".join(s[:-4] for _, s in new))
                universe, ranking_fails, last_ranking_ok = new, 0, started
                next_ranking = started + RANKING_INTERVAL
            except Exception as e:  # pakai daftar lama, jeda makin panjang (maks 1 jam)
                ranking_fails += 1
                ranking_error = describe(e)
                delay = min(3600, 120 * 2 ** min(ranking_fails - 1, 5))
                next_ranking = started + delay
                log.warning("Gagal memperbarui ranking: %s, coba lagi %s detik",
                            ranking_error, delay)

        problem, pending = None, 0
        if universe:
            found, sent, problem = scan(universe, state, journal)
            pending = found - sent
            log.info("Scan %s koin selesai %.1f detik: %s sinyal baru, %s terkirim, %s tertunda",
                     len(universe), time.time() - started, found, sent, pending)
        if not universe:
            problem = f"daftar koin belum bisa diambil ({ranking_error})"
        elif not problem and started - last_ranking_ok > max(3600, 3 * RANKING_INTERVAL):
            problem = f"ranking tidak diperbarui ({ranking_error})"
        if journal:
            flush_outbox(state, journal)  # pulihkan catatan yang belum sempat tersimpan
            journal.update_outcomes()
            journal.save()
        journal_ok = journal.ok if journal else True
        local_problem = (None if state_ok else "state.json tidak bisa dibaca/ditulis") or (
            None if journal_ok else "signals.csv tidak bisa dibaca/ditulis")
        if state_locked:
            local_problem = "state.json terkunci, pengiriman sinyal ditahan"
        health.update(problem or local_problem)
        report_delivery()
        write_status(problem, pending, journal_ok)
        time.sleep(max(1.0, SCAN_INTERVAL - (time.time() - started)))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if "--cek" in sys.argv:
        return check_once()
    if "--hasil" in sys.argv:
        journal_path = data_path("signals.csv")
        if not journal_path.exists():
            sys.exit(f"Belum ada catatan sinyal di {journal_path}")
        try:
            with open(journal_path, newline="", encoding="utf-8") as f:
                rows = [r for r in csv.DictReader(f) if valid_row(r)]
        except (OSError, ValueError, csv.Error) as e:
            sys.exit(f"Tidak bisa membaca {journal_path}: {e}")
        return print(summarize(rows))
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
