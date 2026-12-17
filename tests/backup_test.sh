#!/usr/bin/env bash
# /api/backup の保存・取得テスト。本番の data/backup.json を壊さないよう、
# 一時ディレクトリを DRONE_LOG_DATA_DIR に指定して別ポートで BFF を起動する。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="$ROOT_DIR/.venv/bin/python"
UVICORN="$ROOT_DIR/.venv/bin/uvicorn"
TMP_DIR="$(mktemp -d)"
PORT="${BACKUP_TEST_PORT:-8011}"
BASE_URL="http://127.0.0.1:$PORT"
SERVER_PID=""

cleanup() {
  if [ -n "$SERVER_PID" ]; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

if [ ! -x "$PYTHON" ] || [ ! -x "$UVICORN" ]; then
  echo "ERROR: .venv が見つかりません。README のセットアップを実行してください。" >&2
  exit 1
fi

export DRONE_LOG_DATA_DIR="$TMP_DIR/data"
cd "$ROOT_DIR"
"$UVICORN" main:app --host 127.0.0.1 --port "$PORT" >"$TMP_DIR/server.log" 2>&1 &
SERVER_PID=$!

for _ in $(seq 1 40); do
  if curl -fsS --max-time 2 "$BASE_URL/api/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done
if ! curl -fsS --max-time 2 "$BASE_URL/api/health" >/dev/null 2>&1; then
  echo "ERROR: テスト用 BFF を起動できませんでした（port $PORT）。" >&2
  cat "$TMP_DIR/server.log" >&2
  exit 1
fi

echo "1) GET ファイル無し → {}"
curl -fsS --max-time 5 "$BASE_URL/api/backup" -o "$TMP_DIR/empty.json"
"$PYTHON" - "$TMP_DIR/empty.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    assert json.load(fh) == {}, "missing file should return {}"
print("   empty OK")
PY

echo "2) POST（PII 含む）→ 200 / 保存ファイルは PII を除去した内容になる"
cat > "$TMP_DIR/payload.json" <<'JSON'
{"drone-log:mock:v1":"{\"pilots\":[{\"pilotId\":\"PLT-0001\",\"name\":\"テスト 太郎\",\"licenseNo\":\"LIC-123\",\"contact\":\"090-0000-0000\"}],\"insurances\":[{\"insuranceId\":\"INSR-0001\",\"company\":\"テスト保険\",\"policyNo\":\"POL-999\"}],\"approvals\":[{\"approvalId\":\"APR-0001\",\"emergencyContact\":\"090-8888-7777\",\"notes\":\"河川敷\"}],\"inspections\":[{\"inspectionId\":\"INS-0001\",\"type\":\"飛行前\",\"inspector\":\"テスト 太郎\"}]}","drone-log:inspector":"テスト 太郎","drone-log:last-pilot":"PLT-0001"}
JSON
curl -fsS --max-time 5 -X POST \
  -H "Content-Type: application/json" \
  --data-binary @"$TMP_DIR/payload.json" \
  "$BASE_URL/api/backup" \
  -o "$TMP_DIR/post.json"
"$PYTHON" - "$TMP_DIR/post.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    data = json.load(fh)
assert data.get("ok") is True, data
assert data.get("bytes", 0) > 0, data
assert data.get("savedAt"), data
print("   post OK:", data["savedAt"])
PY
if cmp -s "$TMP_DIR/payload.json" "$TMP_DIR/data/backup.json"; then
  echo "ERROR: PII が除去されず送信内容のまま保存されました。" >&2
  exit 1
fi
"$PYTHON" - "$TMP_DIR/data/backup.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    saved = json.load(fh)
assert "drone-log:inspector" not in saved, saved.keys()
assert saved.get("drone-log:last-pilot") == "PLT-0001", saved
db = json.loads(saved["drone-log:mock:v1"])
assert db["pilots"] == [{"pilotId": "PLT-0001"}], db["pilots"]
assert db["insurances"] == [{"insuranceId": "INSR-0001", "company": "テスト保険"}], db["insurances"]
# emergencyContact は除去し、他の項目は残す
assert db["approvals"] == [{"approvalId": "APR-0001", "notes": "河川敷"}], db["approvals"]
assert "inspector" not in db["inspections"][0], db["inspections"][0]
text = json.dumps(saved, ensure_ascii=False)
for secret in ("LIC-123", "POL-999", "090-0000-0000", "090-8888-7777", "テスト 太郎"):
    assert secret not in text, "PII が残っています: " + secret
print("   PII 除去済みで保存 OK")
PY

echo "3) GET → 保存ファイル（PII 除去済み）と同一"
curl -fsS --max-time 5 -D "$TMP_DIR/get.headers" "$BASE_URL/api/backup" -o "$TMP_DIR/get.json"
"$PYTHON" - "$TMP_DIR/data/backup.json" "$TMP_DIR/get.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    expected = json.load(fh)
with open(sys.argv[2], encoding="utf-8") as fh:
    actual = json.load(fh)
assert actual == expected, (actual, expected)
print("   get OK")
PY
if ! grep -qi '^cache-control: no-store' "$TMP_DIR/get.headers"; then
  echo "ERROR: GET /api/backup に Cache-Control: no-store がありません。" >&2
  cat "$TMP_DIR/get.headers" >&2
  exit 1
fi

echo "3b) 旧バックアップ（PII 入りファイル）→ GET でも PII を返さない"
cp "$TMP_DIR/payload.json" "$TMP_DIR/data/backup.json"
chmod 600 "$TMP_DIR/data/backup.json"
curl -fsS --max-time 5 "$BASE_URL/api/backup" -o "$TMP_DIR/get_legacy.json"
"$PYTHON" - "$TMP_DIR/get_legacy.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    data = json.load(fh)
assert "drone-log:inspector" not in data, data.keys()
assert data.get("drone-log:last-pilot") == "PLT-0001", data
text = json.dumps(data, ensure_ascii=False)
for secret in ("LIC-123", "POL-999", "090-0000-0000", "090-8888-7777", "テスト 太郎"):
    assert secret not in text, "GET に PII が残っています: " + secret
print("   legacy GET sanitize OK")
PY

echo "4) パーミッション（dir 700 / file 600）"
case "$(uname -s)" in
  Darwin)
    FILE_MODE="$(stat -f '%Lp' "$TMP_DIR/data/backup.json")"
    DIR_MODE="$(stat -f '%Lp' "$TMP_DIR/data")"
    ;;
  *)
    FILE_MODE="$(stat -c '%a' "$TMP_DIR/data/backup.json")"
    DIR_MODE="$(stat -c '%a' "$TMP_DIR/data")"
    ;;
