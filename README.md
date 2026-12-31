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

## Sinyal keluar dari oversold

Setelah sinyal oversold terkirim, bot mengirim satu pesan `🔺 KELUAR DARI OVERSOLD` ketika sebuah candle **close** dengan RSI kembali ke batas atau lebih. Konfirmasi saat close membuat pesannya tidak bolak-balik, tetapi datang paling cepat di akhir candle (1H atau 4H). Jika candle berikutnya sudah oversold lagi, pesan keluar tetap dikirim dan diberi keterangan.

- Hanya untuk koin yang sinyal oversold-nya sudah terkirim
- Koin yang keluar dari daftar peringkat tetap dipantau sampai sinyal keluarnya terkirim
- Penantian berakhir setelah 50 candle tanpa sinyal keluar

Sinyal ini bukan tanda bahwa harga pasti berbalik naik.

## Catatan hasil sinyal

Setiap sinyal terkirim dicatat di `signals.csv`, lalu dilengkapi harga 4 jam dan 24 jam kemudian. Ringkasannya:

```bash
cd /opt/rsi-bot
sudo -u rsibot env STATE_DIRECTORY=/var/lib/rsi-bot venv/bin/python rsi_bot.py --hasil
sudo cat /var/lib/rsi-bot/signals.csv   # data mentah
```

Instalasi tanpa systemd cukup menjalankan `venv/bin/python rsi_bot.py --hasil`.

Catatan yang gagal ditulis ke `signals.csv` disimpan sementara di `state.json`, lalu dimasukkan setelah penulisan berhasil, termasuk setelah restart.

Kumpulkan puluhan sinyal dulu sebelum menyimpulkan. Sinyal dari satu kejadian pasar (banyak koin turun bersamaan) cenderung bergerak searah, sehingga tidak bisa dianggap bukti yang berdiri sendiri.

## Fitur

- Daftar koin mengikuti ranking market cap dari CoinGecko, diperbarui tiap 15 menit
- Stablecoin tidak dihitung dalam ranking dan tidak di-scan
- Token wrapped/staking (WBTC, WBETH, STETH, WSTETH, WEETH, BNSOL) dan token emas XAUT dikecualikan
- Koin tanpa pair USDT di Binance Spot diganti peringkat berikutnya
- Maksimal satu notifikasi per koin, per timeframe, per candle (tetap berlaku setelah restart)
- Menangani rate limit Binance (HTTP 429/418 dan header weight)
- Memberi jeda antar pesan Telegram (1,1 detik untuk chat pribadi, 3,1 detik untuk grup/channel) dan mematuhi `retry_after`
- `state.json` yang rusak dicadangkan dan dilaporkan, tidak ditimpa begitu saja
- Status data pasar dan pengiriman Telegram dipantau terpisah (`status.json`)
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

### 2. Buat user khusus dan unduh bot

Bot dijalankan oleh user `rsibot` yang tidak punya hak `root` dan tidak bisa login.

```bash
sudo apt update
sudo apt install -y git python3-venv
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin rsibot
sudo git clone https://github.com/rmdnl/RSI-1H-4H-Telegram.git /opt/rsi-bot
cd /opt/rsi-bot
```

### 3. Pasang dependensi

```bash
sudo python3 -m venv venv
sudo venv/bin/pip install -r requirements.txt
sudo chmod -R a+rX /opt/rsi-bot
```

### 4. Isi konfigurasi

```bash
sudo cp env.example .env
sudo chown root:rsibot .env
sudo chmod 640 .env          # dibaca root dan rsibot saja
sudo nano .env
```

Isi `TELEGRAM_BOT_TOKEN` dan `TELEGRAM_CHAT_ID`. Simpan dengan `Ctrl+O`, `Enter`, lalu keluar dengan `Ctrl+X`.

### 5. Uji sebagai user bot

```bash
sudo -u rsibot venv/bin/python rsi_bot.py --cek            # tampilkan RSI semua koin
sudo -u rsibot venv/bin/python rsi_bot.py --test-telegram  # kirim pesan uji
```

Lanjutkan hanya jika tabel RSI muncul dan pesan uji masuk ke Telegram.

### 6. Jalankan sebagai service

```bash
sudo cp rsi-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now rsi-bot
sudo systemctl status rsi-bot
```

Status `active (running)` berarti bot sudah berjalan. Jalankan bot lewat service, bukan manual, karena hanya service yang punya folder untuk menyimpan `state.json`.

## Pindah dari instalasi lama

Jika bot sudah berjalan dari `~/rsi-bot`, hentikan dulu dengan `sudo systemctl stop rsi-bot`, lalu kerjakan langkah 2 sampai 5. Di langkah 4, ganti `sudo cp env.example .env` dengan `sudo cp ~/rsi-bot/.env .env`. Agar sinyal yang sudah terkirim tidak dikirim ulang, salin juga statusnya (lewati jika file itu tidak ada):

