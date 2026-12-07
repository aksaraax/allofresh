# Deploy ke VPS Ubuntu

Satu perintah untuk menjalankan bot Telegram sebagai service systemd (auto-restart,
auto-start saat boot).

```bash
git clone https://github.com/aksaraax/allofresh.git
cd allofresh

# Opsi A: isi secret lewat env (langsung jalan tanpa edit file)
sudo CLAUDEXIS_API_KEY="xxx" TELEGRAM_BOT_TOKEN="123:abc" TELEGRAM_ADMINS="111,222" \
  bash deploy/setup.sh

# Opsi B: tanpa env — script bikin bot/config.yaml dari contoh lalu berhenti;
# edit config.yaml (isi claudexis_key & telegram_token), lalu jalankan ulang:
sudo bash deploy/setup.sh
```

Script melakukan: install Python/venv/git, buat `bot/.venv` + dependency, tulis
`bot/config.yaml`, pasang & start service `allofresh-bot`.

## Operasi

```bash
journalctl -u allofresh-bot -f        # log realtime
sudo systemctl restart allofresh-bot  # restart (mis. setelah edit config)
sudo systemctl stop allofresh-bot
sudo systemctl status allofresh-bot
```

Bot dikontrol dari Telegram: `/start`, `/register`, `/catalog`, `/address`, dll.

TUI (opsional, interaktif lewat SSH):

```bash
bot/.venv/bin/python -m bot tui
```

## Update ke versi baru

```bash
cd allofresh && git pull
bot/.venv/bin/python -m pip install -r bot/requirements.txt
sudo systemctl restart allofresh-bot
```

Catatan: `bot/config.yaml` dan `bot/data/` tidak di-commit (berisi token akun).
Backup `bot/data/bot.sqlite3` secara berkala.
