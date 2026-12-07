# AlloFresh 3.1.0 — RE notes (work in progress)

## Artifact
- `AlloFresh_3.1.0.apks` SHA-256 `2f6c455a979950225fd7fc631f1e4fa7ef513c4ffaa3751b6c9c2f20f0bd6154`
- base.apk SHA-256 `7a00c098f7859b0e350a1020824afbd05916d4eb14ccf60acff5b3816b4633c7`
- Package `id.allofresh.ecommerce`, version 3.1.0 (30010001), minSdk 24, targetSdk 36
- Split: base + x86_64 (only ABI in this bundle) + en + xhdpi
- Stack: Flutter (Dart 3.5.4 AOT, snapshot hash `781898e49490868634c2419c45f09e6d`), Shorebird code push (app id a85bdece-b482-4871-908f-7016eaf7e4d4), Sentry, Firebase (FCM/RemoteConfig/Perf), dio, fingerprintjs_flutter, Unleash, AppsFlyer, Insider
- Native Java layer is a thin shell: 12,080 classes total, only 3 in app package

## API shape (static strings + runtime capture)
- Base URL regex in `libapp.so`: `https://((?:staging(?:-oss)?\.)?allofresh\.id)/(rest|api)/(en_US|id_ID)/+`
- Locale used at runtime: `id_ID`
- Service prefixes: `/v1/auth`, `/kassa/v1|v2|v3`, `/coins/v1`, `/dinar/v1`, `/bounty/v1|v2`, `/V1`, `/V2` (Magento-style)
- Full endpoint inventory recovered (146 strings) in shell history; key groups: auth (handshake, login/code, refresh, connect/mpc, customers), catalog (products, search, categories, campaigns, bundles, pwp, recommendations), cart (sync v2/v3, store-assignments, save-payment, shipping-address), checkout (`place-order`, `totals`), vouchers, payments (xendit, kredivo, tokenized), loyalty/coins, orders, help, places

## Headers observed on every request (guest)
```
user-agent: Dart/3.5 (dart:io)
mobile-version: 3.1.0 (30010001)
mobile-build-number: 30010001
mobile-os: android
device-id: <uuid persisted>
device-model: SM-A5560
device-brand: Samsung
device-ad-id: <advertising id>
weak-fpid: <64 hex>
fpid: <FingerprintJS visitor id, 20 chars>
source-code: 83559
appsflyer-campaign-name: organic
targeted_segment: new_user
x-request-id: <uuid per request>
accept-encoding: gzip
```
- `Authorization: Bearer <token>` is used after login; token pref name `allo_mobile_accesstoken`, refresh via `/v1/auth/refresh`, guest token via `guest_token`.

## Guest bootstrap
1. `POST /api/id_ID/v1/auth/handshake` (empty body) → `{"meta":{"code":200,"message":"Authentikasi pengunjung sukses"}}`
2. `POST /rest/id_ID/V1/customer/device/save` with FCM token + device_id
3. Home fan-out (banners, tiles, categories, recommendations, vouchers, pwp)