esac
if [ "$FILE_MODE" != "600" ]; then
  echo "ERROR: backup.json のパーミッションが $FILE_MODE です。" >&2
  exit 1
fi
if [ "$DIR_MODE" != "700" ]; then
  echo "ERROR: data/ のパーミッションが $DIR_MODE です。" >&2
  exit 1
fi
echo "   permissions OK"

echo "5) 不正 JSON / 配列は 400、既存バックアップは保持"
STATUS="$(curl -sS --max-time 5 -o "$TMP_DIR/invalid.json" -w '%{http_code}' \
  -X POST -H "Content-Type: application/json" \
  --data-binary '{invalid' \
  "$BASE_URL/api/backup")"
if [ "$STATUS" != "400" ]; then
  echo "ERROR: 不正 JSON は 400 を期待しましたが $STATUS でした。" >&2
  cat "$TMP_DIR/invalid.json" >&2
  exit 1
fi
STATUS="$(curl -sS --max-time 5 -o "$TMP_DIR/array.json" -w '%{http_code}' \
  -X POST -H "Content-Type: application/json" \
  --data-binary '[]' \
  "$BASE_URL/api/backup")"
if [ "$STATUS" != "400" ]; then
  echo "ERROR: 配列は 400 を期待しましたが $STATUS でした。" >&2
  cat "$TMP_DIR/array.json" >&2
  exit 1
fi
curl -fsS --max-time 5 "$BASE_URL/api/backup" -o "$TMP_DIR/get2.json"
"$PYTHON" - "$TMP_DIR/get_legacy.json" "$TMP_DIR/get2.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    expected = json.load(fh)
with open(sys.argv[2], encoding="utf-8") as fh:
    actual = json.load(fh)
assert actual == expected, "invalid POST must not overwrite the backup"
print("   invalid payloads OK")
PY

echo "ALL BACKUP TESTS PASSED"
