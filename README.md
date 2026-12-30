# RSI 1H & 4H Telegram Alert

Bot Python ringan yang memantau **RSI 14** pada 20 koin crypto dengan market cap teratas (pair USDT, Binance Spot), lalu mengirim notifikasi Telegram saat oversold.

Bot ini **hanya memberi notifikasi**. Ia tidak melakukan order dan tidak membutuhkan API key Binance.

## Kondisi notifikasi

Notifikasi dikirim jika **salah satu** kondisi terpenuhi:

| Timeframe | Kondisi |
|-----------|---------|
| 1H | RSI 14 < 25 |
| 4H | RSI 14 < 30 |

Contoh pesan:

```
🔻 RSI OVERSOLD

#3 BNB/USDT | TF 1H
RSI 14: 23.41 (di bawah 25)
Harga: 612.4 USDT
```

*(angka di atas hanya ilustrasi)*

## Fitur

- Daftar koin mengikuti ranking market cap dari CoinGecko, diperbarui tiap 15 menit
- Stablecoin tidak dihitung dalam ranking dan tidak di-scan
- Token wrapped/staking (WBTC, WBETH, STETH, WSTETH, WEETH, BNSOL) dikecualikan
- Koin tanpa pair USDT di Binance Spot diganti peringkat berikutnya
- Maksimal satu notifikasi per koin, per timeframe, per candle (tetap berlaku setelah restart)
- Menangani rate limit Binance (HTTP 429/418 dan header weight)
- Memberi jeda antar pesan Telegram (1,1 detik untuk chat pribadi, 3,1 detik untuk grup/channel) dan mematuhi `retry_after`
- Peringatan Telegram jika bot bermasalah lebih dari 10 menit, dan saat sudah pulih (bisa dimatikan)
- Koin baru listing diabaikan sampai datanya cukup (56 candle untuk RSI 14)
- Satu dependensi: `requests`

## Kebutuhan

