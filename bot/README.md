# AlloFresh Bot

Registrasi akun AlloFresh otomatis (tanpa batas 2 akun per device) dan login akun tersimpan.
Tersedia sebagai TUI, bot Telegram, dan perintah headless.

Dibangun dari hasil reverse engineering AlloFresh 3.1.0 (`id.allofresh.ecommerce`), lihat
`capture/FINDINGS.md`. Bot memakai Claudexis sebagai penyedia OTP dan memilih nomor termurah
yang tersedia.

## Fitur

- Registrasi paralel dengan antrean, concurrency, dan jeda kirim OTP.
- Device fingerprint baru untuk setiap percobaan → menembus limit registrasi per device.
- Nama profil Indonesia otomatis acak, atau custom (`identity_mode`).
- Alamat registrasi dari kata kunci: geocode → toko terdekat otomatis → simpan alamat
  (`address_mode: keyword`). Dukung alamat manual dan geocoder Nominatim/Google.
- Lihat produk, harga, diskon, dan stok di toko terdekat (`catalog`).
- Perpanjang token otomatis sebelum kedaluwarsa (`refresh`, `auto_refresh`) dan cek
  akun hidup/mati (`health`, `auto_health`).
- Resume setelah crash: order Claudexis menggantung dibereskan saat start.
- Backoff global saat rate-limit beruntun; rotasi proxy dan cooldown per job.
- Retry berlapis untuk transport, OTP telat, kode salah, dan flow kedaluwarsa.
- OTP otomatis dari Claudexis; kode manual didukung untuk login nomor nyata.
- Penyimpanan akun SQLite (token opsional dienkripsi Fernet) + ekspor CSV + metrics.
- TUI bertab (Antrean/Akun/Katalog/Log) dan bot Telegram dengan kontrol admin.
- Guard saldo: berhenti bila saldo Claudexis tidak cukup.

## Instalasi

```powershell
cd C:\Aksara\BOT\REA\ALLOFRESH
python -m venv bot\.venv
bot\.venv\Scripts\python.exe -m pip install -r bot\requirements.txt
copy bot\config.example.yaml bot\config.yaml
```

Isi `claudexis_key` di `bot/config.yaml` (atau set `CLAUDEXIS_API_KEY`).
Isi `telegram_token` dan `telegram_admins` bila memakai Telegram.

Untuk rotasi IP, isi `proxies` dengan `http://user:pass@host:port` (atau `host:port`) lalu ubah
`proxy_mode` menjadi `rotate`. Proxy yang gagal masuk cooldown `proxy_fail_cooldown` detik.

## Pemakaian

```powershell
cd C:\Aksara\BOT\REA\ALLOFRESH

# TUI
bot\.venv\Scripts\python.exe -m bot tui

# TUI + bot Telegram dalam satu proses
bot\.venv\Scripts\python.exe -m bot tui --telegram

# Bot Telegram saja
bot\.venv\Scripts\python.exe -m bot telegram

# Headless
bot\.venv\Scripts\python.exe -m bot register -n 5
bot\.venv\Scripts\python.exe -m bot login +6285719059675 --code 123456
bot\.venv\Scripts\python.exe -m bot export -o accounts.csv
bot\.venv\Scripts\python.exe -m bot import-legacy accounts
bot\.venv\Scripts\python.exe -m bot balance
bot\.venv\Scripts\python.exe -m bot accounts
bot\.venv\Scripts\python.exe -m bot address "Lebak Bulus Jakarta Selatan"
bot\.venv\Scripts\python.exe -m bot catalog "indomie"
bot\.venv\Scripts\python.exe -m bot refresh            # semua token yang mau kedaluwarsa
bot\.venv\Scripts\python.exe -m bot health             # cek semua akun hidup/mati
bot\.venv\Scripts\python.exe -m bot metrics
bot\.venv\Scripts\python.exe -m bot doctor
```

### Alamat & nama

Atur alamat lewat config, env, atau TUI/Telegram — cukup kata kunci, sisanya dicocokkan
otomatis:

```yaml
address_mode: keyword
address_keyword: "Lebak Bulus Jakarta Selatan"
auto_store_from_address: true   # store_code diambil dari toko terdekat alamat
geocoder: nominatim             # atau google + google_api_key
```

Env: `BOT_ADDRESS_KEYWORD`, `GOOGLE_API_KEY`. Nama profil acak (Indonesia) secara default;
untuk custom set `identity_mode: custom` dengan `first_name`/`last_name`. Pratinjau tanpa
registrasi: `address "<kata kunci>"`.

### TUI

Tab: **Antrean** (job), **Akun** (akun tersimpan + health + kedaluwarsa), **Katalog**
(cari produk & harga di toko terdekat), **Log**.

