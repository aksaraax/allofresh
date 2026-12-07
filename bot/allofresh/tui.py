"""Textual TUI for the AlloFresh bot.

Tabbed layout: Antrean (jobs), Akun (stored accounts + health), Katalog
(product prices at the resolved store), Log. Actions are on the footer keys
and in-tab buttons, so nothing is hidden behind a single cryptic letter.
"""
from __future__ import annotations

import os
import time
from typing import ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
)

from .catalog import format_rupiah
from .claudexis import Claudexis
from .config import Settings
from .runner import Job, Runner
from .store import Store, make_cipher

STATUS_TEXT = {
    "queued": "menunggu",
    "running": "jalan",
    "success": "sukses",
    "failed": "gagal",
    "cancelled": "batal",
}
STATUS_STYLE = {
    "queued": "dim",
    "running": "cyan",
    "success": "green",
    "failed": "red",
    "cancelled": "yellow",
}
HEALTH_STYLE = {"alive": "green", "dead": "red", "unknown": "yellow"}
LEVEL_STYLE = {
    "info": "white",
    "warn": "yellow",
    "error": "red",
    "success": "green",
    "code": "magenta",
}


class BaseModal(ModalScreen):
    DEFAULT_CSS = """
    BaseModal { align: center middle; }
    BaseModal > Vertical {
        width: 62; height: auto; padding: 1 2; border: round $accent; background: $panel;
    }
    BaseModal .title { text-style: bold; margin-bottom: 1; }
    BaseModal Input { margin-bottom: 1; }
    BaseModal .buttons { height: auto; align-horizontal: right; }
    BaseModal Button { margin-left: 1; }
    """

    def compose(self) -> ComposeResult:
        raise NotImplementedError


