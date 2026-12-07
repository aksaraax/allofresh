"""Command line entrypoint for the AlloFresh bot."""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

from .allofresh.catalog import format_products, format_rupiah
from .allofresh.claudexis import Claudexis
from .allofresh.config import DEFAULT_CONFIG, Settings
from .allofresh.runner import Runner
from .allofresh.store import Store, make_cipher

LEVEL_MARKS = {
    "info": "·",
    "warn": "!",
    "error": "✗",
    "success": "✓",
    "code": "→",
}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="allofresh-bot", description="Bot registrasi & login AlloFresh")
    p.add_argument("--config", help="path config.yaml")
    sub = p.add_subparsers(dest="cmd", required=True)

    tui = sub.add_parser("tui", help="jalankan TUI")
    tui.add_argument("--telegram", action="store_true", help="jalankan juga bot Telegram")

    sub.add_parser("telegram", help="jalankan bot Telegram saja")

    reg = sub.add_parser("register", help="registrasi akun (headless)")
    reg.add_argument("-n", "--count", type=int, required=True)
    reg.add_argument("-y", "--yes", action="store_true", help="lewati konfirmasi biaya")

    login = sub.add_parser("login", help="login akun (headless)")
    login.add_argument("phones", nargs="+")
    login.add_argument("--code", action="append", default=[], help="kode OTP manual (boleh berulang)")

    export = sub.add_parser("export", help="ekspor akun ke CSV")
    export.add_argument("-o", "--out", help="path CSV")

    sub.add_parser("balance", help="cek saldo & harga nomor")
    sub.add_parser("accounts", help="daftar akun tersimpan")

    cat = sub.add_parser("catalog", help="lihat produk & harga di toko terdekat")
    cat.add_argument("keyword", nargs="?", help="kata kunci pencarian produk")
    cat.add_argument("--subcategory", help="subcategory_id")
    cat.add_argument("--limit", type=int, default=20)
    cat.add_argument("--order", help="best_sellers|price_low_to_high|price_high_to_low|discount_percent")

    adr = sub.add_parser("address", help="pratinjau alamat & toko dari kata kunci")
    adr.add_argument("keyword", nargs="?", help="kata kunci alamat (default dari config)")

    ref = sub.add_parser("refresh", help="perpanjang token akun")
    ref.add_argument("phones", nargs="*", help="nomor tertentu; kosong = semua yang mau kedaluwarsa")

    hp = sub.add_parser("health", help="cek akun masih hidup")
    hp.add_argument("phones", nargs="*", help="nomor tertentu; kosong = semua")

    sub.add_parser("metrics", help="statistik registrasi & biaya")
    imp = sub.add_parser("import-legacy", help="impor akun dari folder JSON lama")
    imp.add_argument("folder")
    sub.add_parser("doctor", help="periksa konfigurasi & konektivitas")
    sub.add_parser("init", help="buat config.yaml dari contoh")
    return p


def make_settings(args: argparse.Namespace) -> Settings:
    cfg = Settings.load(args.config)
    if not cfg.claudexis_key:
        sys.exit("Claudexis API key kosong. Isi claudexis_key di config.yaml atau CLAUDEXIS_API_KEY.")
    try:
        for warning in cfg.validate():
            print(f"peringatan: {warning}")
    except ValueError as exc:
        sys.exit(f"config tidak valid: {exc}")
    return cfg


def build_store(cfg: Settings) -> Store:
    cipher = make_cipher(cfg.encrypt_key) if cfg.encrypt_tokens else None
    return Store(cfg.db_path, cipher=cipher)


async def open_app(cfg: Settings, *, reconcile: bool = False):
    store = build_store(cfg)
    await store.open()
    otp = Claudexis(cfg.claudexis_key)
    runner = Runner(cfg, store, otp)
    if reconcile:
        await runner.reconcile()
        runner.start_background()
    return store, otp, runner


