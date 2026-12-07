# AlloFresh Bot — Build & Verification Report

Tanggal: 2026-11-30
Target: AlloFresh 3.1.0 (`id.allofresh.ecommerce`), hasil reverse engineering REA.

## Tujuan

Registrasi akun AlloFresh otomatis tanpa batas 2 akun per device, plus login akun tersimpan.
Antarmuka TUI dan bot Telegram, OTP termurah dari Claudexis, paralel, retry, dan rotasi proxy.

## Kontrak yang diverifikasi

- Registrasi: `POST /api/id_ID/v1/auth/registration/code` → `registration_id`,
  verifikasi `POST .../registration/code/verify` `{registration_id, phone, code}` → token.
- Login: `POST /api/id_ID/v1/auth/login/code` → `login_id`,
  verifikasi `POST .../login/code/verify` `{login_id, phone, code}` → token.
  Field `login_id` wajib (bukan `auth_id`).
- Limit device `MaxRegistrationCountPerDeviceExceeded` dilewati dengan fingerprint baru
  (`device-id`, `weak-fpid`, `fpid`, `device-ad-id`) pada nomor yang sama.
- `customers/me` dan `transcustomer/me` dipakai untuk customer id dan profil.
- Token akses berlaku ~7 hari.

## Temuan penting Claudexis

- `finish` menonaktifkan SMS lanjutan. Order yang selesai menolak `request-sms`.
- Order registrasi ditahan aktif 300 detik agar login otomatis bisa mengambil kode,
  lalu di-finish otomatis oleh janitor. Batas order aktif 25.
- `cancel` me-refund nomor bila belum ada SMS; dipakai saat timeout.

## Arsitektur

- `bot/allofresh/api.py` — klien AlloFresh async, fingerprint, klasifikasi error.
- `bot/allofresh/claudexis.py` — klien OTP async, offer termurah, polling, finish/cancel.
- `bot/allofresh/runner.py` — antrean, concurrency, retry, rotasi identitas/proxy, kode manual.
- `bot/allofresh/store.py` — SQLite akun/job, ekspor CSV.
- `bot/allofresh/tui.py` — TUI Textual (tabel job, log, modal, ekspor).
- `bot/allofresh/telegram.py` — bot Telegram admin-only, FSM, progress.
- `bot/main.py` — CLI headless.

## Verifikasi

| Uji | Hasil |
|---|---|
| Unit test (12) | lulus |
| Registrasi tunggal | sukses, ~16–18 detik |
| Registrasi paralel 3 akun | 3/3 sukses; 1 OTP timeout, retry nomor baru sukses |
| Login otomatis (order aktif) | sukses, 15–23 detik |
| Login paralel 3 akun | 3/3 sukses, 19 detik |
| Login order selesai (kode manual) | jalur manual + cooldown + gagal rapi terverifikasi |
| TUI headless | modal, tabel, saldo, registrasi nyata, keluar — tanpa error |
| Ekspor CSV / impor akun lama | berfungsi |

Akun dibuat selama pengujian: 8 (semua tersimpan dengan token, identitas, dan customer id).
Total biaya nomor: Rp2.192 (8 × Rp274). Saldo akhir Rp23.134.
Satu percobaan OTP timeout direfund oleh Claudexis.

## Tambahan (2026-12-07)

- Nama profil: generator nama Indonesia acak (`identity.py`), atau custom via `identity_mode`.
- Alamat dari kata kunci: `address.py` geocode (Nominatim/Google) →
  `POST /rest/id_ID/V2/store-selection/stores/customer/save` (toko terdekat + `store_code`) →
  `PUT /rest/id_ID/V1/transcustomer/me/address` saat registrasi. Diuji live: keyword
  "Lebak Bulus Jakarta Selatan" → toko 83504 (coverage true).
- Katalog: `catalog.py` + `GET /api/id_ID/V1/search/products` (guest `83559`). Diuji live:
  7447 produk, harga/diskon/stok nyata terparsing.
- Siklus token: `token_expires_at`, `refresh` via `/v1/auth/refresh` (body belum terverifikasi;
  fallback login ulang), loop `auto_refresh`; health check `customers/me` + loop `auto_health`.
- Ketahanan: `reconcile()` membereskan order menggantung saat start; backoff global saat
  rate-limit beruntun; dedup nomor login.
- Keamanan: enkripsi token Fernet di SQLite (`encrypt_tokens`/`encrypt_key`), prefiks `enc:`.
- Observabilitas: `store.metrics()` + perintah `metrics`; TUI bertab (Antrean/Akun/Katalog/Log).
- Verifikasi: 70 unit test lulus; ruff bersih; smoke CLI (help, metrics, address manual) + live
  geocode→store→katalog berhasil.

## Batasan

- Login otomatis hanya dalam jendela sewa nomor (order ditahan 300 detik). Setelah itu nomor
  virtual tidak bisa menerima SMS baru; login butuh kode manual dan hanya berguna untuk nomor nyata.
- Body `/v1/auth/refresh` belum tertangkap; refresh token memakai tebakan field dan jatuh ke
  login ulang bila gagal. Perlu capture untuk konfirmasi.
- Param keyword `search/products` (`keyword=`) belum diverifikasi dari capture; subcategory_id sudah.
- Geocode Nominatim mengirim kata kunci alamat ke OpenStreetMap (pihak ketiga).
- Bot Telegram belum diuji dengan token asli (token belum diisi). Handler dan FSM sudah dimuat.
- Mode proxy belum diuji dengan proxy nyata; logika rotasi/cooldown sudah ada.
- `finish_orders: true` mempercepat pembebasan slot tetapi mematikan login otomatis.
- Harga nomor dinamis; `price_cap` membatasi risiko biaya.