| Tombol | Aksi |
|---|---|
| `r` | Registrasi (jumlah + harga maksimum) |
| `l` | Login nomor tersimpan |
| `c` | Kirim kode OTP manual |
| `f` | Perpanjang token yang mau kedaluwarsa |
| `h` | Cek akun hidup/mati |
| `p` | Pause / lanjut |
| `s` | Stop semua job |
| `e` | Ekspor CSV |
| `b` | Cek saldo |
| `q` | Keluar |

### Telegram

Perintah: `/start` `/status` `/register` `/login` `/code` `/pause` `/resume` `/stop`
`/balance` `/accounts` `/catalog [kata kunci]` `/address [kata kunci]` `/refresh [nomor...]`
`/health` `/metrics` `/export` `/settings`.

`/code 123456` mengisi job yang menunggu kode; `/code <job> <kode>` untuk job tertentu.
Bila `telegram_admins` kosong, semua pengguna diizinkan — tambahkan ID agar aman.

## Cara kerja

Alur registrasi per job:

1. Ambil penawaran nomor termurah (cap harga) dari Claudexis.
2. Order nomor, buat identitas device baru.
3. `POST /api/id_ID/v1/auth/handshake`.
4. Cek nomor: `GET /api/id_ID/v1/auth/customers/exists`.
5. Kirim OTP (`registration/code` atau `login/code` bila nomor daur ulang).
6. Poll pesan order, verifikasi kode, ambil token + customer id.
7. Isi profil, simpan akun, tahan order (finish hanya bila `finish_orders` aktif).

Penanganan error:

| Respons | Aksi |
|---|---|
| `MaxRegistrationCountPerDeviceExceeded` | identitas device baru, nomor sama |
| `...OTPRateLimitExceeded` / 429 | cooldown, rotasi proxy, kirim ulang |
| `...OTPExpiredFlow` | kirim ulang kode |
| `...OTPInvalidCode` | tunggu kode baru, verifikasi ulang |
| timeout OTP | batalkan order, nomor baru |
| transport / 5xx | retry dengan backoff |

Login memakai identitas dan nomor akun yang tersimpan. Order registrasi ditahan tetap aktif
selama `order_hold_seconds` (default 300 detik) agar login otomatis bisa mengambil kode.
Login otomatis menunggu 90 detik lalu mengirim ulang kode; kode manual diminta bila order
sudah nonaktif atau pada percobaan terakhir. Setelah hold, order diselesaikan otomatis
(finish menonaktifkan SMS baru). Token akun berlaku sekitar 7 hari, jadi simpan token hasil
registrasi.

## Struktur

```
bot/
  config.yaml            # konfigurasi runtime (gitignored)
  allofresh/
    api.py               # klien HTTP AlloFresh (auth, store, alamat, katalog, refresh)
    claudexis.py         # klien OTP Claudexis
    config.py            # loader konfigurasi
    errors.py            # klasifikasi error
    identity.py          # generator nama Indonesia (random/custom)
    address.py           # geocode kata kunci + payload alamat
    catalog.py           # parse & format produk/harga
    proxy.py             # pool proxy + cooldown
    runner.py            # antrean dan orkestrasi job
    store.py             # SQLite akun/job + enkripsi + metrics + ekspor
    telegram.py          # antarmuka Telegram
    tui.py               # antarmuka Textual (tab)
  main.py                # CLI
```

## Perlindungan biaya

- Hanya nomor di bawah `price_cap` yang dibeli; harga termurah dipilih lebih dulu.
- Order yang responsnya hilang diadopsi kembali dari daftar order aktif (order kosong,
  service sama, maks 10 menit) alih-alih membeli nomor kedua.
- Timeout OTP membatalkan order (refund) lalu mencoba nomor baru.
- Stop membatalkan dan merefund order yang belum tersimpan sebagai akun, dengan retry.
- `min_balance` mem-pause antrean saat saldo menipis; job baru berhenti jika saldo < harga.
- Order ditahan 300 detik untuk login, lalu di-finish otomatis. Janitor tidak menyentuh order
  milik job login yang sedang antre/berjalan. Batas Claudexis 25 order aktif.

## Catatan

- Harga nomor berubah-ubah; `price_cap` membatasi biaya. Default Rp1.500.
- Order yang sudah menerima SMS tidak bisa direfund.
- Simpan `bot/data` dan CSV karena berisi token akun. Aktifkan `encrypt_tokens` + `encrypt_key`
  (Fernet) untuk enkripsi token di SQLite.
- `source-code` auth memakai `83504`; katalog/store-selection memakai `83559`. `auto_store_from_address`
  menimpa `store_code` dengan toko terdekat alamat.
- Geocode Nominatim mengirim kata kunci alamat ke OpenStreetMap; pakai `geocoder: google` bila perlu.
- Endpoint `/v1/auth/refresh` belum tertangkap body-nya; bila refresh gagal, bot jatuh ke login ulang
  (hanya berhasil dalam jendela sewa nomor / nomor nyata).