async def run_headless(
    cfg: Settings, *, register: int | None, phones: list[str], codes: list[str], confirm: bool = False
) -> int:
    store, otp, runner = await open_app(cfg, reconcile=True)
    code_task: asyncio.Task | None = None
    code_queue = list(codes)
    manual_attempts = 0

    def on_event(event: dict) -> None:
        nonlocal code_task, manual_attempts
        stamp = time.strftime("%H:%M:%S")
        mark = LEVEL_MARKS.get(event["level"], "·")
        print(f"{stamp} {mark} {event['text']}", flush=True)
        if event["level"] == "code":
            if code_queue:
                runner.supply_code(code_queue.pop(0), event["job"])
            elif sys.stdin and sys.stdin.isatty() and manual_attempts < 5:
                manual_attempts += 1
                code_task = asyncio.create_task(prompt_code(runner, event["job"]))

    runner.on_event(on_event)
    try:
        if register is not None:
            bal = await runner.balance()
            try:
                offer = await runner._offer_cheapest(refresh=True)
                price = int(offer.get("final_price") or 0)
            except Exception as exc:
                print(f"gagal ambil harga: {exc}")
                return 1
            print(f"Saldo Rp{bal:,} · harga termurah Rp{price:,} · {register} akun ≈ Rp{price * register:,}")
            if bal < price * register:
                print("saldo mungkin tidak cukup")
            if not confirm:
                answer = await asyncio.get_running_loop().run_in_executor(
                    None, input, f"Lanjut registrasi {register} akun? [y/N] "
                )
                if answer.strip().lower() not in ("y", "ya"):
                    return 0
            runner.enqueue_register(register)
        else:
            runner.enqueue_login(phones)

        while runner.busy:
            await asyncio.sleep(0.7)
    except KeyboardInterrupt:
        print("\nmenghentikan...")
        await runner.stop()
    finally:
        if code_task:
            code_task.cancel()
        await runner.stop()
        await otp.__aexit__()
        await store.close()
    stats = runner.stats()
    print(f"selesai: {stats['success']} sukses, {stats['failed']} gagal, biaya Rp{stats['spent']:,}")
    return 0 if stats["failed"] == 0 else 1


async def prompt_code(runner: Runner, job_id: int) -> None:
    loop = asyncio.get_running_loop()
    try:
        value = await loop.run_in_executor(None, input, f"Kode OTP untuk job #{job_id}: ")
    except (EOFError, KeyboardInterrupt):
        return
    if value.strip():
        runner.supply_code(value, job_id)


async def cmd_balance(cfg: Settings) -> int:
    async with Claudexis(cfg.claudexis_key) as otp:
        bal = await otp.balance()
        print(f"Saldo Claudexis: Rp{bal:,}")
        offers = await otp.offers(cfg.service_id, cfg.country_id)
        rows = [o for o in offers if o.get("can_order")]
        rows.sort(key=lambda o: int(o.get("final_price") or 10**9))
        for o in rows[:10]:
            print(f"  Rp{int(o.get('final_price') or 0):>6,}  id={o.get('id')}  stok={o.get('stock')}  delivery={o.get('delivery_percent')}%")
    return 0


async def cmd_accounts(cfg: Settings) -> int:
    store = build_store(cfg)
    await store.open()
    try:
        rows = await store.all_accounts()
    finally:
        await store.close()
    if not rows:
        print("belum ada akun")
        return 0
    print(f"{len(rows)} akun:")
    for r in rows[:50]:
        created = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["created_at"]))
        print(f"  {r['phone']}  id={r['customer_id']}  status={r['status']}  dibuat={created}  order={r['order_ref'] or '-'}")
    return 0


async def cmd_import(cfg: Settings, folder: str) -> int:
    import json
    from datetime import datetime

    from .allofresh.runner import normalize_phone

    path = Path(folder)
    if not path.is_dir():
        print(f"folder tidak ada: {folder}")
        return 1
    store = build_store(cfg)
    await store.open()
    count = 0
    try:
        for file in sorted(path.glob("*.json")):
            try:
                raw = json.loads(file.read_text(encoding="utf-8"))
                identity = raw.get("device") or raw.get("identity")
                phone = normalize_phone(raw.get("phone", ""))
                if not phone or not identity:
                    continue
                created = raw.get("created_at")
                try:
                    created_ts = datetime.fromisoformat(created).timestamp() if created else None
                except (TypeError, ValueError):
                    created_ts = None
                await store.save_account(
                    {
                        "phone": phone,
                        "customer_id": raw.get("customer_id"),
                        "token": raw.get("token"),
                        "identity": identity,
                        "store_code": cfg.store_code,
                        "proxy": None,
                        "order_ref": raw.get("order_ref"),
                        "last_auth_id": raw.get("last_auth_id"),
                        "session": raw.get("session"),
                        "created_at": created_ts,
                    }
                )
                count += 1
            except Exception as exc:
                print(f"lewati {file.name}: {exc}")
    finally:
        await store.close()
    print(f"{count} akun diimpor")
    return 0


