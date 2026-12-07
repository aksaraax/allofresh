"""Telegram bot interface (aiogram v3)."""
from __future__ import annotations

import asyncio
import html
import os
import time
from functools import wraps

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from .catalog import format_products, format_rupiah
from .config import Settings
from .runner import Runner, normalize_phone

LEVEL_ICON = {"info": "·", "warn": "!", "error": "✗", "success": "✓", "code": "→"}


CATALOG_LIMIT = 30


class Forms(StatesGroup):
    register_count = State()
    login_phone = State()
    code = State()
    catalog_keyword = State()


def menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Mulai registrasi", callback_data="act:register"),
                InlineKeyboardButton(text="Login", callback_data="act:login"),
            ],
            [
                InlineKeyboardButton(text="Status", callback_data="act:status"),
                InlineKeyboardButton(text="Saldo", callback_data="act:balance"),
            ],
            [
                InlineKeyboardButton(text="Terlaris", callback_data="act:catalog"),
                InlineKeyboardButton(text="Cari produk", callback_data="act:search"),
                InlineKeyboardButton(text="Metrics", callback_data="act:metrics"),
            ],
            [
                InlineKeyboardButton(text="Health", callback_data="act:health"),
                InlineKeyboardButton(text="Pause", callback_data="act:pause"),
                InlineKeyboardButton(text="Stop", callback_data="act:stop"),
                InlineKeyboardButton(text="Ekspor", callback_data="act:export"),
            ],
        ]
    )