## Observed guest navigation
- Location search uses Google Places through the app (`/v1/places:autocomplete` is called via the app's own backend; Maps SDK goes direct)
- Address selection → `POST /rest/id_ID/V2/store-selection/stores/customer/save`
- Add-to-cart updates UI locally; no cart sync request until the cart page (blocked by login prompt at the time of capture)

## Auth flow (captured)
- Phone is checked first: `GET /api/id_ID/v1/auth/customers/exists?phone_number=%2B62...&source_code=83504`
  - Note: auth calls use `source-code: 83504` (catalog/guest calls use `83559`)
  - Response: `{"data":{"exists":false},"meta":{"message":"Nomor telepon tidak terdaftar"}}`
- Unregistered → `POST /api/id_ID/v1/auth/registration/code` with `{"phone":"+62...","sender_type":"whatsapp"}`
  - Response includes `registration_id` (UUID) and phone; OTP delivered over WhatsApp
  - App labels it "via Whatsapp/SMS"
- Next step in app: 6-digit OTP entry → `POST /v1/auth/registration/code/verify` (to capture)
- Registered numbers would use `/v1/auth/login/code` instead, verified by `/v1/auth/login/code/verify`
- Tokens: `allo_mobile_accesstoken` (access), refresh via `/v1/auth/refresh`, `Authorization: Bearer <token>`; logout `/v1/auth/logout`; invalidation use case exists
- `source-code` values seen: 83559 (catalog/guest), 83504 (auth), 83559 in store-selection

## Runtime capture setup (working)
- MuMu emulator (SM-A5560 spoof, Android 15 x86_64), KernelSU root
- mitmproxy CA bind-mounted into `/apex/com.android.conscrypt/cacerts` in zygote + adbd mount namespaces
- Device hosts: `192.168.18.29 allofresh.id` (bind-mounted `/system/etc/hosts`)
- Host: `mitmdump --mode reverse:https://allofresh.id@443 -w capture/api.flows`
- Capture files: `capture/api.flows` (+ `api.json` dumps). Screenshots `capture/s*.jpg`
- Flutter ignores system proxy; reverse proxy + hosts bypasses that. Frida spawn crashes this build (frida-agent SIGSEGV); frida-server must be stopped for the app to run.

## Auth contract (verified end-to-end)

Registration:

```
POST /api/id_ID/v1/auth/registration/code
{"phone": "+62...", "sender_type": "sms"}
→ 200 {"data": {"registration_id": "<uuid>", ...}}

POST /api/id_ID/v1/auth/registration/code/verify
{"registration_id": "<uuid>", "phone": "+62...", "code": "......"}
→ 200 {"data": {"access_token": "...", "session": {...}}}
```

Login:

```
POST /api/id_ID/v1/auth/login/code
{"phone": "+62...", "sender_type": "sms"}
→ 200 {"data": {"login_id": "<uuid>", ...}}

POST /api/id_ID/v1/auth/login/code/verify
{"login_id": "<uuid>", "phone": "+62...", "code": "......"}
→ 200 {"data": {"access_token": "...", "session": {...}}}
```

- Device limit: `MaxRegistrationCountPerDeviceExceeded` (429) after 2 accounts per device fingerprint.
  A fresh `device-id` + `weak-fpid` + `fpid` + `device-ad-id` bypasses it; identity can rotate mid-flow
  on the same rented number.
- Login verify requires the exact field name `login_id` (not `auth_id`); with `login_id` the request
  returns 200 + token.
- OTP sender accepted: `sms`. WhatsApp is offered by the app UI but SMS is the reliable channel.
- Access token lifetime ~7 days (`exp - iat` = 604800s), session `expired_at` +30 days.

## Claudexis order lifecycle (learned the hard way)

- `finish` marks an order completed, and **completed orders refuse `/request-sms`**
  (`success:false, "Order is not active"`). No new login SMS can arrive after finish.
- Keep registration orders active to allow a subsequent login on the same number. Rental window is
  20 minutes; active orders auto-expire and free their slot.
- Batch limit is 25 active orders. The bot holds orders for 5 minutes, then auto-finishes them.
- Cancel refunds the number unless an SMS already arrived.
- AlloFresh login OTP is rate-limited per number: a second send inside ~60s returns a rate-limit key.

## Hardening notes (bot v1.0)

- `/api/order-v2` non-idempoten dan tidak diretries buta. Bila respons hilang, bot membaca
  `/api/virtual-number/orders/active` dan mengadopsi order kosong dari service yang sama
  (maks 10 menit) alih-alih membeli lagi.
- `finish` alleen na de hold-periode; login-jobs en queued login-nummers blokkeren de janitor zodat
  een actieve login niet midden in een OTP-wacht wordt afgekapt.
- Stop annuleert taken, dan worden openstaande orders zonder opgeslagen account met retry
  geannuleerd en refunds geverifieerd. Queued jobs krijgen status `cancelled`, blijven niet hangen.
- Timeout OTP registrasi: order wordt geannuleerd/refund, daarna nieuwe poging met nieuw nummer.
- Login automatisch wacht 90 detik en stuurt dan opnieuw; kode manual hanya pada order nonaktif
  atau percobaan terakhir.
- SQLite WAL + busy timeout; migrasi kolom otomatis untuk DB lama.
- Config divalidasi (tipe, enum, batas) sebelum bot start.