async def cmd_catalog(cfg: Settings, args: argparse.Namespace) -> int:
    store, otp, runner = await open_app(cfg)
    try:
        products, total = await runner.browse_catalog(
            keyword=args.keyword, subcategory_id=args.subcategory, limit=args.limit, order=args.order
        )
        print(f"toko {cfg.store_code} · {total} produk" + (f" untuk '{args.keyword}'" if args.keyword else ""))
        print(format_products(products, limit=args.limit))
    except Exception as exc:
        print(f"gagal ambil katalog: {exc}")
        return 1
    finally:
        await otp.__aexit__()
        await store.close()
    return 0


async def cmd_address(cfg: Settings, keyword: str | None) -> int:
    store, otp, runner = await open_app(cfg)
    try:
        preview = await runner.address_preview(keyword)
        if not preview:
            print("alamat tidak ditemukan (cek address_keyword / geocoder)")
            return 1
        print(f"alamat     : {preview['display_name']}")
        print(f"kota       : {preview['city']}  kec: {preview['district']}  pos: {preview['postcode']}")
        print(f"koordinat  : {preview['lat']}, {preview['lng']}")
        print(f"toko terpilih: {preview['store_code']}")
    except Exception as exc:
        print(f"gagal: {exc}")
        return 1
    finally:
        await otp.__aexit__()
        await store.close()
    return 0


async def cmd_refresh(cfg: Settings, phones: list[str]) -> int:
    store, otp, runner = await open_app(cfg)
    try:
        if phones:
            from .allofresh.runner import normalize_phone

            ok = 0
            for phone in phones:
                if await runner.refresh_account(normalize_phone(phone)):
                    ok += 1
            print(f"{ok}/{len(phones)} token diperpanjang")
        else:
            done = await runner.refresh_expiring()
            print(f"{done} token diperpanjang")
    finally:
        await runner.stop()
        await otp.__aexit__()
        await store.close()
    return 0


async def cmd_health(cfg: Settings, phones: list[str]) -> int:
    store, otp, runner = await open_app(cfg)
    try:
        if phones:
            from .allofresh.runner import normalize_phone

            for phone in phones:
                p = normalize_phone(phone)
                print(f"{p}: {await runner.check_account(p)}")
        else:
            out = await runner.check_all()
            print(f"hidup {out['alive']} · mati {out['dead']} · ragu {out['unknown']}")
    finally:
        await otp.__aexit__()
        await store.close()
    return 0


async def cmd_metrics(cfg: Settings) -> int:
    store = build_store(cfg)
    await store.open()
    try:
        m = await store.metrics()
    finally:
        await store.close()
    print("statistik:")
    print(f"  akun tersimpan : {m['accounts']}")
    print(f"  job total      : {m['jobs_total']} (24j: {m['jobs_window']})")
    print(f"  sukses/gagal   : {m['success']}/{m['failed']}  rate {m['success_rate']*100:.0f}%")
    print(f"  OTP timeout    : {m['otp_timeouts']}")
    print(f"  biaya total    : {format_rupiah(int(m['spent_total']))}")
    print(f"  biaya/sukses   : {format_rupiah(int(m['cost_per_success']))}")
    print(f"  per mode       : {m['by_mode']}")
    print(f"  per status     : {m['by_status']}")
    return 0


async def cmd_export(cfg: Settings, out: str | None) -> int:
    store = build_store(cfg)
    await store.open()
    try:
        path = out or os.path.join(cfg.export_dir, f"accounts-{time.strftime('%Y%m%d-%H%M%S')}.csv")
        count = await store.export_csv(path)
    finally:
        await store.close()
    print(f"{count} akun diekspor ke {path}")
    return 0


