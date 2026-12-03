#!/usr/bin/env bash
# systemd の OnFailure から呼ばれ、失敗したユニット名と直近のログを Discord の Webhook に送る。
#   notify.sh <unit名>
# ELF_ALERT_WEBHOOK_URL が未設定なら何もしない。
set -euo pipefail

UNIT="${1:?unit name}"
if [[ -z "${ELF_ALERT_WEBHOOK_URL:-}" ]]; then
  echo "ELF_ALERT_WEBHOOK_URL が未設定のため通知しない"
  exit 0
fi

LOGS="$(journalctl -u "$UNIT" -n 15 --no-pager -o cat 2>/dev/null | tail -c 1500 || true)"
BODY="$(python3 - "$UNIT" "$(hostname)" "$LOGS" <<'PY'
import json, sys
unit, host, logs = sys.argv[1], sys.argv[2], sys.argv[3]
msg = f"**elf-elysia: {unit} が失敗した**（{host}）\n```\n{logs}\n```"
print(json.dumps({"content": msg[:1990]}))
PY
)"
curl -fsS -m 15 -H "Content-Type: application/json" -d "$BODY" "$ELF_ALERT_WEBHOOK_URL" >/dev/null
echo "通知した: $UNIT"