```bash
sudo install -d -o rsibot -g rsibot -m 750 /var/lib/rsi-bot
sudo install -o rsibot -g rsibot -m 600 ~/rsi-bot/state.json /var/lib/rsi-bot/state.json
```

Lanjutkan ke langkah 6, lalu `sudo systemctl restart rsi-bot`. Setelah bot baru terbukti berjalan, hapus folder lama karena masih menyimpan token.

## Keamanan service

| Aspek | Pengaturan |
|-------|------------|
| User | `rsibot`, tanpa shell login dan tanpa hak root |
| Kode | Milik `root`, hanya bisa dibaca bot |
| Token (`.env`) | `root:rsibot`, mode `640` |
| Data yang bisa ditulis | Hanya `/var/lib/rsi-bot` (dan `/tmp` pribadi) |
| Tahap 1 (aktif) | `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict`, `ProtectHome`, tanpa capability |
| Tahap 2 (opsional) | Pembatasan system call dan lainnya, ada di bagian bawah `rsi-bot.service` |

Setelah tahap 1 berjalan normal, buka `/etc/systemd/system/rsi-bot.service`, aktifkan baris tahap 2, lalu jalankan `sudo systemctl daemon-reload && sudo systemctl restart rsi-bot` dan pantau log. Jika bot gagal start, beri `#` lagi pada baris tersebut.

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
| `EXIT_ALERT` | `true` | Kirim sinyal keluar dari oversold |
| `SIGNAL_LOG` | `true` | Catat sinyal dan hasilnya ke `signals.csv` |
| `EXCLUDE_SYMBOLS` | kosong | Koin tambahan yang dikecualikan, contoh `PAXG` |
| `BINANCE_URL` | `https://data-api.binance.vision` | Endpoint data pasar publik Binance |

## Mengelola service

| Keperluan | Perintah |
|-----------|----------|
| Lihat status | `sudo systemctl status rsi-bot` |
| Lihat log | `journalctl -u rsi-bot -f` |
| Restart (setelah mengubah `.env`) | `sudo systemctl restart rsi-bot` |
| Hentikan | `sudo systemctl stop rsi-bot` |

## Memeriksa kesehatan bot

```bash
sudo cat /var/lib/rsi-bot/status.json
```

| Bagian | Arti |
|--------|------|
| `market_data` | Ranking dan candle berhasil diambil |
| `telegram` | Hasil pengiriman terakhir. `ok: null` berarti belum ada pesan yang dicoba sejak start |
| `telegram.pending_signals` | Sinyal yang ditemukan tetapi belum terkirim |
| `state` | `state.json` bisa dibaca dan ditulis |

Jika Telegram mati, bot tidak bisa memberi tahu lewat Telegram. Gangguan dicatat di log (setelah 10 menit) dan di `status.json`, lalu dilaporkan setelah pengiriman pulih.

## Memperbarui

Memperbarui ke versi terbaru (menimpa `rsi-bot.service`, jadi aktifkan lagi tahap 2 jika dipakai):

```bash
cd /opt/rsi-bot
sudo git pull
sudo venv/bin/pip install -r requirements.txt
sudo cp rsi-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart rsi-bot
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
| `status=217/USER` | User `rsibot` belum dibuat, lihat langkah 2 |
| `Tidak bisa membaca .../.env` | Jalankan dengan `sudo -u rsibot`, dan pastikan `.env` bermode `640` dengan grup `rsibot` |
| `Permission denied` pada file kode setelah update | `sudo chmod -R a+rX /opt/rsi-bot` lalu `sudo chmod 640 /opt/rsi-bot/.env` |
| `state.json rusak` | File lama disimpan sebagai `state.corrupt-<waktu>.json` di `/var/lib/rsi-bot`. Bot tetap berjalan |
| `state.json terkunci` atau `sinyal ditahan` | File tidak bisa dibaca atau dicadangkan. Perbaiki dengan `sudo chown -R rsibot:rsibot /var/lib/rsi-bot`, lalu restart |
| `Pengiriman Telegram gagal sejak ...` di log | Periksa token, chat ID, dan koneksi. Uji dengan `--test-telegram` |
| `Konfigurasi ... tidak valid` | Perbaiki nilai tersebut di `.env`, komentar ditulis di baris terpisah |
| Tidak ada notifikasi | Wajar jika tidak ada koin yang oversold. Cek dengan `--cek` |

## Keamanan

Jangan commit file `.env`, karena berisi token bot. Jika token pernah terpublikasi, buat ulang lewat @BotFather (`/revoke`).

## Disclaimer

Bot ini hanya alat bantu pemantauan, bukan saran finansial. RSI oversold tidak menjamin harga akan naik. Keputusan trading sepenuhnya tanggung jawab pengguna.