class TelegramService:
    def __init__(self, cfg: Settings, runner: Runner):
        self.cfg = cfg
        self.runner = runner
        self.bot = Bot(cfg.telegram_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        self.dp = Dispatcher()
        self.router = Router()
        self.dp.include_router(self.router)
        self.task: asyncio.Task | None = None
        self.reporter: asyncio.Task | None = None
        self._balance = 0
        self._balance_at = 0.0
        self._install()

    async def start(self) -> None:
        await self.bot.get_me()
        self.task = asyncio.create_task(self.dp.start_polling(self.bot, service=self))

    async def stop(self) -> None:
        if self.reporter:
            self.reporter.cancel()
            await asyncio.gather(self.reporter, return_exceptions=True)
            self.reporter = None
        try:
            await self.dp.stop_polling()
        except Exception:
            pass
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        await self.bot.session.close()

    # -- helpers -----------------------------------------------------------
    async def fresh_balance(self, force: bool = False) -> int:
        if force or time.time() - self._balance_at > 15:
            try:
                self._balance = await self.runner.balance()
            except Exception:
                pass
            self._balance_at = time.time()
        return self._balance

    def allowed(self, user_id: int) -> bool:
        return not self.cfg.telegram_admins or user_id in self.cfg.telegram_admins

    async def guard(self, target: Message | CallbackQuery) -> bool:
        user = target.from_user
        if user and self.allowed(user.id):
            return True
        if isinstance(target, Message):
            await target.answer(
                f"Akses ditolak. ID kamu <code>{user.id if user else '?'}</code> — tambahkan ke telegram_admins."
            )
        else:
            await target.answer("Akses ditolak", show_alert=True)
        return False

    def admin(self, fn):
        @wraps(fn)
        async def wrapper(event, *args, **kwargs):
            if not await self.guard(event):
                return
            return await fn(event, *args, **kwargs)

        return wrapper

    async def send_catalog(self, target: Message, keyword: str | None) -> None:
        await target.answer("Mengambil katalog…")
        try:
            products, total = await self.runner.browse_catalog(keyword=keyword, limit=CATALOG_LIMIT)
        except Exception as exc:
            await target.answer(f"Gagal: <code>{html.escape(str(exc))}</code>")
            return
        head = f"<b>{total} produk</b>" + (f" · '{html.escape(keyword)}'" if keyword else " (terlaris)")
        body = html.escape(format_products(products, limit=CATALOG_LIMIT))
        await target.answer(f"{head}\n<pre>{body}</pre>", reply_markup=menu())

    async def status_text(self) -> str:
        s = self.runner.stats()
        c = s["counts"]
        bal = await self.fresh_balance()
        lines = [
            "<b>Status bot</b>",
            f"{'PAUSE' if s['paused'] else 'AKTIF'} · saldo <b>Rp{bal:,}</b>",
            f"aktif {c.get('running', 0)} · antre {c.get('queued', 0)} · sukses {s['success']} · gagal {s['failed']}",
            f"biaya Rp{s['spent']:,}",
        ]
        if s["waiting_code"]:
            lines.append(f"butuh kode manual: {s['waiting_code']} job — pakai <code>/code 123456</code>")
        jobs = [j for j in self.runner.recent_jobs(12) if j.active or j.status != "queued"]
        if jobs:
            lines.append("")
            for job in jobs[:10]:
                icon = {"success": "✓", "failed": "✗", "cancelled": "•"}.get(job.status, "…")
                phone = job.phone or "-"
                lines.append(f"{icon} <code>#{job.id}</code> {phone} — {html.escape(job.step)}")
        return "\n".join(lines)

    async def kick_reporter(self, chat_id: int) -> None:
        if self.reporter and not self.reporter.done():
            return

        async def loop() -> None:
            msg = await self.bot.send_message(chat_id, "Memantau antrean…")
            try:
                while self.runner.busy or self.runner.waiting_jobs():
                    await asyncio.sleep(4)
                    try:
                        await msg.edit_text(await self.status_text(), reply_markup=menu())
                    except Exception:
                        pass
                try:
                    await msg.edit_text("Selesai.\n\n" + await self.status_text(), reply_markup=menu())
                except Exception:
                    pass
            finally:
                self.reporter = None

        self.reporter = asyncio.create_task(loop())

    # -- handlers ----------------------------------------------------------
    def _install(self) -> None:
        r = self.router

        @r.message(CommandStart())
        @self.admin
        async def start(msg: Message) -> None:
            await msg.answer(
                "<b>AlloFresh Bot</b>\n"
                "Registrasi otomatis tanpa batas device, OTP termurah, dan login akun tersimpan.\n\n"
                f"Saldo: <b>Rp{await self.fresh_balance(force=True):,}</b>",
                reply_markup=menu(),
            )

        @r.message(Command("status"))
        @self.admin
        async def status(msg: Message) -> None:
            await msg.answer(await self.status_text(), reply_markup=menu())

        @r.message(Command("register"))
        @self.admin
        async def register(msg: Message, state: FSMContext) -> None:
            bal = await self.fresh_balance()
            await state.set_state(Forms.register_count)
            await msg.answer(f"Berapa akun? (saldo Rp{bal:,})\nKirim angka, atau /batal.")

        @r.message(Command("login"))
        @self.admin
        async def login(msg: Message, state: FSMContext) -> None:
            await state.set_state(Forms.login_phone)
            await msg.answer("Kirim nomor akun yang tersimpan (boleh beberapa, pisah koma).")

        @r.message(Command("code"))
        @self.admin
        async def code(msg: Message) -> None:
            parts = (msg.text or "").split()[1:]
            if not parts:
                waiting = self.runner.waiting_jobs()
                if not waiting:
                    await msg.answer("Tidak ada job menunggu kode.")
                else:
                    detail = "\n".join(f"#{j.id} {j.phone}" for j in waiting)
                    await msg.answer(f"Job menunggu kode:\n{detail}\n\nKirim <code>/code 123456</code> atau <code>/code JOB 123456</code>.")
                return
            job_id = None
            if len(parts) >= 2 and parts[0].lstrip("#").isdigit():
                job_id = int(parts[0].lstrip("#"))
                value = parts[1]
            else:
                value = parts[0]
            job = self.runner.supply_code(value, job_id)
            await msg.answer(f"Kode dikirim ke #{job.id}." if job else "Tidak ada job yang menunggu kode itu.")

        @r.message(Command("pause"))
        @self.admin
        async def pause(msg: Message) -> None:
            self.runner.pause()
            await msg.answer("Antrean dipause.", reply_markup=menu())

        @r.message(Command("resume"))
        @self.admin
        async def resume(msg: Message) -> None:
            self.runner.resume()
            await msg.answer("Antrean dilanjutkan.", reply_markup=menu())

        @r.message(Command("stop"))
        @self.admin
        async def stop(msg: Message) -> None:
            await self.runner.stop()
            await msg.answer("Semua job dihentikan.", reply_markup=menu())

        @r.message(Command("balance"))
        @self.admin
        async def balance(msg: Message) -> None:
            bal = await self.fresh_balance(force=True)
            await msg.answer(f"Saldo Claudexis: <b>Rp{bal:,}</b>")

        @r.message(Command("accounts"))
        @self.admin
        async def accounts(msg: Message) -> None:
            store = self.runner.store
            rows = await store.all_accounts()
            if not rows:
                await msg.answer("Belum ada akun.")
                return
            lines = [f"<b>{len(rows)} akun</b>"]
            for row in rows[:15]:
                lines.append(f"<code>{row['phone']}</code> id={row['customer_id']} status={row['status']}")
            await msg.answer("\n".join(lines))

        @r.message(Command("export"))
        @self.admin
        async def export(msg: Message) -> None:
            path = os.path.join(self.cfg.export_dir, f"accounts-{time.strftime('%Y%m%d-%H%M%S')}.csv")
            count = await self.runner.store.export_csv(path)
            await msg.answer_document(FSInputFile(path), caption=f"{count} akun")

        @r.message(Command("catalog"))
        @self.admin
        async def catalog(msg: Message, state: FSMContext) -> None:
            keyword = " ".join((msg.text or "").split()[1:]).strip() or None
            if keyword:
                await self.send_catalog(msg, keyword)
            else:
                await state.set_state(Forms.catalog_keyword)
                await msg.answer("Kirim kata kunci produk (mis. indomie), atau /batal.")

        @r.message(Forms.catalog_keyword)
        @self.admin
        async def got_catalog_keyword(msg: Message, state: FSMContext) -> None:
            keyword = (msg.text or "").strip() or None
            await state.clear()
            await self.send_catalog(msg, keyword)

        @r.message(Command("address"))
        @self.admin
        async def address(msg: Message) -> None:
            keyword = " ".join((msg.text or "").split()[1:]).strip() or None
            await msg.answer("Mencari alamat…")
            try:
                preview = await self.runner.address_preview(keyword)
            except Exception as exc:
                await msg.answer(f"Gagal: <code>{html.escape(str(exc))}</code>")
                return
            if not preview:
                await msg.answer("Alamat tidak ditemukan (cek address_keyword / geocoder).")
                return
            await msg.answer(
                f"<b>Alamat</b>\n{html.escape(preview['display_name'])}\n"
                f"kota {html.escape(preview['city'])} · kec {html.escape(preview['district'])} · pos {preview['postcode']}\n"
                f"toko terpilih: <code>{preview['store_code']}</code>"
            )

        @r.message(Command("refresh"))
        @self.admin
        async def refresh(msg: Message) -> None:
            phones = [p for p in (msg.text or "").split()[1:]]
            await msg.answer("Memperpanjang token…")
            if phones:
                ok = 0
                for phone in phones:
                    if await self.runner.refresh_account(normalize_phone(phone)):
                        ok += 1
                await msg.answer(f"{ok}/{len(phones)} token diperpanjang.")
            else:
                done = await self.runner.refresh_expiring()
                await msg.answer(f"{done} token diperpanjang.")

        @r.message(Command("health"))
        @self.admin
        async def health(msg: Message) -> None:
            await msg.answer("Mengecek akun…")
            out = await self.runner.check_all()
            await msg.answer(f"Hidup {out['alive']} · mati {out['dead']} · ragu {out['unknown']}")

        @r.message(Command("metrics"))
        @self.admin
        async def metrics(msg: Message) -> None:
            m = await self.runner.store.metrics()
            await msg.answer(
                "<b>Statistik</b>\n"
                f"akun {m['accounts']} · job {m['jobs_total']} (24j {m['jobs_window']})\n"
                f"sukses {m['success']} · gagal {m['failed']} · rate {m['success_rate']*100:.0f}%\n"
                f"OTP timeout {m['otp_timeouts']}\n"
                f"biaya total {format_rupiah(int(m['spent_total']))} · per sukses {format_rupiah(int(m['cost_per_success']))}"
            )

        @r.message(Command("settings"))
        @self.admin
        async def settings(msg: Message) -> None:
            cfg = self.cfg
            await msg.answer(
                "<b>Konfigurasi</b>\n"
                f"store <code>{cfg.store_code}</code> · concurrency {cfg.concurrency} · attempt {cfg.max_attempts}\n"
                f"price cap Rp{cfg.price_cap:,} · proxy {cfg.proxy_mode} ({len(cfg.proxies)})\n"
                f"OTP timeout {cfg.otp_timeout:.0f}s · cooldown {cfg.rate_cooldown:.0f}s"
            )

        @r.message(Command("batal"))
        @self.admin
        async def cancel(msg: Message, state: FSMContext) -> None:
            await state.clear()
            await msg.answer("Dibatalkan.", reply_markup=menu())

        @r.message(Forms.register_count)
        @self.admin
        async def got_count(msg: Message, state: FSMContext) -> None:
            try:
                count = int((msg.text or "").strip())
            except ValueError:
                await msg.answer("Kirim angka.")
                return
            if count < 1:
                await msg.answer("Minimal 1.")
                return
            await state.clear()
            bal = await self.fresh_balance()
            try:
                offer = await self.runner._offer_cheapest(refresh=True)
                price = int(offer.get("final_price") or 0)
            except Exception:
                price = self.cfg.price_cap
            ids = self.runner.enqueue_register(count)
            text = f"{len(ids)} job registrasi ditambahkan (~Rp{price * count:,})."
            if bal < price * count:
                text += f" Saldo Rp{bal:,} mungkin tidak cukup."
            await msg.answer(text, reply_markup=menu())
            await self.kick_reporter(msg.chat.id)

        @r.message(Forms.login_phone)
        @self.admin
        async def got_login(msg: Message, state: FSMContext) -> None:
            phones = [p.strip() for p in (msg.text or "").replace(";", ",").split(",") if p.strip()]
            if not phones:
                await msg.answer("Nomor kosong.")
                return
            await state.clear()
            ids = self.runner.enqueue_login(phones)
            await msg.answer(f"{len(ids)} job login ditambahkan.", reply_markup=menu())
            await self.kick_reporter(msg.chat.id)

        @r.callback_query(F.data.startswith("act:"))
        @self.admin
        async def callback(query: CallbackQuery, state: FSMContext) -> None:
            action = (query.data or "").split(":", 1)[1]
            target = query.message
            if target is None:
                await query.answer("Pesan tidak tersedia, kirim /start", show_alert=True)
                return
            await query.answer()
            if action == "status":
                await target.answer(await self.status_text(), reply_markup=menu())
            elif action == "register":
                await state.set_state(Forms.register_count)
                await target.answer(f"Berapa akun? (saldo Rp{await self.fresh_balance():,})")
            elif action == "login":
                await state.set_state(Forms.login_phone)
                await target.answer("Kirim nomor akun (boleh beberapa, pisah koma).")
            elif action == "pause":
                if self.runner.paused:
                    self.runner.resume()
                    await target.answer("Antrean dilanjutkan.")
                else:
                    self.runner.pause()
                    await target.answer("Antrean dipause.")
            elif action == "stop":
                await self.runner.stop()
                await target.answer("Semua job dihentikan.")
            elif action == "balance":
                await target.answer(f"Saldo: <b>Rp{await self.fresh_balance(force=True):,}</b>")
            elif action == "export":
                await export(target)
            elif action == "catalog":
                await self.send_catalog(target, None)
            elif action == "search":
                await state.set_state(Forms.catalog_keyword)
                await target.answer("Kirim kata kunci produk (mis. indomie), atau /batal.")
            elif action == "metrics":
                await metrics(target)
            elif action == "health":
                await target.answer("Mengecek akun…")
                out = await self.runner.check_all()
                await target.answer(f"Hidup {out['alive']} · mati {out['dead']} · ragu {out['unknown']}")

        @r.message()
        @self.admin
        async def fallback(msg: Message) -> None:
            await msg.answer(
                "Perintah: /start /status /register /login /code /pause /resume /stop "
                "/balance /accounts /catalog /address /refresh /health /metrics /export /settings"
            )
