#!/usr/bin/env bash
# All-in-one setup for the AlloFresh bot on Ubuntu.
# Installs Python, builds the venv, writes config.yaml, and runs the Telegram
# bot as a systemd service that restarts on boot/crash.
#
# Usage (from the cloned repo root):
#   sudo bash deploy/setup.sh
#
# Secrets: set these env vars before running to fill config.yaml automatically,
# otherwise the script creates config.yaml from the example and stops so you can
# edit it, then re-run:
#   CLAUDEXIS_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_ADMINS (comma-separated ids)
set -euo pipefail

SERVICE="allofresh-bot"
# Repo root = parent of this script's directory.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/.." && pwd)"
RUN_USER="${SUDO_USER:-$(id -un)}"
VENV="$REPO/bot/.venv"
PY="$VENV/bin/python"
CONFIG="$REPO/bot/config.yaml"
EXAMPLE="$REPO/bot/config.example.yaml"

if [ "$(id -u)" -ne 0 ]; then
  echo "Jalankan dengan sudo: sudo bash deploy/setup.sh" >&2
  exit 1
fi

run_as() { sudo -u "$RUN_USER" "$@"; }

echo "==> Repo   : $REPO"
echo "==> User   : $RUN_USER"

echo "==> Install paket sistem"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 python3-venv python3-pip git

# Require Python >= 3.10 (bot uses X | None typing).
PYVER="$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])')"
case "$PYVER" in
  3.1[0-9]|3.[2-9]*) : ;;
  *) echo "Butuh Python >= 3.10, terpasang $PYVER" >&2; exit 1 ;;
esac

echo "==> Buat virtualenv + dependency"
run_as python3 -m venv "$VENV"
run_as "$PY" -m pip install -q --upgrade pip
run_as "$PY" -m pip install -q -r "$REPO/bot/requirements.txt"

echo "==> Konfigurasi"
if [ ! -f "$CONFIG" ]; then
  run_as cp "$EXAMPLE" "$CONFIG"
  echo "    config.yaml dibuat dari contoh"
fi
# Inject secrets from env when provided (idempotent, only touches these lines).
if [ -n "${CLAUDEXIS_API_KEY:-}" ]; then
  run_as sed -i "s|^claudexis_key:.*|claudexis_key: \"$CLAUDEXIS_API_KEY\"|" "$CONFIG"
fi
if [ -n "${TELEGRAM_BOT_TOKEN:-}" ]; then
  run_as sed -i "s|^telegram_token:.*|telegram_token: \"$TELEGRAM_BOT_TOKEN\"|" "$CONFIG"
fi
if [ -n "${TELEGRAM_ADMINS:-}" ]; then
  run_as sed -i "s|^telegram_admins:.*|telegram_admins: [$TELEGRAM_ADMINS]|" "$CONFIG"
fi

# Verify the service can actually start: claudexis_key + telegram_token must be set.
missing=0
grep -q '^claudexis_key: *"GANTI_API_KEY"' "$CONFIG" && missing=1
grep -Eq '^claudexis_key: *""' "$CONFIG" && missing=1
grep -Eq '^telegram_token: *""' "$CONFIG" && missing=1
if [ "$missing" -ne 0 ]; then
  echo
  echo "!! Isi dulu claudexis_key dan telegram_token di:"
  echo "   $CONFIG"
  echo "   (atau set env CLAUDEXIS_API_KEY & TELEGRAM_BOT_TOKEN lalu jalankan ulang)"
  echo "   Lalu: sudo bash deploy/setup.sh"
  exit 1
fi
if grep -Eq '^telegram_admins: *\[\]' "$CONFIG"; then
  echo "    PERINGATAN: telegram_admins kosong — semua pengguna Telegram bisa memakai bot."
fi

echo "==> Pasang service systemd: $SERVICE"
cat > "/etc/systemd/system/$SERVICE.service" <<UNIT
[Unit]
Description=AlloFresh Telegram bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$REPO
ExecStart=$PY -m bot telegram
Restart=always
RestartSec=5
# Biarkan bot menulis ke bot/data; sisanya read-only.
NoNewPrivileges=true
ProtectSystem=full

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable "$SERVICE"
systemctl restart "$SERVICE"

sleep 2
echo
systemctl --no-pager --full status "$SERVICE" | head -12 || true
echo
echo "==> Selesai. Bot Telegram berjalan sebagai service '$SERVICE'."
echo "    Log   : journalctl -u $SERVICE -f"
echo "    Stop  : sudo systemctl stop $SERVICE"
echo "    Start : sudo systemctl start $SERVICE"
echo "    TUI   : $PY -m bot tui   (jalankan manual lewat SSH)"