- Python 3.10 atau lebih baru (Ubuntu 22.04 ke atas sudah memenuhi)
- Bot Telegram (token dan chat ID)
- Opsional tetapi disarankan: [Demo API key CoinGecko](https://www.coingecko.com/en/api/pricing) (gratis)

## Instalasi (Ubuntu / VPS)

### 1. Siapkan bot Telegram

1. Chat [@BotFather](https://t.me/BotFather), kirim `/newbot`, lalu salin **token** yang diberikan.
2. Kirim satu pesan ke bot baru Anda.
3. Buka `https://api.telegram.org/bot<TOKEN>/getUpdates` di browser dan salin angka `chat.id`.

### 2. Unduh bot

```bash
sudo apt update
sudo apt install -y git python3-venv
cd ~
git clone https://github.com/rmdnl/RSI-1H-4H-Telegram.git rsi-bot
cd rsi-bot
```

> Jika muncul `destination path 'rsi-bot' already exists`, folder lama masih ada. Ganti namanya dengan `mv ~/rsi-bot ~/rsi-bot-lama`, lalu ulangi `git clone` dan `cd rsi-bot`. Jika `.env` lama sudah terisi, salin dengan `cp ~/rsi-bot-lama/.env .` lalu di langkah 4 lewati perintah `cp env.example .env`.

### 3. Pasang dependensi

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
```

### 4. Isi konfigurasi

```bash
cp env.example .env
chmod 600 .env   # hanya Anda yang bisa membaca token
nano .env
```

Isi `TELEGRAM_BOT_TOKEN` dan `TELEGRAM_CHAT_ID`. Simpan dengan `Ctrl+O`, `Enter`, lalu keluar dengan `Ctrl+X`.

### 5. Uji

```bash
venv/bin/python rsi_bot.py --cek            # tampilkan RSI semua koin, tanpa Telegram
venv/bin/python rsi_bot.py --test-telegram  # kirim pesan uji
```

Lanjutkan hanya jika tabel RSI muncul dan pesan uji masuk ke Telegram.

### 6. Jalankan sebagai service

Jalankan dari dalam folder bot. Perintah pertama otomatis menyesuaikan user dan path (termasuk jika Anda login sebagai `root`).

```bash
sed -e "s|^User=.*|User=$(whoami)|" -e "s|/home/ubuntu/rsi-bot|$(pwd)|g" rsi-bot.service | sudo tee /etc/systemd/system/rsi-bot.service
sudo systemctl daemon-reload
sudo systemctl enable rsi-bot
sudo systemctl restart rsi-bot
sudo systemctl status rsi-bot
```

Status `active (running)` berarti bot sudah berjalan. Untuk mencoba tanpa service, jalankan `venv/bin/python rsi_bot.py` dan hentikan dengan `Ctrl+C`.

## Konfigurasi (`.env`)

| Variabel | Default | Keterangan |
|----------|---------|------------|
| `TELEGRAM_BOT_TOKEN` | - | **Wajib.** Token dari BotFather |
| `TELEGRAM_CHAT_ID` | - | **Wajib.** Tujuan notifikasi |
| `COINGECKO_API_KEY` | kosong | Demo API key CoinGecko |
| `TOP_N` | `20` | Jumlah koin yang di-scan (1 sampai 100) |
| `RSI_PERIOD` | `14` | Periode RSI |
| `RSI_1H_BELOW` | `25` | Batas RSI timeframe 1H |
| `RSI_4H_BELOW` | `30` | Batas RSI timeframe 4H |
| `SCAN_INTERVAL` | `60` | Jeda antar scan dalam detik (minimal 15) |
| `RANKING_INTERVAL` | `900` | Jeda pembaruan ranking dalam detik (minimal 300) |
| `CLOSED_CANDLE_ONLY` | `false` | `true` = hanya menghitung candle yang sudah close |
| `ERROR_ALERT` | `true` | Kirim peringatan jika bot bermasalah |
| `EXCLUDE_SYMBOLS` | kosong | Koin tambahan yang dikecualikan, contoh `PAXG,XAUT` |
| `BINANCE_URL` | `https://data-api.binance.vision` | Endpoint data pasar publik Binance |

## Mengelola service

| Keperluan | Perintah |
|-----------|----------|
| Lihat status | `sudo systemctl status rsi-bot` |
| Lihat log | `journalctl -u rsi-bot -f` |
| Restart (setelah mengubah `.env`) | `sudo systemctl restart rsi-bot` |
| Hentikan | `sudo systemctl stop rsi-bot` |

Memperbarui ke versi terbaru:

```bash
cd ~/rsi-bot && git pull && venv/bin/pip install -r requirements.txt && sudo systemctl restart rsi-bot
```

## Cara kerja

1. Mengambil daftar market cap (250 koin per halaman, lanjut ke halaman berikutnya sampai `TOP_N` terpenuhi, maksimal peringkat 1000) dan daftar stablecoin dari CoinGecko.
2. Mencocokkannya dengan pair USDT yang aktif di Binance. Koin yang baru pertama masuk dan selisih harganya lebih dari 30% antara kedua sumber dilewati, untuk menghindari ticker yang sama tetapi koinnya berbeda.
3. Mengambil 200 candle per koin untuk tiap timeframe, lalu menghitung RSI dengan smoothing Wilder.
4. Mengirim notifikasi jika RSI di bawah batas.

Secara default RSI dihitung termasuk candle yang **masih berjalan**, sehingga nilainya bisa berubah sebelum candle close. Jika kondisi masih terpenuhi di candle berikutnya, notifikasi dikirim lagi.

## Pemakaian rate limit (pengaturan default)

| API | Pemakaian | Batas |
|-----|-----------|-------|
| Binance, scan | ±80 weight per menit (20 koin × 2 timeframe × weight 2) | 6.000 weight per menit per IP |
| Binance, pembaruan ranking | ±24 weight tiap 15 menit | sama |
| CoinGecko | 2 request tiap 15 menit (±5.800 per bulan) | Demo plan: 100 per menit, 10.000 per bulan |

Menurunkan `RANKING_INTERVAL` di bawah sekitar 600 detik dapat menghabiskan kuota bulanan CoinGecko.

Jika `TOP_N` besar sehingga butuh halaman tambahan, tiap halaman menambah 1 request per pembaruan (2 halaman: ±8.900 per bulan). Jika butuh 3 halaman atau lebih, naikkan `RANKING_INTERVAL` menjadi `1800`.

## Troubleshooting

| Gejala | Solusi |
|--------|--------|
| `Isi TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID` | Pastikan file `.env` ada di folder yang sama dengan `rsi_bot.py` dan sudah terisi |
| `Telegram menolak (HTTP 401)` | Token salah |
| `Telegram menolak (HTTP 400)` atau `403` | Periksa chat ID, dan pastikan Anda sudah mengirim pesan ke bot |
| `Gagal memperbarui ranking` dengan kode `429` | Isi `COINGECKO_API_KEY` atau perbesar `RANKING_INTERVAL` |
| `⚠️ Bot RSI bermasalah` | Lihat penyebabnya di `journalctl -u rsi-bot -n 50`. Jika jaringan atau Telegram mati total, peringatan tidak bisa terkirim |
| `Bot ini butuh Python 3.10` | Cek dengan `python3 --version`. Perbarui Python atau OS, lalu buat ulang venv dengan `rm -rf venv` dan ulangi langkah 3 |
| `Konfigurasi ... tidak valid` | Perbaiki nilai tersebut di `.env`, komentar ditulis di baris terpisah |
| Tidak ada notifikasi | Wajar jika tidak ada koin yang oversold. Cek dengan `--cek` |

## Keamanan

Jangan commit file `.env`, karena berisi token bot. Jika token pernah terpublikasi, buat ulang lewat @BotFather (`/revoke`).

## Disclaimer

Bot ini hanya alat bantu pemantauan, bukan saran finansial. RSI oversold tidak menjamin harga akan naik. Keputusan trading sepenuhnya tanggung jawab pengguna.
