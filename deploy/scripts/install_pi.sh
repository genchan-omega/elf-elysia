#!/usr/bin/env bash
# ラズパイに elf-elysia を systemd のサービスとして入れる（oniya-bot の install_pi.sh と同じ形）。
# git clone したリポジトリのフォルダで、ふだん使うユーザーから sudo で実行する:
#   cd ~/elf-elysia && sudo ./deploy/scripts/install_pi.sh
# 何度実行してもよい（ユニットを書き直して再読み込みするだけ）。
set -euo pipefail

if [[ "$(id -u)" -ne 0 || -z "${SUDO_USER:-}" ]]; then
  echo "ふだん使うユーザーから sudo で実行する: sudo ./deploy/scripts/install_pi.sh" >&2
  exit 1
fi
arch="$(uname -m)"
if [[ "$arch" != "aarch64" ]]; then
  echo "このOSは $arch。google-antigravity は 64bit（aarch64）の OS が必要" >&2
  exit 1
fi
APP_USER="$SUDO_USER"
APP_HOME="$(getent passwd "$APP_USER" | cut -d: -f6)"
APP_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
as_user() { sudo -u "$APP_USER" env HOME="$APP_HOME" PATH="$APP_HOME/.local/bin:$PATH" "$@"; }

echo "== ユーザー: $APP_USER / フォルダ: $APP_DIR =="
if [[ "$(stat -c %U "$APP_DIR")" != "$APP_USER" ]]; then
  echo "$APP_DIR の持ち主が $APP_USER ではない（/update で更新できなくなるため止める）" >&2
  exit 1
fi
mem_mb=$(( $(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1024 ))
if (( mem_mb < 1500 )); then
  echo "メモリ ${mem_mb}MB。.env の ELF_MAX_AGENTS は 1 のままにする"
fi

echo "== パッケージ（音声の再生に ffmpeg を使う） =="
if ! command -v ffmpeg >/dev/null; then
  apt-get update && apt-get install -y --no-install-recommends ffmpeg
fi

echo "== uv =="
if ! as_user bash -c 'command -v uv' >/dev/null; then
  as_user bash -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'
fi
UV="$(as_user bash -c 'command -v uv')"
echo "uv: $UV"

echo "== 依存関係（初回は Python のダウンロードを含めて数分かかる） =="
as_user bash -c "cd '$APP_DIR' && '$UV' sync --frozen --no-dev"

echo "== .env =="
if [[ ! -f "$APP_DIR/.env" ]]; then
  install -m 600 -o "$APP_USER" -g "$(id -gn "$APP_USER")" "$APP_DIR/.env.example" "$APP_DIR/.env"
  echo "$APP_DIR/.env を作った。ELF_DISCORD_TOKEN などを入れる"
fi
chmod 600 "$APP_DIR/.env"
chmod 0755 "$APP_DIR/deploy/scripts/notify.sh"

echo "== systemd =="
for unit in elf-bot.service elf-notify@.service; do
  sed -e "s|@USER@|$APP_USER|g" -e "s|@HOME@|$APP_HOME|g" -e "s|@DIR@|$APP_DIR|g" -e "s|@UV@|$UV|g" \
    "$APP_DIR/deploy/systemd/pi/$unit" > "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable elf-bot.service

if grep -qE '^ELF_DISCORD_TOKEN=.+' "$APP_DIR/.env" && grep -qE '^(GEMINI|MODEL)_API_KEY=.+' "$APP_DIR/.env"; then
  systemctl restart elf-bot.service
  echo "起動した。ログ: journalctl -u elf-bot -f"
else
  echo ".env に ELF_DISCORD_TOKEN と、使う API のキー（MODEL_API_KEY か GEMINI_API_KEY）を入れてから: sudo systemctl start elf-bot"
fi