class RegisterModal(BaseModal):
    def __init__(self, price_cap: int):
        super().__init__()
        self.price_cap = price_cap

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Registrasi akun baru", classes="title")
            yield Label("Jumlah akun")
            yield Input(value="1", id="count", type="integer")
            yield Label("Harga maksimum per nomor (Rp)")
            yield Input(value=str(self.price_cap), id="cap", type="integer")
            with Horizontal(classes="buttons"):
                yield Button("Batal", id="cancel")
                yield Button("Mulai", id="ok", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.dismiss(None)
            return
        try:
            count = int(self.query_one("#count", Input).value)
            cap = int(self.query_one("#cap", Input).value)
        except ValueError:
            self.notify("angka tidak valid", severity="error")
            return
        if count < 1 or cap < 1:
            self.notify("jumlah & harga minimal 1", severity="error")
            return
        self.dismiss({"count": count, "cap": cap})

    def on_input_submitted(self) -> None:
        self.query_one("#ok", Button).press()


class LoginModal(BaseModal):
    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Login akun tersimpan", classes="title")
            yield Label("Nomor (pisahkan dengan koma untuk beberapa nomor)")
            yield Input(placeholder="+62812xxxxxxx", id="phones")
            with Horizontal(classes="buttons"):
                yield Button("Batal", id="cancel")
                yield Button("Login", id="ok", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.dismiss(None)
            return
        raw = self.query_one("#phones", Input).value
        phones = [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]
        if not phones:
            self.notify("nomor kosong", severity="error")
            return
        self.dismiss(phones)

    def on_input_submitted(self) -> None:
        self.query_one("#ok", Button).press()


class CodeModal(BaseModal):
    def __init__(self, jobs: list[Job]):
        super().__init__()
        self.jobs = jobs

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Kode OTP manual", classes="title")
            yield Label("Job menunggu kode: " + ", ".join(f"#{j.id} {j.phone}" for j in self.jobs))
            yield Input(placeholder="job id (opsional)", id="job")
            yield Input(placeholder="6 digit kode", id="code")
            with Horizontal(classes="buttons"):
                yield Button("Batal", id="cancel")
                yield Button("Kirim", id="ok", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.dismiss(None)
            return
        code = self.query_one("#code", Input).value.strip()
        if not code:
            self.notify("kode kosong", severity="error")
            return
        raw_job = self.query_one("#job", Input).value.strip().lstrip("#")
        job_id = int(raw_job) if raw_job.isdigit() else None
        self.dismiss({"job": job_id, "code": code})

    def on_input_submitted(self) -> None:
        self.query_one("#ok", Button).press()


class BotTUI(App):
    CSS = """
    Screen { layout: vertical; }
    #stats { height: 3; padding: 1 1; background: $panel; color: $text; }
    TabbedContent { height: 1fr; }
    DataTable { height: 1fr; }
    #catbar { height: auto; padding: 0 1; }
    #catkw { width: 1fr; }
    #log { height: 1fr; }
    """

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("r", "register", "Registrasi"),
        Binding("l", "login", "Login"),
        Binding("c", "code", "Kode"),
        Binding("p", "pause", "Pause"),
        Binding("s", "stop", "Stop"),
        Binding("e", "export", "Ekspor"),
        Binding("f", "refresh_tokens", "Refresh"),
        Binding("h", "health", "Health"),
        Binding("b", "balance", "Saldo"),
        Binding("q", "quit", "Keluar"),
    ]

    def __init__(self, cfg: Settings, with_telegram: bool = False):
        super().__init__()
        self.cfg = cfg
        self.with_telegram = with_telegram
        self.runner: Runner | None = None
        self.store: Store | None = None
        self.otp: Claudexis | None = None
        self.telegram = None
        self.balance_value = 0
        self._job_cols: list = []
        self._acct_cols: list = []
        self._cat_cols: list = []

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static("memuat…", id="stats")
        with TabbedContent(initial="tab-queue"):
            with TabPane("Antrean", id="tab-queue"):
                yield DataTable(id="jobs", zebra_stripes=True, cursor_type="row")
            with TabPane("Akun", id="tab-accounts"):
                yield DataTable(id="accounts", zebra_stripes=True, cursor_type="row")
            with TabPane("Katalog", id="tab-catalog"):
                with Horizontal(id="catbar"):
                    yield Input(placeholder="cari produk (kosong = terlaris)", id="catkw")
                    yield Button("Cari", id="catsearch", variant="primary")
                yield DataTable(id="catalog", zebra_stripes=True, cursor_type="row")
            with TabPane("Log", id="tab-log"):
                yield RichLog(id="log", wrap=True, markup=False, highlight=False, max_lines=2000)
        yield Footer()

    async def on_mount(self) -> None:
        self.title = "AlloFresh Bot"
        self.sub_title = self.cfg.store_code
        cipher = make_cipher(self.cfg.encrypt_key) if self.cfg.encrypt_tokens else None
        self.store = Store(self.cfg.db_path, cipher=cipher)
        await self.store.open()
        self.otp = Claudexis(self.cfg.claudexis_key)
        self.runner = Runner(self.cfg, self.store, self.otp)
        self.runner.on_event(self._on_event)

        jobs = self.query_one("#jobs", DataTable)
        self._job_cols = jobs.add_columns("#", "Mode", "Nomor", "Langkah", "Status", "Coba", "Biaya", "Proxy", "Error")
        accts = self.query_one("#accounts", DataTable)
        self._acct_cols = accts.add_columns("Nomor", "ID", "Nama", "Status", "Health", "Dibuat", "Kedaluwarsa")
        cat = self.query_one("#catalog", DataTable)
        self._cat_cols = cat.add_columns("Produk", "Harga", "Normal", "Disc", "Stok")

        self.set_interval(0.5, self._refresh_jobs)
        self.set_interval(4.0, self._refresh_accounts)
        self.set_interval(20.0, self._refresh_balance)
        await self._refresh_balance()
        await self._refresh_accounts()
        # crash recovery + optional background loops
        self.run_worker(self._startup(), exclusive=False)
        self._log("info", "r=registrasi l=login c=kode f=refresh h=health p=pause s=stop e=ekspor")

        if self.with_telegram and self.cfg.telegram_token:
            from .telegram import TelegramService

            self.telegram = TelegramService(self.cfg, self.runner)
            await self.telegram.start()
            self._log("info", "bot Telegram aktif")

    async def _startup(self) -> None:
        if self.runner:
            await self.runner.reconcile()
            self.runner.start_background()

    async def on_unmount(self) -> None:
        if self.telegram:
            await self.telegram.stop()
        if self.runner:
            await self.runner.stop()
        if self.otp:
            await self.otp.__aexit__()
        if self.store:
            await self.store.close()

    # -- events ------------------------------------------------------------
    def _on_event(self, event: dict) -> None:
        self.call_later(self._log, event.get("level", "info"), event.get("text", ""))

    def _log(self, level: str, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        line = Text(f"{stamp} {text}", style=LEVEL_STYLE.get(level, "white"))
        self.query_one("#log", RichLog).write(line)
        if level == "code":
            self.notify(text, title="Butuh kode OTP", severity="warning", timeout=8)

    async def _refresh_balance(self) -> None:
        if self.runner:
            self.balance_value = await self.runner.balance()

    def _refresh_jobs(self) -> None:
        if not self.runner:
            return
        stats = self.runner.stats()
        counts = stats["counts"]
        state = "PAUSE" if stats["paused"] else ("JALAN" if self.runner.busy else "SIAP")
        line = Text()
        line.append(f" {state} ", style="bold black on yellow" if stats["paused"] else "bold black on green")
        line.append(f"  toko {stats['store_code']}", style="bold")
        line.append(f"  saldo Rp{self.balance_value:,}", style="bold")
        line.append(f"  aktif {counts.get('running', 0)}  antre {counts.get('queued', 0)}")
        line.append(f"  sukses {stats['success']}  gagal {stats['failed']}", style="green")
        line.append(f"  biaya Rp{stats['spent']:,}")
        if stats["waiting_code"]:
            line.append(f"  butuh kode {stats['waiting_code']}", style="magenta")
        if stats.get("rate_streak"):
            line.append(f"  rate {stats['rate_streak']}", style="red")
        proxy = stats["proxy"]
        if proxy.get("total"):
            line.append(f"  proxy {proxy.get('ready')}/{proxy.get('total')}")
        self.query_one("#stats", Static).update(line)

        table = self.query_one("#jobs", DataTable)
        existing = {str(k.value) for k in table.rows} if table.rows else set()
        for job in self.runner.recent_jobs(300):
            key = str(job.id)
            status = Text(STATUS_TEXT.get(job.status, job.status), style=STATUS_STYLE.get(job.status, "white"))
            values = [
                job.id,
                "reg" if job.mode == "register" else "login",
                job.phone or "-",
                job.step,
                status,
                job.attempt,
                f"Rp{job.cost:,}",
                (job.proxy or "direct").split("@")[-1],
                (job.error or "")[:50],
            ]
            if key not in existing:
                table.add_row(*values, key=key)
            else:
                for idx, value in enumerate(values):
                    table.update_cell(key, self._job_cols[idx], value)
        if len(table.rows) > 300:
            for key in list(table.rows.keys())[:-300]:
                table.remove_row(key.value)

    async def _refresh_accounts(self) -> None:
        if not self.store:
            return
        table = self.query_one("#accounts", DataTable)
        rows = await self.store.all_accounts()
        table.clear()
        for r in rows[:300]:
            health = r.get("health") or "-"
            created = time.strftime("%m-%d %H:%M", time.localtime(r["created_at"])) if r["created_at"] else "-"
            exp = r.get("token_expires_at")
            exp_txt = time.strftime("%m-%d", time.localtime(exp)) if exp else "-"
            name = " ".join(x for x in (r.get("firstname"), r.get("lastname")) if x) or "-"
            table.add_row(
                r["phone"],
                str(r.get("customer_id") or "-"),
                name,
                Text(r["status"], style=STATUS_STYLE.get(r["status"], "white")),
                Text(health, style=HEALTH_STYLE.get(health, "dim")),
                created,
                exp_txt,
            )

    # -- catalog -----------------------------------------------------------
    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "catsearch":
            self.action_catalog_search()

    def action_catalog_search(self) -> None:
        if not self.runner:
            return
        keyword = self.query_one("#catkw", Input).value.strip() or None
        self.run_worker(self._do_catalog(keyword), exclusive=True)

    async def _do_catalog(self, keyword: str | None) -> None:
        table = self.query_one("#catalog", DataTable)
        table.clear()
        try:
            products, total = await self.runner.browse_catalog(keyword=keyword, limit=40)
        except Exception as exc:
            self._log("error", f"katalog gagal: {exc}")
            return
        self._log("info", f"katalog: {total} produk" + (f" untuk '{keyword}'" if keyword else ""))
        for p in products:
            disc = f"-{p.discount_percent}%" if p.has_discount else ""
            table.add_row(
                p.name[:44],
                Text(format_rupiah(p.final_price), style="green" if p.has_discount else "white"),
                format_rupiah(p.price) if p.has_discount else "",
                Text(disc, style="red"),
                str(p.stock),
            )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "catkw":
            self.action_catalog_search()

    # -- actions -----------------------------------------------------------
    def action_register(self) -> None:
        def done(result: dict | None) -> None:
            if not result or not self.runner:
                return
            self.cfg.price_cap = result["cap"]
            self.runner.s.price_cap = result["cap"]
            self.runner._offer = None
            self.runner.enqueue_register(result["count"])

        self.push_screen(RegisterModal(self.cfg.price_cap), done)

    def action_login(self) -> None:
        def done(phones: list[str] | None) -> None:
            if phones and self.runner:
                self.runner.enqueue_login(phones)

        self.push_screen(LoginModal(), done)

    def action_code(self) -> None:
        if not self.runner:
            return
        waiting = self.runner.waiting_jobs()
        if not waiting:
            self.notify("tidak ada job yang menunggu kode", severity="information")
            return

        def done(result: dict | None) -> None:
            if result and self.runner:
                job = self.runner.supply_code(result["code"], result["job"])
                self.notify(f"kode dikirim ke #{job.id}" if job else "job tidak ditemukan",
                            severity="information" if job else "error")

        self.push_screen(CodeModal(waiting), done)

    def action_pause(self) -> None:
        if not self.runner:
            return
        self.runner.resume() if self.runner.paused else self.runner.pause()

    async def action_stop(self) -> None:
        if self.runner:
            await self.runner.stop()

    async def action_export(self) -> None:
        if not self.store:
            return
        path = os.path.join(self.cfg.export_dir, f"accounts-{time.strftime('%Y%m%d-%H%M%S')}.csv")
        count = await self.store.export_csv(path)
        self._log("success", f"{count} akun diekspor ke {path}")
        self.notify(f"{count} akun diekspor", title="Ekspor", severity="information")

    def action_refresh_tokens(self) -> None:
        if self.runner:
            self.run_worker(self._refresh_tokens_worker(), exclusive=False)

    async def _refresh_tokens_worker(self) -> None:
        done = await self.runner.refresh_expiring()
        self.notify(f"{done} token diperpanjang", title="Refresh")
        await self._refresh_accounts()

    def action_health(self) -> None:
        if self.runner:
            self.run_worker(self._health_worker(), exclusive=False)

    async def _health_worker(self) -> None:
        out = await self.runner.check_all()
        self.notify(f"hidup {out['alive']} · mati {out['dead']} · ragu {out['unknown']}", title="Health")
        await self._refresh_accounts()

    async def action_balance(self) -> None:
        await self._refresh_balance()
        self.notify(f"saldo Rp{self.balance_value:,}", title="Claudexis")

    async def action_quit(self) -> None:
        if self.runner:
            await self.runner.stop()
        self.exit()