async def cmd_doctor(cfg: Settings) -> int:
    print("konfigurasi:")
    print(f"  db          : {cfg.db_path}")
    print(f"  store code  : {cfg.store_code}")
    print(f"  concurrency : {cfg.concurrency}")
    print(f"  price cap   : Rp{cfg.price_cap:,}")
    print(f"  proxy       : {cfg.proxy_mode} ({len(cfg.proxies)} entri)")
    print(f"  telegram    : {'aktif' if cfg.telegram_token else 'nonaktif'}")
    print(f"  identitas   : {cfg.identity_mode} (gender {cfg.name_gender})")
    print(f"  alamat      : {cfg.address_mode}" + (f" '{cfg.address_keyword}' via {cfg.geocoder}" if cfg.address_mode == 'keyword' else ""))
    print(f"  token ttl   : {cfg.token_ttl_days:g} hari · auto_refresh {cfg.auto_refresh} · auto_health {cfg.auto_health}")
    print(f"  enkripsi    : {'aktif' if cfg.encrypt_tokens and cfg.encrypt_key else 'nonaktif'}")
    async with Claudexis(cfg.claudexis_key) as otp:
        try:
            bal = await otp.balance()
            print(f"saldo       : Rp{bal:,}")
            offer = await otp.cheapest_offer(cfg.service_id, cfg.price_cap)
            print(f"nomor termurah: Rp{int(offer.get('final_price') or 0):,} (id {offer.get('id')})")
        except Exception as exc:
            print(f"Claudexis gagal: {exc}")
            return 1
    store = build_store(cfg)
    await store.open()
    print(f"akun tersimpan: {await store.counts()}")
    await store.close()
    print("ok")
    return 0


def cmd_init() -> int:
    target = Path(DEFAULT_CONFIG)
    if target.exists():
        print(f"config sudah ada: {target}")
        return 0
    example = Path(__file__).resolve().parent / "config.example.yaml"
    target.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"config dibuat: {target}\nisi claudexis_key lalu jalankan lagi.")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    if args.cmd == "init":
        return cmd_init()
    cfg = make_settings(args)

    if args.cmd == "tui":
        from .allofresh.tui import BotTUI

        BotTUI(cfg, with_telegram=args.telegram).run()
        return 0
    if args.cmd == "telegram":
        if not cfg.telegram_token:
            sys.exit("telegram_token kosong")
        asyncio.run(run_telegram(cfg))
        return 0

    async def dispatch() -> int:
        if args.cmd == "register":
            return await run_headless(cfg, register=args.count, phones=[], codes=[], confirm=args.yes)
        if args.cmd == "login":
            return await run_headless(cfg, register=None, phones=args.phones, codes=args.code)
        if args.cmd == "balance":
            return await cmd_balance(cfg)
        if args.cmd == "accounts":
            return await cmd_accounts(cfg)
        if args.cmd == "catalog":
            return await cmd_catalog(cfg, args)
        if args.cmd == "address":
            return await cmd_address(cfg, args.keyword)
        if args.cmd == "refresh":
            return await cmd_refresh(cfg, args.phones)
        if args.cmd == "health":
            return await cmd_health(cfg, args.phones)
        if args.cmd == "metrics":
            return await cmd_metrics(cfg)
        if args.cmd == "import-legacy":
            return await cmd_import(cfg, args.folder)
        if args.cmd == "export":
            return await cmd_export(cfg, args.out)
        if args.cmd == "doctor":
            return await cmd_doctor(cfg)
        return 1

    try:
        return asyncio.run(dispatch())
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"error: {exc}")
        return 1


async def run_telegram(cfg: Settings) -> None:
    from .allofresh.telegram import TelegramService

    store, otp, runner = await open_app(cfg, reconcile=True)
    service = TelegramService(cfg, runner)
    try:
        await service.start()
        print("bot Telegram berjalan (Ctrl+C berhenti)")
        while True:
            await asyncio.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        await service.stop()
        await runner.stop()
        await otp.__aexit__()
        await store.close()


if __name__ == "__main__":
    raise SystemExit(main())
