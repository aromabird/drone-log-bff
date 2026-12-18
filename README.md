# drone-log-bff

ドローン飛行日誌 PWA（[`aromabird/drone-log`](https://github.com/aromabird/drone-log)）の
バックエンドです。FastAPI で `.txt` の DJI ログを受け取り、
[`pydjirecord`](https://github.com/rembish/pydjirecord) でバイナリ解析して、
PWA がそのまま使える飛行サマリー JSON を返します。

さらに `POST /api/export-log` で、国交省「無人航空機の飛行日誌の取扱要領」様式1に
準拠した Excel テンプレートへ入力を書き込み、`openpyxl` + `io.BytesIO` で
オンメモリ生成した `.xlsx` を返します（ディスクへは保存しません）。

`GET /api/check-infrastructure` では、指定座標の周辺にある**電力設備**と
**半径30m以内の建物**を Overpass API（OpenStreetMap・失敗時は OSM API）から取得し、あわせて国土地理院
DID2020 タイル（人口集中地区）と同梱の空港データ（OurAirports）から空域を判定して、
PWA のリスク判定・特定飛行区分用 JSON を返します。判定は **詳細半径**
（`radius`・既定 300m）と **周辺スキャン半径**（`max(1000, radius)`・上限 2000m）の
2 層に分けます。詳細半径内の鉄塔・送電線は安全上の要確認、周辺の変電所・発電所・
配電線は参考情報として返し、変電所（66kV を含む）だけでは特定飛行へ自動で
引き上げません。OSM 上の登録が 0 件でも「異常なし」とは断定せず、
`ground_risk_note` と「0 件 ≠ 安全」の注意を返します。

建物（`building=*`）は詳細半径とは別に **60m の範囲を同じ Overpass クエリで取得**し、
BFF 側で **30m 以内**（way は壁との最短距離）に絞って
`nearby_buildings_30m_count` / `nearest_building_30m_m` として返します。これは
「第三者の物件から30m未満」の確認を助ける**参考情報**であり、`power_risk_level` /
`safety_flags` / `category_min` を自動で変更しません。

`GET /api/reverse-geocode` では、指定座標の日本の住所を Google Maps Geocoding API
から取得し、「日本、〒…」を除いた住所文字列を返します。キーは BFF の `.env` だけで
管理します。

`GET /api/weather` では、指定座標の現在の気象を**気象庁アメダス**（国内の実測値・
10 分更新）から取得し、取得できない場合だけ Open-Meteo へフォールバックします。
**取得元ごとに時間予算を区切っている**ため、気象庁がハングしても代替の取り分が
残り、5xx にならずに Open-Meteo の値が返ります。取得元・観測所・距離・試行履歴・
キャッシュ状態まで返すため、PWA 側で「いつの・どこで観測された値か」を画面に出せます。

`POST /api/diagnose` では、飛行計画・気象・標高・DID・周辺インフラ・機体情報と
任意の現場写真から、Gemini API で飛行前の安全診断文を生成します。API キーは
BFF の環境変数（`.env`）だけで管理し、ブラウザへは渡しません。

DJI の内部時刻は UTC で記録されるため、日付・離着陸時刻は必ず JST（UTC+9）へ
変換して返します。アップロードされた内容はメモリ上で読み捨て、ディスクへ
保存しません。

## 必要環境

- Python 3.11 以上
- macOS の Homebrew Python を使う場合: `/opt/homebrew/bin/python3.11`

## セットアップ

```bash
cd drone-log-bff
/opt/homebrew/bin/python3.11 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

## 起動

ローカルだけで試す場合（この Mac のみ）:

```bash
cd drone-log-bff
.venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000
```

Tailscale や LAN の別端末から使う場合（本番と同じ）:

```bash
cd drone-log-bff
.venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000
```

- API ドキュメント: <http://127.0.0.1:8000/docs>
- ヘルスチェック: <http://127.0.0.1:8000/api/health>
- 直 IP での確認（tailnet 内）: <http://100.113.102.38:8000/api/health>

`uvicorn` の既定 bind は `127.0.0.1` です。`--host 0.0.0.0` を付けると
macOS の全インターフェース（LAN / Tailscale）で待ち受けます。認証は無いため、
macOS のファイアウォールと Tailscale の ACL で到達範囲を制御してください。

### 本番運用（launchd + Tailscale）

mac-mini-m4 では launchd の `com.aromabird.drone-log-bff` が起動を管理しています。

```text
~/Library/LaunchAgents/com.aromabird.drone-log-bff.plist
  ProgramArguments: .venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000
  RunAtLoad: true / KeepAlive: true
  StandardOutPath: /tmp/drone-log-bff.log
  StandardErrorPath: /tmp/drone-log-bff.err
```

plist の実体は `deploy/com.aromabird.drone-log-bff.plist.template` で、パスは
`__REPO_DIR__` のプレースホルダになっています（clone した端末ごとに解決するため、
リポジトリに端末固有の絶対パスを保存しません）。設置・更新は同梱のインストーラで行います。

```bash
# 生成内容の確認だけ（~/Library/LaunchAgents へは書き込まない）
.venv/bin/python tools/install_launchd.py --dry-run

# 生成して設置（既存ファイルが違うときは --force が必要・.bak を自動作成）
.venv/bin/python tools/install_launchd.py

# 設置して launchd を読み直す（BFF が数秒再起動する）
.venv/bin/python tools/install_launchd.py --reload
```

`--host` / `--port` で待ち受けを変更できます（既定は `0.0.0.0:8000`）。

`--reload` は `launchctl bootout` → `bootstrap` を実行します。`bootout` の完了は非同期で、
直後の `bootstrap` が `Bootstrap failed: 5: Input/output error` を返すことがあるため、
インストーラは間隔を空けて最大 4 回まで再試行し、最後に `launchctl print` で
`state = running` を確認してから終了します（2026-11-15 実測）。

PWA は HTTPS で配信されるため、BFF も HTTPS でアクセスできる必要があります。
`tailscale serve` が tailnet 内の HTTPS（443）を `127.0.0.1:8000` へプロキシします。

```bash
# 初回のみ（設定済みなら不要）
tailscale serve --bg http://127.0.0.1:8000
tailscale serve status

# 例: https://mac-mini-m4.tail95f7a2.ts.net/api/health
```

- `tailscale serve` は **tailnet 内のみ**に公開します（一般インターネットには出ません）。
- 認証が無いため `tailscale funnel` は使用しないでください。
- HTTPS の PWA から `http://100.x.x.x:8000` を呼ぶと、ブラウザの混在コンテンツ
  制限でブロックされます。PWA の設定タブには `https://…ts.net` を指定してください。

### v13 以降のフレーム（GPS 軌跡）を使う場合

v13 以降のログはフレームが暗号化されており、DJI の API キーが必要です。
キーを設定しなくても Details（日時・座標・飛行時間）は復号できるため、
本 BFF のレスポンスには影響しません。フレームから最初の有効な GPS を
使いたい場合だけ、起動前に環境変数を設定してください。

```bash
export DJI_API_KEY="<DJI Developer API Key>"
.venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000
```

キーは DJI のキーチェーン取得 API に送信されます。ログやレスポンスには
出力しません。未設定時は Details の座標を使います。

### AI 飛行前診断（Gemini）の設定

`POST /api/diagnose` は Google の Gemini API（Generative Language API）を REST で
呼びます。SDK は追加しません。

```bash
# drone-log-bff/.env（Git 管理外・パーミッション 600）
GEMINI_API_KEY=<Google AI Studio で発行した API キー>
GEMINI_MODEL=gemini-3.5-flash-lite   # 任意（既定値も同じ）
```

- `.env` は BFF 直下に置くと起動時に `python-dotenv` が読みます。launchd などで
  環境変数を明示した場合は、そちらが優先されます。
- キーはレスポンス・ログ・PWA へ出しません。ログは `source / model / 文字数 /
  画像有無 / 処理時間` のみです。
- 既定モデル `gemini-3.5-flash-lite` が提供終了した場合は、`GEMINI_MODEL` を
  利用可能なモデル名へ変更してください（404 は `ai_model_not_found` を返します）。
- 写真は `source="photo"`、周辺マップは `source="map"` のときだけ送信します。
  PWA 側で写真は長辺 1200px、地図は表示中の領域（`html2canvas`・2倍解像度）を
  JPEG に変換し、BFF は base64 をそのまま Gemini へ渡します（ディスクへは保存しません）。

### 逆ジオコーディング（Google Maps Geocoding API）の設定

`GET /api/reverse-geocode` は Google Maps Geocoding API（`language=ja`）を REST で呼びます。

```bash
# drone-log-bff/.env（Git 管理外・パーミッション 600）
GOOGLE_MAPS_API_KEY=<Google Cloud で発行した API キー>
```

- Google Cloud Console で **Geocoding API** を有効化したプロジェクトのキーを使ってください。
- キーに API 制限をかける場合は **Geocoding API** を許可します。サーバーからの呼び出しなので
  HTTP リファラー制限は使えません（IP 制限を使う場合はこの Mac の固定 IP が必要です）。
- `.env` を変更したら BFF を再起動してください（launchd なら `launchctl kickstart`）。
- 未設定でも BFF は起動し、`/api/reverse-geocode` だけが
  `503 {"detail": {"code": "geocode_not_configured", ...}}` を返します。
- キーはレスポンス・ログ・PWA へ出しません。ログは `座標 / 住所の文字数 / 処理時間` のみです。
- 上流の `status` は HTTP ステータスへ変換します（`ZERO_RESULTS`→404、
  `OVER_QUERY_LIMIT`→503、`REQUEST_DENIED`→503、`INVALID_REQUEST`→502、タイムアウト→504）。
- PWA 側は BFF が失敗したとき、国土地理院の逆ジオコーダー（市区町村名）へフォールバックします。

## API

### `GET /api/health`

```json
{"status": "ok", "service": "drone-log-bff"}
```

### `GET /api/reverse-geocode`

緯度・経度から日本の住所を返します（PWA の GPS ボタン・座標検索・貼り付け変換が使用）。

- クエリパラメータ
  - `lat`（必須）: 緯度 `-90.0`〜`90.0`
  - `lng`（必須）: 経度 `-180.0`〜`180.0`
- 成功時: `200`

```json
{
  "ok": true,
  "address": "東京都千代田区丸の内１丁目",
  "formatted_address": "日本、〒100-0005 東京都千代田区丸の内１丁目",
  "lat": 35.681236,
  "lng": 139.767125,
  "place_id": "ChIJ...",
  "source": "google",
  "fetched_at": "2026-11-14T18:40:00+09:00"
}
```

- `address` は `formatted_address` から「日本」「〒xxx-xxxx」を除いた文字列です。
- エラーは `{"detail": {"code": "...", "message": "..."}}` 形式です。
  - `503 geocode_not_configured`: `.env` に `GOOGLE_MAPS_API_KEY` が無い
  - `503 geocode_auth_error`: `REQUEST_DENIED`（API 無効・キー制限など）
  - `503 geocode_rate_limited`: `OVER_QUERY_LIMIT` / `OVER_DAILY_LIMIT`
  - `404 geocode_not_found`: `ZERO_RESULTS`
  - `502 geocode_invalid_request` / `geocode_invalid_response` / `geocode_upstream_error`
  - `504 geocode_timeout`

```bash
curl -sS 'http://127.0.0.1:8000/api/reverse-geocode?lat=35.681236&lng=139.767125'
```

### `GET /api/backup` / `POST /api/backup`

PWA の設定タブ「データの手動同期」が使うバックアップAPIです。

**v0.8.0（段階C: backup PII 整合）**: POST / GET の両方で個人情報を除去します（二層防御）。

- 除去するキー（`BACKUP_PII_KEYS`。PWA の `stripBackupPii_` と同じ）: `name` / `licenseNo` / `contact` / `policyNo` / `inspector` / `emergencyContact`
  - `drone-log:mock:v1` などの JSON 文字列値はパースして再帰的に除去し、JSON でない値はそのまま残します。
  - `drone-log:inspector` は値が実施者名そのものなのでキーごと落とします。
- `POST /api/backup`
  - リクエストボディの JSON オブジェクトから個人情報を除去して `data/backup.json` に保存します（送信内容そのままではありません）。
  - 最大 10MB。空ボディ・不正 JSON・配列は `400`、10MB 超は `413`。
  - 成功レスポンス例: `{"ok": true, "bytes": 644, "savedAt": "2026-11-13T22:40:09+09:00"}`
- `GET /api/backup`
  - `data/backup.json` を返します（旧ファイルに個人情報が残っていても返却時に除去）。ファイルが無い場合は `{}`。
  - `Cache-Control: no-store` を付けます。
- 既存ファイルの掃除（任意・明示実行）: `python3 tools/cleanup_backup_pii.py`（既定 dry-run）で件数と変更前 sha256 を確認し、`--apply` で除去。**退避コピー（.bak）は作らない**（コピーに PII が残るため）代わりに除去件数と変更前後の sha256 を出力します。

```bash
curl -sS http://127.0.0.1:8000/api/backup
curl -sS -X POST -H 'Content-Type: application/json' \
  --data-binary '{"drone-log:last-pilot":"PLT-0001"}' \
  http://127.0.0.1:8000/api/backup
python3 tools/cleanup_backup_pii.py            # dry-run
python3 tools/cleanup_backup_pii.py --apply    # 除去（承認後）
```

- 保存先は環境変数 `DRONE_LOG_DATA_DIR`（既定: `./data`）で変更できます。
- `data/` は `.gitignore` 対象です。ディレクトリは `0700`、`backup.json` は `0600` で作成します。
- 旧バージョンで保存されたファイルには個人情報が残り得るため、BFF を一般公開しないでください。

### `POST /api/flight-records` / `GET /api/flight-records` / `DELETE /api/flight-records/{flight_id}`

PWA の飛行記録（`status` と日常点検13項目）を保存・同期するAPIです。
PWA は localStorage を正とし、保存時にこのAPIへベストエフォートで送信します（オフラインでも記録は失われません）。

- `POST /api/flight-records`
  - リクエスト（抜粋）:

```json
{
  "flight_id": null,
  "status": "pre_flight_ready",
  "date": "2026-11-15",
  "pilot_id": "PLT-0001",
  "drone_id": "DRN-0001",
  "takeoff_place": "千葉県香取市小見川",
  "takeoff_time": "",
  "landing_time": "",
  "duration_min": 0,
  "specific_flags": ["非特定飛行"],
  "has_clear_zone": true,
  "category": "カテゴリーⅠ",
  "purpose": "空撮",
  "inspections": [
    {
      "type": "飛行前",
      "inspection_date": "2026-11-15",
      "inspector": "普施 太郎",
      "result": "合格",
      "memo": "",
      "items": {"機体全般": "OK", "プロペラ": "OK", "…": "OK"}
    }
  ]
}
```

  - `status` 省略時は `completed` として扱います（後方互換）。
  - `status: "completed"` は **飛行前・飛行後の2件**、`HH:MM` の離着陸時刻、1分以上の飛行時間が必要です。
  - `status: "cancelled"`（中止）は **飛行前点検1件** と `abort_reason`（`天候・風速` / `機体トラブル` / `現地状況` / `体調` / `その他`）が必要です。
    離着陸時刻・飛行時間・飛行後点検は要求しません（`abort_memo` / `aborted_at` は任意）。
    中止の記録は様式1（飛行日誌）の対象外のため、`POST /api/export-log` へ渡すと `422` になります。
  - `inspections[].items` は **13項目すべて**（`OK` / `NG`）が必要です。不足は `422`。
  - `inspections[].inspector` は受け付けますが、**BFF には保存しません**（空文字にします。v0.8.0・段階C。PWA も送信しません）。
  - `flight_id` を付けると既存レコードを更新します（存在しないIDは `404`）。完了保存は同じIDで update します。
  - 成功レスポンス: `{"ok": true, "record": {... "flight_id": "FLT-0001", "created_at": "...", "updated_at": "..."}}`
- `GET /api/flight-records?status=pre_flight_ready&limit=200`
  - `status` は `pre_flight_ready` / `completed` / `cancelled` のみ。`updated_at` の新しい順で返します。
  - `plan_status`（`draft` / `ready` / `cancelled` / `flown`）と `notification_status`（`not_required` / `pending` / `notified` / `notification_cancelled` / `unknown`）でも絞り込めます（v0.7.0・段階A）。
- 段階Aの三層フィールド（v0.7.0）: `plan_status` / `log_status` / `notification_status` / `notified_at` / `notification_cancelled_at` /
  `approval_id` / `approval_number` / `application_type` / `manual_type`。いずれも未指定なら `status` から既定値を補完するため、
  **旧ペイロード（v1.5.0 以前）はそのまま受理**します。PII（技能証明番号・保険証券番号）はモデルに無く、送られても保存しません。
- `DELETE /api/flight-records/{flight_id}`（v0.9.0・ゴミデータ整理）
  - 未完了の記録（`pre_flight_ready` / `cancelled`）を削除します。PWA の「ゴミデータ整理」から呼ばれます。
  - **完了（`completed`）は削除できません** → `409`（「完了した飛行記録は削除できません。」）。
  - 対象が無い → `404`。PWA は `404` を削除済みとして成功扱いします。
  - 成功レスポンス: `{"ok": true, "deleted": "FLT-0002", "kind": "cancelled", "deleted_at": "..."}`
    （`kind` は `pre_flight_ready` / `cancelled`。PII は含みません）
  - 削除した `flight_id` はストアの `tombstones` に `{flight_id, kind, deleted_at}` で記録します（上限 5,000 件・古い方から破棄）。
    - 同じ `flight_id` での `POST`（upsert）は **`410`**（「削除済みの飛行記録のため更新できません。」）を返し、古い端末からの復活を防ぎます。
    - 新規採番は `tombstones` の番号も飛ばします（削除直後に `FLT-0002` が再利用されない）。
- 保存先は `data/flight_records.json`（ディレクトリ `0700` / ファイル `0600`）。
  最大 5,000 件・10MB、`asyncio.Lock` と一時ファイル経由の atomic replace で書き込みます。
  ストアは `{"version": 2, "records": [...], "tombstones": [...]}` で、`version: 1` や `tombstones` が無い旧ファイルは読み込み時に冪等に移行します（`version` は 2 のまま）。

```bash
curl -sS "http://127.0.0.1:8000/api/flight-records?status=pre_flight_ready"
# 13項目を含む完全なサンプルは tests/flight_records_test.sh が生成するJSONを参照
```

### `GET /api/check-infrastructure`

指定座標の**空域（人口集中地区・空港等の周辺）**と、**詳細半径** `radius`
（既定 300m）／**周辺スキャン半径** `max(1000, radius)`（上限 2000m）の電力設備を
判定し、PWA 用の JSON を返します。

- クエリパラメータ
  - `lat`（必須）: 緯度 `-90.0`〜`90.0`
  - `lon`（必須）: 経度 `-180.0`〜`180.0`
  - `radius`（任意）: **詳細半径**（m）。既定 `300`、`50`〜`2000`。
    周辺スキャン半径は `max(INFRA_NEARBY_RADIUS_M=1000, radius)` を
    `INFRA_SCAN_MAX_RADIUS=2000` で頭打ちにした値です。
- 成功時: `200` + 下記 JSON
- 入力不備: `422`（FastAPI 標準）
- 取得元の優先順
  - 主系: Overpass API の `power=*`（node / way / relation）と `building=*`
    （node / way / relation・60m）。**建物は別 HTTP にせず同じクエリへ含め**、
    5 秒の時間予算を圧迫しません。既定ミラーは
    `overpass.openstreetmap.fr` → `overpass-api.de` → `overpass.kumi.systems` →
    `overpass.private.coffee` の順です。
  - 全ミラー失敗時: 公式 OSM API（`/api/0.6/map`）へフォールバック。OSM API は
    **詳細半径のみ**を取得するため、詳細半径 < 要求した周辺半径のときは
    `power_scan.scan_complete=false` / `nearby_unknown=true` として
    「周辺 1km は未確認」を明示します。建物は bbox 内の node / way から判定し、
    relation 建物（マルチポリゴン）がある場合は `buildings_30m_unknown=true` に
    します（形状の再構成は行わない）。
- 建物（30m）の判定
  - `building=*` のうち `building=no` / `False` / `0` / 空値は除外します。
  - node は座標、way は `geometry` の線分との最短距離で判定するため、**ノードが
    30m 外でも壁が 30m 以内に入る建物**を検出できます。relation は `center` による概算。
  - 建物の解析だけが失敗した場合は、電力設備の結果を保ったまま
    `buildings_30m_unknown=true` に縮退します（全体を 502 にしない）。
  - 建物は参考情報であり、`power_risk_level` / `safety_flags` / `category_min` を
    変更しません。PWA は `nearby_buildings_30m_count > 0` のとき警告と
    「人または物件から30m未満」のワンタップ ON を表示します（自動 ON はしない）。
- タグ分類（`PowerFeature.kind`）
  - **高リスク（high）**: `tower`、`line` / `cable`、`portal`、`catenary_mast`。
    `location=underground` / `underground=yes` の線は高リスクから除外します。
  - **中リスク（medium）**: `minor_line`、`pole`、`voltage>=66kV` の `substation`
    （`transformer` / `converter` / `compensator` を含む）。
  - **参考（low）**: `plant`、`generator`、66kV 未満の変電所、その他の電力設備。
  - **ノイズ除外**: `switch`、`insulator`、`terminal`、`connection`、`street_cabinet`
    などは数えません。
  - `voltage` は `66000` / `66 kV` / `66000;110000` などを kV に正規化し、
    複数記載時は最大値を採用します。relation は `out tags center` の中心座標を使い、
    `distance_approx=true` とします。
- OSM 取得の堅牢化
  - **ミラー・フォールバック**: タイムアウト・5xx・接続断でも諦めず、次の URL へ回します
    （`OVERPASS_API_URLS` で差し替え可）。
  - **指数バックオフ再試行**: 一時的な失敗（混雑・5xx・接続断）は 0.4 秒 → 0.8 秒
    （±15% のジッター、最大 `INFRA_RETRY_ATTEMPTS`＝既定 3 回）で再試行します。
    待機＋次回試行が `INFRA_DEADLINE_SECONDS` に収まらない場合は待たずに次の取得元へ回します。
    恒久的な失敗（`osm_api_area_too_large` など）は再試行しません。
  - **メモリキャッシュ**: 同じエリア（緯度・経度を小数第3位＝約 100m に丸めた値＋
    詳細半径＋スキャン半径＋`INFRA_SCHEMA_VERSION`）の結果を保持します。
    フルスキャンは `INFRA_CACHE_TTL_SECONDS`（既定 10 分）、OSM API フォールバックや
    `buildings_30m_unknown=true` の部分結果は `INFRA_PARTIAL_CACHE_TTL_SECONDS`
    （既定 60 秒）で失効します。キャッシュから返した場合は `cached=true` になります。
- 混雑・障害時: `502` / `503` / `504` + エラーコード（例: `overpass_busy`、`osm_api_area_too_large`）
- 並列化と打ち切り（非同期）
  - エンドポイントは `async def` で、同期 HTTP クライアント（`requests`）による取得は
    `asyncio.to_thread` でスレッドへ逃がします。**電力インフラ取得と DID 判定は
    `asyncio.wait` で並列**に走ります。
  - 全体の上限は `INFRA_TOTAL_TIMEOUT_SECONDS`（既定 **5 秒**）。取得元の個別上限は
    `INFRA_DEADLINE_SECONDS`（既定 4.5 秒）で、原因が特定できている失敗（`502`/`503`/`504`）は
    従来どおりエラーとして返します（PWA が再試行できるため）。
  - 5 秒以内に応答が返らない（ハング等）場合は **504 を返さず `200` + 安全側の既定値**に縮退します。
    `power_unknown=true`（電力設備は「0 件」ではなく「不明」）、`nearby_unknown=true`、
    `power_risk_level="unknown"`、`legal_unknown=true`（DID 判定不能）を立て、
    PWA は「異常なし」ではなく「判定不能」と表示します。空港周辺は同梱データから
    判定できるため、時間切れでも `legal_flags` / `category_min` に反映します。
  - 正常に 0 件だった場合も「異常なし」とは返さず、
    「OSM上は半径1000m以内に電力設備の登録が0件でした（配電線・架空線・電柱・車両などは未確認。建物は別途30m判定）」
    と返します。OSM の電力設備マッピングは完全ではないため、**0 件 ≠ 安全**です。
    空域と地上リスクは別物であることを `ground_risk_note` で明示します。
  - PWA 側は 12 秒で打ち切り、無応答時は 10 秒で 1 回だけ自動再試行します（実機 5G の余裕を確保）。
  - PWA は `legal_flags` を特定飛行10項目へ **追加のみ** 反映し（解除はしない）、`is_did=true` のときは
    「人または物件から30m未満」も併せて ON にします。`category_min` は
    「空域の下限: カテゴリーⅡB以上」のように表示し、最終カテゴリーは PWA 側で
    機体重量（25kg 以上）と立入管理措置を含めて再計算します。
  - **変電所・発電所は自動で特定飛行へ引き上げません**。`power_facility_detected` と
    `power_scan` で情報提供し、PWA は参考表示（medium / low）に留めます。

```json
{
  "power_risk_detected": false,
  "power_risk_level": "none",
  "power_transmission_detected": false,
  "power_facility_detected": false,
  "power_nearby_detected": false,
  "nearby_unknown": false,
  "power_unknown": false,
  "cached": false,
  "sun_times": {
    "sunrise": "06:20",
    "sunset": "16:31",
    "is_night": false,
    "is_twilight_margin": false
  },
  "towers_count": 0,
  "lines_count": 0,
  "power_scan": {
    "detail_radius_m": 300,
    "scan_radius_m": 1000,
    "scan_complete": true,
    "risk_level": "none",
    "within_detail": {
      "towers": 0, "lines": 0, "underground_lines": 0,
      "minor_lines": 0, "poles": 0,
      "substations": 0, "plants": 0, "generators": 0, "other": 0
    },
    "within_scan": {
      "towers": 0, "lines": 0, "underground_lines": 0,
      "minor_lines": 0, "poles": 0,
      "substations": 0, "plants": 0, "generators": 0, "other": 0
    },
    "nearest": []
  },
  "nearby_buildings_30m_count": 0,
  "nearest_building_30m_m": null,
  "buildings_30m_unknown": false,
  "message": "人口集中地区（DID）の上空のため特定飛行に該当します（カテゴリーⅡB以上）。OSM上は半径1000m以内に電力設備の登録が0件でした（配電線・架空線・電柱・車両などは未確認。建物は別途30m判定）。半径30m以内に建物の登録はありません（OSM未登録の建物・塀は現地確認が必要です）。",
  "ground_risk_note": "自動判定は空域（DID・空港等）、OSM上の電力設備（鉄塔・送電線・変電所など）、半径30m以内の建物（building=*）のみです。建物はOSMに登録があるものを自動検出するため、未登録の建物・塀・道路・電柱・配電線・架空線・人・車両など第三者の物件に近接する場合は、30m未満の飛行にならないよう離隔距離・立入管理措置・許可承認を確認してください。ストリートビューは撮影時期が古い場合があるため、現地目視も必要です。",
  "source": "overpass",
  "elapsed_ms": 2265,
  "is_did": true,
  "did_source": "gsi-did2020",
  "did_note": "国土地理院 DID2020（2020年国勢調査）: 人口集中地区内",
  "is_airport_vicinity": false,
  "airport": {
    "name": "東京国際空港（羽田）",
    "icao": "RJTT",
    "iata": "HND",
    "distance_m": 9781,
    "radius_m": 6000,
    "vicinity": false,
    "nearby": true
  },
  "legal_flags": [
    {
      "key": "did",
      "label": "DID（人口集中地区）",
      "detail": "国土地理院 DID2020（2020年国勢調査）: 人口集中地区内"
    }
  ],
  "safety_flags": [],
  "is_specific_flight": true,
  "specific_flight_basis": "legal",
  "category_min": "IIB",
  "category_label": "カテゴリーⅡB",
  "category_reasons": ["人口集中地区（DID）の上空"],
  "legal_unknown": false
}
```

| フィールド | 意味 |
|---|---|
| `is_did` | DID 内なら `true`、DID 外なら `false`、判定不能（通信失敗等）は `null` |
| `did_source` / `did_note` | 判定に使ったデータ（`gsi-did2020`）と補足 |
| `is_airport_vicinity` | 最寄り空港から 6km 以内（空港等の周辺の**目安**） |
| `airport` | 最寄り空港（同梱データ）。`distance_m` は空港の標点からの距離 |
| `legal_flags` | 法令上の特定飛行に該当する項目（`key` は PWA のチェック項目と一致） |
| `safety_flags` | 安全上の要確認（詳細半径内の鉄塔・送電線）。**法令上の特定飛行ではない** |
| `specific_flight_basis` | `legal`（法令上）/ `safety`（安全上）/ `none` |
| `category_min` / `category_label` | 空域から決まる下限カテゴリー（`IIA` は空港周辺、`IIB` は DID 等） |
| `legal_unknown` | `true` のときは DID を判定できていない（DIPS での確認が必要） |
| `power_risk_level` | `high`（詳細半径内に鉄塔・送電線）/ `medium`（配電線・電柱・66kV 以上の変電所）/ `low`（発電所など参考）/ `none`（走査範囲に登録なし）/ `unknown`（判定不能） |
| `power_transmission_detected` | 詳細半径内に高リスクの送電設備（鉄塔・送電線・門型・架線柱）があれば `true` |
| `power_facility_detected` | 詳細半径内に変電所・発電所・発電機があれば `true`。**特定飛行へは自動で引き上げない** |
| `power_nearby_detected` | 周辺スキャン半径内に電力設備があれば `true`。未走査かつ 0 件なら `null` |
| `nearby_unknown` | 周辺スキャン半径を走査できなかった（OSM API フォールバック・時間切れ等）なら `true`。この場合「周辺 1km は未確認」 |
| `power_scan` | `detail_radius_m` / `scan_radius_m`（要求した周辺半径）/ `scan_complete`（`false` のとき `within_scan` は詳細半径内のみ）/ `risk_level` / `within_detail` / `within_scan` / `nearest`（距離順・最大6件） |
| `power_unknown` | `true` のときは電力設備を判定できていない。`towers_count=0` は「0 件」ではなく「不明」 |
| `nearby_buildings_30m_count` | 半径30m以内に一部でも入る建物（`building=*`）の件数（参考情報）。`power_risk_level` / `safety_flags` / `category_min` には反映しない |
| `nearest_building_30m_m` | 半径30m以内で最も近い建物までの距離（m）。該当なし・不明なら `null` |
| `buildings_30m_unknown` | 建物（30m）の判定を完了できなかった場合 `true`。この場合 `nearby_buildings_30m_count=0` は「0 件」ではなく「不明」 |
| `ground_risk_note` | 地上・周辺リスク（30m 距離・建物・配電線・電柱・人・車両など）の注意書き。空域判定とは別に現地・ストリートビュー確認が必要な旨 |
| `cached` | `true` のときは同じエリア（約 100m 単位＋詳細半径＋スキャン半径＋スキーマ版）のキャッシュを返した。`source` / 件数は前回取得した実データ |
| `sun_times` | 日の出・日の入り（`HH:MM`・JST）と夜間・薄明の判定。`astral` による**ローカル計算**（外部通信なし） |

実測例（2026-11-28・Overpass `.fr`）:

| 地点 | 詳細半径300m | 周辺1km | 30m以内の建物 | `power_risk_level` | `safety_flags` |
|---|---|---|---|---|---|
| Katori `35.858913,140.613144` | 鉄塔0・送電線0 | 発電所1（約416m） | 21件（最寄り約4m） | `low` | 空 |
| Kawasaki `35.5703003,139.6640855` | 発電機1（約133m）・変電所1（約149m・66kV） | 鉄塔1（約608m）・発電機2 | 4件（最寄り約6m） | `medium` | 空（電力由来の特定飛行引き上げなし） |

※建物は OSM の `building=*` 登録分のみです。未登録の建物・塀・物置は検出できません。

`sun_times` の判定:

- `is_night`: 対象時刻が日の出より前、または日の入り以降（法令上の「夜間飛行」）。
- `is_twilight_margin`: 日の出・日の入りの前後 **30分以内**。国立天文台の発表値との
  誤差（±1〜2分）と薄明のリスクを見込んだ安全マージンで、**警告表示のみ**に使います。
- 判定はリクエスト時刻（JST）基準です。極地方などで日の出・日の入りが存在しない日は
  `sunrise` / `sunset` が `null` になります（この場合 `is_night` は `false`）。
- 計算は `legal.sun_times()` が行い、**気象・OSM のタイムバジェットには含めません**
  （`WEATHER_PROVIDER_BUDGET_SECONDS` / `INFRA_TOTAL_TIMEOUT_SECONDS` は不変）。

判定の考え方:

- **DID**: 国土地理院の [DID2020 タイル](https://cyberjapandata.gsi.go.jp/xyz/did2020/)
  （ズーム16・PNG/alpha）をサーバー側で取得し、対象ピクセルが不透明なら DID 内と判定します。
  タイルが `404` の場合は「そのタイルに DID が無い」ことを意味します。画像のデコードは
  標準ライブラリ（`zlib` / `struct`）だけで行い、Pillow は使いません。結果は
  `(ズーム, x, y, ピクセル)` 単位で 24 時間キャッシュします。
- **空港等の周辺**: 航空法上の「空港等の周辺空域」は進入表面・転移表面などの表面で
  定義され、**半径の数値規定はありません**。本 BFF は実務上の目安として、同梱の
  空港データ（`assets/airports_jp.json`、OurAirports の large/medium 空港 108 件）から
  6km 以内を「該当（目安）」、12km 以内を「近接（要確認）」として扱います。
  最終判断は [DIPS](https://www.dips.mlit.go.jp/) や地理院地図で行ってください。
- **カテゴリー**: 空域だけで決まる**下限**を返します。実際のカテゴリーは機体重量・
  立入管理措置でも変わるため、最終表示は PWA 側の `judgeCategoryLocal()` が決めます。

DID の取得は OSM 取得と**並列**に走らせ、3 秒（`INFRA_LEGAL_TIMEOUT_SECONDS`）で
打ち切ります。GSI が遅い・落ちている場合は `is_did=null` / `legal_unknown=true` とし、
**特定飛行へ自動で引き上げません**（PWA は DIPS での確認を促します）。

空港データを更新する場合（四半期に一度程度）:

```bash
cd drone-log-bff
.venv/bin/python tools/build_airports_json.py   # assets/airports_jp.json を再生成
```

詳細半径内に鉄塔・送電線があれば `power_risk_detected=true`（後方互換）となり、
`safety_flags` に `power` が入ります。それ以外は `power_risk_level` で
`medium` / `low` / `none` / `unknown` を返し、PWA は色（high=赤 / medium=橙 /
low・none=青 / unknown=灰）と文言を切り替えます。変電所・発電所は
`power_facility_detected` / `power_scan` で参考表示し、**特定飛行へは自動で
引き上げません**。`source` / `elapsed_ms` は「出典」として併記します。

```bash
# Katori: 300m以内は0件、416mに発電所（power=plant）→ low
curl -sS \
  'http://127.0.0.1:8000/api/check-infrastructure?lat=35.858913&lon=140.613144&radius=300'

# Kawasaki: 133mに発電機、149mに66kV変電所 → medium（safety_flags は空）
curl -sS \
  'http://127.0.0.1:8000/api/check-infrastructure?lat=35.5703003&lon=139.6640855&radius=300'
```

Overpass API は混雑時に `406` / `429` / `502` / `503` / `504` を返すか、応答せずに
タイムアウトすることがあります。そのため本 BFF は次のように動作します。

1. Overpass の `power=*` を **周辺スキャン半径**で 1 回問い合わせ、詳細半径と
   周辺半径への振り分け・距離計算は BFF 側で行う（`out tags geom` / relation は
   `out tags center`）。
2. Overpass は接続 1.5 秒・応答 2.5 秒で打ち切り、残り時間が
   `INFRA_DEADLINE_SECONDS` を下回っている場合は、その残り時間を上限にする。
3. ミラー（既定 4 つ・`.fr` 先頭）を順に試し、タイムアウト・接続断・5xx でも次の URL へ回す。
   先頭のミラーが残り時間を使い切らないよう、1 台あたりの応答上限は残り時間の 6 割
   （下限 1.5 秒、最後の 1 台は残り時間すべて）に抑える。
4. 一時的な失敗は指数バックオフ（0.4 → 0.8 秒、最大 3 回）で再試行する。
   待機＋再試行が deadline に収まらない場合は待たずに次の取得元へ回す。
5. 全ミラーで失敗したら 300 秒間は Overpass を試さない（サーキットブレーカー）。
6. 代替の OSM API は **詳細半径の bbox のみ**を取得し、`scan_complete=false` /
   `nearby_unknown=true` を返す（周辺 1km は次回の Overpass 復帰で補完）。
7. どちらも失敗した場合は、より具体的なエラー（`overpass_timeout` / `osm_api_area_too_large` など）を返す。

同じエリアを再チェックしたときは、緯度・経度を小数第3位（約 100m）へ丸めた値＋
詳細半径＋スキャン半径＋スキーマ版をキーにしたメモリキャッシュ（最大 256 件）を
返すため、外部 API の混雑の影響を受けません（`cached=true`）。フルスキャンは
既定 10 分、OSM API フォールバックの部分結果は既定 60 秒で失効します。

OSM API の bbox は詳細半径から自動計算し、BFF 側で点と線分の距離をメートル単位で
評価します。ただし bbox 内の node が 5 万件を超えると OSM API は `400` を返すため、
市街地の `radius` 1500m 以上では Overpass が必要です。

ログには `source=overpass` / `source=osm-api` と `cached` / `elapsed_ms` を出力します。
接続先は次の環境変数で変更できます。

| 環境変数 | 既定値 | 用途 |
|---|---|---|
| `OVERPASS_API_URLS` | `.fr` → `overpass-api.de` → `kumi.systems` → `private.coffee` | カンマ区切りでミラーを順に試す（旧 `OVERPASS_API_URL` も可） |
| `OSM_API_URL` | `https://api.openstreetmap.org/api/0.6/map` | OSM API の bbox 取得先（詳細半径のみ） |
| `INFRA_NEARBY_RADIUS_M` | `1000` | 周辺スキャンの最低半径（m） |
| `INFRA_SCAN_MAX_RADIUS` | `2000` | 周辺スキャンの上限半径（m） |
| `INFRA_NEAREST_LIMIT` | `6` | `power_scan.nearest` に返す最寄り設備の件数 |
| `INFRA_BUILDING_RADIUS_M` | `30` | 建物を「近接」と判定する半径（m） |
| `INFRA_BUILDING_QUERY_RADIUS_M` | `60` | 建物を取得する半径（m）。way の壁を取りこぼさないため判定半径より広く取る |
| `INFRA_TOTAL_TIMEOUT_SECONDS` | `5.0` | `/api/check-infrastructure` 全体の上限（超過時は安全側の既定値へ縮退） |
| `INFRA_DEADLINE_SECONDS` | `INFRA_TOTAL_TIMEOUT_SECONDS - 0.5` | 個々の取得元（OSM / Overpass / DID）に割り当てる時間 |
| `INFRA_RETRY_ATTEMPTS` | `3` | 取得元ごとの最大試行回数（指数バックオフ） |
| `INFRA_RETRY_BASE_SECONDS` | `0.4` | 再試行の初期待機秒（2 回目以降は倍々、上限 `INFRA_RETRY_MAX_SECONDS`） |
| `INFRA_RETRY_MAX_SECONDS` | `2.0` | 再試行待機の上限秒 |
| `INFRA_CACHE_TTL_SECONDS` | `600` | フルスキャン結果のキャッシュ保持秒 |
| `INFRA_PARTIAL_CACHE_TTL_SECONDS` | `60` | OSM API フォールバック（周辺未確認）のキャッシュ保持秒 |
| `INFRA_CACHE_MAX_ENTRIES` | `256` | キャッシュの最大件数（超過時は古い順に破棄） |
| `INFRA_CACHE_PRECISION` | `3` | キャッシュキーの丸め桁（小数第3位 ≒ 100m） |

### `GET /api/weather`

指定座標の**現在の気象**を返します。主系は気象庁アメダス、代替が Open-Meteo です。

- クエリパラメータ
  - `lat`（必須）: 緯度 `-90.0`〜`90.0`
  - `lng`（必須）: 経度 `-180.0`〜`180.0`
- 成功時: `200` + 下記 JSON
- 入力不備: `422`（FastAPI 標準）
- 取得元の優先順
  1. **気象庁アメダス**（`latest_time.txt` → `map/{14桁タイムスタンプ}.json`）
     - 現場から**風を観測している観測所**を優先して 1 局選び、緯度経度は
       アメダス観測所表（`amedastable.json`、1 日キャッシュ）から引きます。
     - 最新時刻のファイルが未生成なことがあるため、`10分前 → 20分前 → 30分前`
       まで遡ります（`JMA_AMEDAS_MAX_SLOT_FALLBACK`）。
     - アメダスは**突風を観測していません**（`wind_gust` は `null`）。突風が必要な
       場合は Open-Meteo の値を併用してください。
     - 雨量計のみの観測所（風・気温なし）しか近くに無い場合は、その観測所を使い
       `notes` に「風を観測していない観測所」である旨を追加します。
  2. **Open-Meteo**（`current=temperature_2m,...`）
     - WMO 天候コードと突風が取れます。`station` は `null`。
- 時間予算（タイムアウトの厳格化）
  - 1 回の HTTP 呼び出しは、主系（気象庁）**2.5 秒** / 代替（Open-Meteo）4 秒で
    打ち切ります。実測 0.1〜0.3 秒で返るため、2.5 秒を超える＝経路が詰まっている
    と判断します。
  - 取得元ごとに締め切りを切ります。主系は `WEATHER_PROVIDER_BUDGET_SECONDS`
    （既定 4 秒）までとし、後続の代替のために
    `WEATHER_FALLBACK_RESERVE_SECONDS`（既定 3 秒）を必ず残します。主系が
    ハングしても Open-Meteo は必ず試されます。
  - 主系の**タイムアウトは再試行しません**（相手が遅いサインなので、残り時間を
    代替へ回す）。429・5xx・接続断のような「すぐ返る失敗」だけを 0.25 秒 →
    0.5 秒（上限 0.75 秒）で再試行します。恒久的な失敗（404・不正な応答）は
    再試行しません。
  - 全体は `WEATHER_DEADLINE_SECONDS`（既定 8 秒）で打ち切り、PWA 側の
    打ち切り（12 秒）より先に構造化エラーを返します。
- 縮退
  - 全取得元が失敗しても `WEATHER_STALE_MAX_SECONDS`（既定 30 分）以内の
    キャッシュがあれば `200` + `stale=true` で「参考値」として返します。
  - それも無ければ `502` / `503` / `504` + エラーコード
    （`weather_unavailable` / `weather_timeout` / `weather_invalid_response` /
    `weather_deadline_exceeded` など）。
  - 主系が遅い場合は `attempts` が
    `["jma-amedas:weather_timeout", "open-meteo:ok"]` のようになります。
- フェイルセーフの流れ（上から順に試します）

```text
GET /api/weather?lat=..&lng=..
  ├─ メモリキャッシュ（120 秒・座標は約100mに丸め）──→ 200（cached=true）
  ├─ ① 気象庁アメダス（予算 4 秒 / 1 回の HTTP は 2.5 秒）
  │     └─ タイムアウトは再試行せず、すぐ ② へ回す
  ├─ ② Open-Meteo（残り時間。全体 8 秒以内）
  └─ ③ 30 分以内のキャッシュがあれば 200 + stale=true（参考値）
        └─ それも無ければ 502 / 503 / 504 + エラーコード
```

- `attempts` の表記（`<取得元>:<結果>`）

| 表記 | 意味 |
|---|---|
| `jma-amedas:ok` | 気象庁アメダスで取得 |
| `open-meteo:ok` | 代替で取得（主系が失敗した場合） |
| `:weather_timeout` | その取得元の時間予算切れ（主系では再試行しない） |
| `:weather_unavailable` | 接続失敗・DNS 失敗・TLS 失敗など |
| `:weather_invalid_response` | JSON でない・必要な値が欠けている |
| `:deadline` | 全体の時間予算に収まらず、その取得元を試していない |

- PWA（`drone-log`）との契約
  - PWA は **12 秒** で打ち切ります（BFF の 8 秒より後）。BFF が 8 秒で構造化エラーを返すため、
    通常は PWA 側のタイムアウトに到達しません。
  - PWA が BFF に接続できない（`TypeError`・タイムアウト）ときだけ、Open-Meteo を **直接** 取得します
    （8 秒）。その場合 `source=open-meteo` / `sourceLabel='Open-Meteo（直接取得）'` として表示されます。
  - 画面は `source_label` / `station`（観測所名・距離）/ `weather.observed_at` / `notes` / `stale` を
    そのまま表示します。`stale=true` のときは「参考値」の注記を出します。
  - `weather.wind_speed` が `null`（雨量計のみの観測所など）のとき、PWA は「良好」ではなく
    **判定不可（UNKNOWN）** と表示します。突風 `wind_gust` はアメダスでは常に `null` です。
  - `sun_times` は天候の取得成否に依存しない**ローカル計算**です。PWA は日の出・日の入りを表示し、
    `is_night=true` のときだけ「夜間飛行」を **追加のみ** 自動ONします（`is_twilight_margin` は警告のみ）。
    Open-Meteo を直接取得した場合（BFF 不達時）は `sun_times` が付かないため、画面は行ごと非表示にします。
  - レスポンスのキーを変える場合は、PWA の `normalizeWeatherFromBff()` と同時に更新してください。
- 回帰確認（実測）: 主系の `latest_time.txt` を 3 秒遅延させたスタブに対して、
  **2.99 秒で 200 / `source=open-meteo` / `attempts=["jma-amedas:weather_timeout","open-meteo:ok"]`**。
  修正前（主系の再試行が全体予算を消費）は 9.17 秒で 5xx になっていました。
- メモリキャッシュ: 座標を小数第3位（約 100m）へ丸めたキーで
  `WEATHER_CACHE_TTL_SECONDS`（既定 120 秒）保持し、`cached=true` で返します。
- 応答例（東京都千代田区）

```json
{
  "ok": true,
  "lat": 35.7,
  "lng": 139.7,
  "source": "jma-amedas",
  "source_label": "気象庁 アメダス（東京・約 2.1km）",
  "weather": {
    "text": "曇り",
    "code": 3,
    "temperature": 14.2,
    "humidity": 62.0,
    "precipitation": 0.0,
    "wind_speed": 3.4,
    "wind_gust": null,
    "wind_direction": "北北西",
    "observed_at": "2026-11-15T10:30:00+09:00"
  },
  "station": { "id": "44166", "name": "東京", "distance_km": 2.1 },
  "notes": ["気象庁アメダスの観測所（東京）の実測値です。"],
  "attempts": ["jma-amedas:ok"],
  "cached": false,
  "stale": false,
  "elapsed_ms": 210,
  "sun_times": {
    "sunrise": "06:20",
    "sunset": "16:31",
    "is_night": false,
    "is_twilight_margin": false
  },
  "fetched_at": "2026-11-15T10:34:12+09:00"
}
```

```bash
curl -sS 'http://127.0.0.1:8000/api/weather?lat=35.7&lng=139.7'
```

| 環境変数 | 既定値 | 用途 |
|---|---|---|
| `JMA_AMEDAS_LATEST_URL` | `https://www.jma.go.jp/bosai/amedas/data/latest_time.txt` | 最新観測時刻の取得先 |
| `JMA_AMEDAS_MAP_URL` | `https://www.jma.go.jp/bosai/amedas/data/map/{ts}.json` | 全観測所の観測値（`{ts}` は 14 桁） |
| `JMA_AMEDAS_TABLE_URL` | `https://www.jma.go.jp/bosai/amedas/const/amedastable.json` | 観測所表（緯度経度・観測要素） |
| `OPEN_METEO_URL` | `https://api.open-meteo.com/v1/forecast` | 代替の取得先 |
| `WEATHER_DEADLINE_SECONDS` | `8.0` | 1 リクエストで気象取得に使う総時間の上限 |
| `WEATHER_PROVIDER_BUDGET_SECONDS` | `4.0` | 1 取得元あたりの時間予算（再試行待機を含む） |
| `WEATHER_FALLBACK_RESERVE_SECONDS` | `3.0` | 後続の取得元（代替）のために必ず残す時間 |
| `WEATHER_RETRY_ATTEMPTS` | `2` | 一時的な失敗の最大試行回数 |
| `WEATHER_RETRY_BASE_SECONDS` | `0.25` | 再試行の初期待機秒（倍々、上限 `WEATHER_RETRY_MAX_SECONDS`） |
| `WEATHER_RETRY_MAX_SECONDS` | `0.75` | 再試行待機の上限秒 |
| `WEATHER_CACHE_TTL_SECONDS` | `120` | 気象結果のキャッシュ保持秒 |
| `WEATHER_CACHE_MAX_ENTRIES` | `256` | キャッシュの最大件数 |
| `WEATHER_CACHE_PRECISION` | `3` | キャッシュキーの丸め桁（小数第3位 ≒ 100m） |
| `WEATHER_STALE_MAX_SECONDS` | `1800` | 全滅時に「参考値」として返すキャッシュの上限秒 |
| `JMA_AMEDAS_TABLE_TTL_SECONDS` | `86400` | 観測所表のキャッシュ保持秒 |

### `POST /api/parse-log`

- Content-Type: `multipart/form-data`
- フィールド名: `file`
- 許可する拡張子: `.txt`（大文字の `.TXT` も可）
- 成功時: `200` + 下記 JSON
- `.txt` 以外: `400` `{"detail": ".txt ファイルを選択してください。"}`
- `file` 未指定: `422`（FastAPI 標準）
- DJI ログとして解析できない `.txt`: `422` + 下記エラー詳細

成功レスポンスは PWA の `applyDjiLogToForm()` が期待するフラットな形です。
以下は `tests/sample_dji.txt`（実ログ v4）を解析した例です。

```json
{
  "fileName": "sample_dji.txt",
  "date": "2015-12-30",
  "takeoffTime": "04:05",
  "landingTime": "04:07",
  "durationMinutes": 2,
  "lat": 53.735879,
  "lng": -1.766518,
  "takeoffPlace": "53.735879, -1.766518"
}
```

`date` は離陸日（JST）です。`fileName` はアップロードされたファイルの
ベース名です。`lat` / `lng` は小数点以下 6 桁に丸め、`takeoffPlace` は
`"{lat:.6f}, {lng:.6f}"` 形式です。

解析できない場合、誤った飛行記録を防ぐためダミー値は返しません。

```json
{
  "detail": {
    "code": "dji_log_unreadable",
    "message": "DJIの飛行ログとして解析できませんでした。DJI Fly / DJI GO が出力した .txt ファイルを選択してください。"
  }
}
```

### curl 例

```bash
curl -sS -D - \
  -X POST \
  -F "file=@tests/sample_dji.txt;type=text/plain" \
  http://127.0.0.1:8000/api/parse-log
```

### `POST /api/export-log`

- Content-Type: `application/json`
- 成功時: `200` + Excel ファイル
  - `Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`
  - `Content-Disposition: attachment; filename="flight_record_{date}.xlsx"`
- 入力不備: `422`（FastAPI 標準）
- テンプレート欠落・生成失敗: `500` + エラーコード

リクエスト例:

```json
{
  "date": "2026-11-08",
  "operator_name": "普施 太郎",
  "registration_id": "JU1234567890",
  "purpose": "空撮",
  "location": "千葉県香取市小見川",
  "takeoff_time": "10:00",
  "landing_time": "10:15",
  "total_time": "15分",
  "safety_measures": "立入管理措置: 講じる / 飛行前点検: 全項目OK",
  "notes": "スモークテスト"
}
```

```bash
curl -sS -D flight_record_headers.txt \
  -X POST \
  -H "Content-Type: application/json" \
  --data-binary @tests/export_sample.json \
  http://127.0.0.1:8000/api/export-log \
  -o flight_record.xlsx
```

セル番地は国交省様式1「無人航空機の飛行記録」の公式テンプレートに合わせています。
帳票レイアウトを変更する場合は、`main.py` の書き込み先と
`template/flight_record_template.xlsx`、以下の対応表を合わせて更新してください。

| セル | 項目 | リクエストフィールド |
|---|---|---|
| B3 | 機体登録記号 | `registration_id` |
| B5 | 飛行年月日 | `date` |
| D5 | 操縦者氏名 | `operator_name` |
| G5 | 飛行概要 | `purpose` |
| H5 | 離陸場所 | `location` |
| I5 | 着陸場所 | `location`（離陸場所と同じ値） |
| L5 | 離陸時刻 | `takeoff_time` |
| M5 | 着陸時刻 | `landing_time` |
| O5 | 飛行時間 | `total_time` |
| Q5 | 安全措置・特記事項 | `safety_measures` / `notes`（` / ` で連結） |

`date` はファイル名にも使います。ファイル名に使えない文字は `_` に置換します。
Excel は `io.BytesIO` 上で生成し、レスポンス後はディスクに残りません。

`tests/export_sample.json` はスモークテストで使うサンプルです。手元で curl を
試す場合は、同じ内容の JSON ファイルを用意するか、`--data-binary` のパスを
`tests/export_sample.json` に合わせてください。

### `POST /api/diagnose`

飛行計画などから、Gemini による飛行前診断（プレーンテキスト）を生成します。
キーは `GEMINI_API_KEY` を使用します（[AI 飛行前診断（Gemini）の設定](#ai-飛行前診断geminiの設定)）。

リクエスト（`Content-Type: application/json`）:

```jsonc
{
  "source": "map",                 // conditions=周辺情報のみ / photo=現場写真も解析 / map=周辺地図も解析
  "flight": {
    "date": "2026-11-14",
    "takeoff_place": "千葉県香取市 小見川河川敷",
    "landing_place": "千葉県香取市 小見川河川敷",
    "lat": 35.9034, "lng": 140.5089,
    "takeoff_time": "09:00", "landing_time": "09:20",
    "duration_min": 20,
    "purpose": "橋梁点検の空撮",
    "specific_flags": ["DID", "150m", "目視外"],
    "has_clear_zone": true,
    "location_note": "住所検索の代表点です（番地・建物の中心とは限りません）。実際の離陸地点とずれる場合があります。"
  },
  "weather": {
    "text": "晴れ", "temperature": 18.5, "humidity": 55.0,
    "precipitation": 0.0, "wind_speed": 4.2, "wind_gust": 8.4,
    "safety_status": "CAUTION", "safety_label": "突風が強いため注意"
  },
  "elevation": { "ground_elevation": 5.2, "max_150m_limit": 155.2, "note": "国土地理院" },
  "regulations": { "is_did": true, "note": "DID内", "source": "国土地理院 DID2020" },
  "infrastructure": {
    "power_risk_detected": true, "power_risk_level": "high",
    "power_transmission_detected": true, "power_facility_detected": false,
    "power_nearby_detected": true, "nearby_unknown": false,
    "towers_count": 2, "lines_count": 3,
    "message": "鉄塔2件・送電線3件", "source": "overpass",
    "ground_risk_note": "第三者の物件から30m以上離れているか、配電線・電柱を確認してください。"
  },
  "drone": {
    "model_name": "DJI Mavic 3 Enterprise", "maker": "DJI",
    "weight_g": 920, "registration_no": "JU1234567890"
  },
  "pilot": {
    "license_type": "一等無人航空機操縦士",
    "license_endorsements": ["目視外飛行", "夜間飛行"]
  }
}
```

`source="photo"`（現場写真）または `source="map"`（周辺マップ）のときは
`image_base64`（data URI 可）と `image_mime_type`（`image/jpeg` / `image/png` /
`image/webp`）を指定します。写真は長辺 1200px、地図は 2 倍解像度の JPEG を想定し、
base64 で 8MB を超える入力は拒否します。`source="map"` では「地図から読み取れる
地形・道路・河川・建物密集・鉄塔/送電線・電柱・離着陸に使える空地」に触れ、
地図の解像度限界（配電線・電柱・人物・車両は写らない場合がある）を添え、
ストリートビュー・現地確認を促すようプロンプトを切り替えます。
診断文は **220〜300 文字・「・」始まりの箇条書き 4 行（気象が論点のときのみ 5 行）** に固定し、
前置き・自己紹介・「以下に示します」等の前置きは書かせません。各行は
`・総合判断: ` / `・空域: ` / `・30m・周辺: ` / `・現地確認: `（必要なら `・気象: `）で始め、
1 行 40 文字以内で文を完結させます。空域（法令）と地上・周辺リスク
（第三者から 30m 以上か、配電線・架空線・電柱、歩行者・車両、離着陸・緊急着陸スペース、
退避経路）を分けて確認するよう指示します。`flight.location_note`（座標の精度）と
`infrastructure.ground_risk_note`（30m 距離などの注意）もプロンプトに含めます。
上限（`MAX_DIAGNOSIS_TEXT_CHARS`）を超えた場合は、文字数でぶった切らず
**直近の文末（。！？改行）で切って「…」を付けます**（`_truncate_diagnosis_at_sentence`）。

レスポンス:

```json
{
  "ok": true,
  "diagnosis": "・総合判断: ...\n・突風への対策: ...\n最終判断は操縦者が行います。",
  "model": "gemini-3.5-flash-lite",
  "source": "conditions",
  "generatedAt": "2026-11-14T18:13:29+09:00"
}
```

`diagnosis` はプレーンテキストです。PWA は `textContent` で描画し、Markdown や
HTML としては解釈しません。操縦者の氏名・連絡先は受け取らず、Gemini へも
送信しません（資格区分と限定解除のみ）。

エラーは FastAPI の `detail` に `{code, message}` を返します。

| ステータス | code | 意味 |
|---|---|---|
| 503 | `ai_not_configured` | `GEMINI_API_KEY` 未設定 |
| 503 | `ai_auth_error` | キーが無効（401/403） |
| 503 | `ai_model_not_found` | `GEMINI_MODEL` が利用不可（404） |
| 503 | `ai_rate_limited` | クォータ超過（429） |
| 502 | `ai_upstream_error` | Gemini 側の 5xx・想定外ステータス |
| 502 | `ai_invalid_request` | Gemini がリクエストを拒否（400） |
| 502 | `ai_invalid_response` | 応答が JSON でない |
| 502 | `ai_empty_response` | 生成テキストが空 |
| 504 | `ai_timeout` | 接続5秒・応答30秒を超過 |
| 422 | `image_required` | `source="photo"` / `"map"` なのに画像が無い |
| 422 | `invalid_image_type` | 未対応の MIME タイプ |
| 422 | `invalid_image_data` | base64 を復号できない |
| 422 | `ai_blocked` | 安全フィルタで生成がブロックされた |
| 413 | `image_too_large` | base64 が上限（8MB）超過 |

## 解析仕様

- **日時**: `Details.start_time`（UTC aware）を JST に変換。`date` は離陸日。
- **離着陸時刻**: 離陸 = `start_time` の秒以下を切り捨て。
  着陸 = `start_time + Details.total_time` の秒以下を切り捨て。
- **飛行時間**: 表示上の離着陸 HH:MM の差（分）。日跨ぎにも対応。
  同一分に収まる短時間飛行は 1 分として扱う。
- **座標**: フレームがある場合は「GPS 使用中かつ `gps_level >= 3`」の
  最初の有効座標。フレームがない場合は `Details.latitude/longitude`。
  `0, 0` や範囲外の座標は無効として扱い、有効な座標がなければ 422。
- **フレームのフォールバック**: `frames()` が空・例外・未対応形式でも、
  Details が読めれば解析を継続する。詳細は
  [`tests/fixtures/README.md`](tests/fixtures/README.md) を参照。

### 既知の制限

- `pydjirecord 1.3.0` は手元の v4 実ログで `frames()` が 0 件になる
  （レコードヘッダ未対応）。本 BFF は Details フォールバックで動作する。
- v7〜v12 の実ログでのフレーム解析は未検証（公開サンプルが見つからないため）。
- v13 以降のフレームは `DJI_API_KEY` がないと復号できない。Details は復号可能。
- ファイルサイズ上限・認証・レート制限は未実装。
- 周辺インフラ判定は Overpass / OSM API の可用性に依存する。Overpass は
  2026年時点で混雑が常態化しており、406/タイムアウトが発生する。本 BFF は
  既定で `.fr` を先頭にした 4 ミラーを試し、全滅時のみ OSM API へフォールバックする。
  OSM API は**詳細半径のみ**を取得するため、その場合は `nearby_unknown=true` となり
  周辺 1km は未確認になる。また半径 2000m など広範囲では OSM API の取得上限
  （50,000 nodes）に達して失敗する場合がある。
- **OSM の電力設備マッピングは完全ではない**。`power=line` が未登録の地域、
  地中線、施設内の配電設備、民有地の電柱などは検出できない。`power_risk_level=none`
  や `towers_count=0` は「安全」ではなく「OSM 上に登録が無い」ことを意味する。
  変電所・発電所は参考情報であり、高さ・離隔距離・電磁干渉は現地確認が必要。
- **建物（30m）も OSM の `building=*` 登録分のみ**である。未登録の建物・塀・物置、
  relation のマルチポリゴン建物（OSM API フォールバック時）は検出できない。0 件でも
  「30m 以内に建物が無い」と断定せず、現地・ストリートビューで確認する必要がある。
- 空港等の周辺は進入表面・転移表面の上空という法令上の定義を、空港標点からの
  距離（6km / 12km）で近似した**目安**であり、法的な境界ではない。
- DID は 2020年国勢調査に基づく DID2020 の判定で、その後の市街化は反映されない。
  また GSI タイルを取得できない場合は `is_did=null`（判定不能）となり、
  特定飛行へ自動で引き上げない。

## テスト

サーバーを起動した状態で、別ターミナルから実行します。

```bash
cd drone-log-bff
./tests/smoke_test.sh
```

以下を確認し、最後に `ALL TESTS PASSED` を表示します。

1. ヘルスチェック
2. 実ログ v4 の解析（Details フォールバック、JST 変換）
3. v14 最小ログの解析（暗号化 Details の復号）
4. `.csv` の拒否（400）
5. DJI ログでない `.txt` の安全側エラー（422 / `dji_log_unreadable`）
6. `file` 未指定（422）
7. CORS プリフライト（許可オリジンのエコー / 許可外オリジンの拒否）
8. 飛行日誌 Excel の生成（セル値・Content-Type・ファイル名）
9. 周辺インフラ API の入力バリデーション（緯度91 → 422）
9b. 周辺インフラ API の空域判定（品川駅 → DID 内 / `category_min=IIB`）
10. AI 診断の入力バリデーション（`source=photo` / `source=map` で画像なし → 422 / `image_required`）
11. AI 診断の実呼び出し（Gemini / `conditions`）— `GEMINI_API_KEY` 未設定時は SKIP

`GET /api/check-infrastructure` の送電線・鉄塔は外部 API（Overpass / OSM API）へ
アクセスするため、`smoke_test.sh` では空域判定（DID / 空港）だけを確認しています。
OSM 取得と DID 判定は並列に走り、全体は 5 秒で打ち切られるため、外部 API が
混雑していても 5 秒以内に応答（または判定不能）が返ります。

外部へ接続しないユニットテスト:

```bash
.venv/bin/python -m unittest tests.test_legal tests.test_check_infrastructure tests.test_diagnose -v
.venv/bin/python tests/test_weather.py -v
DRONE_LOG_LIVE=1 .venv/bin/python -m unittest tests.test_infrastructure_live -v
```

- `tests/test_legal.py`: PNG デコード（フィルタ0〜4）・タイル座標・
  DID の 404 / 不透明 / 透明 / タイムアウト・空港距離・カテゴリー判定・
  日の出/日の入り（夜間・薄明30分・極地方の `None` 返却）
- `tests/test_check_infrastructure.py`: `power=*` のタグ分類（鉄塔・送電線・配電線・
  電柱・変電所・発電所・ノイズ除外）と `voltage` の kV 正規化、way の線分距離・
  relation の中心概算、Katori（300m内0件・416m発電所 → low）と Kawasaki
  （133m発電機・149m/66kV変電所 → medium・safety_flags 空）の再現、詳細/周辺の
  件数分離、OSM API フォールバック時の `scan_complete=false` / `nearby_unknown=true`、
  取得元の切り替え・deadline・`asyncio` の並列実行・全体タイムアウト時の安全側既定値
  （`power_unknown`）・DID だけが遅い場合の部分結果、DID 内 → ⅡB / 空港周辺 → ⅡA /
  DID 外 → Ⅰ / 判定不能 / 詳細半径内の送電線のみ（安全上）、Overpass ミラーの
  フォールバック（`.fr` 先頭）・指数バックオフ再試行（成功／打ち切り／deadline 不足時の
  スキップ）・恒久的エラーの再試行なし・キャッシュ（ヒット／TTL 失効／部分結果の短い
  TTL／キーの丸めとスキーマ版）・`sun_times` の整形と天文計算失敗時の安全側応答を検証
- `tests/test_infrastructure_live.py`: 実 API（GSI / Overpass / OSM）で品川駅・羽田・
  大雪山・Katori・Kawasaki を検証。Katori / Kawasaki は OSM のマッピング変更や
  Overpass 全滅（`nearby_unknown=true`）のときスキップする。`DRONE_LOG_LIVE=1` を
  指定したときだけ実行。
- `tests/test_weather.py`: 気象 API のオフラインテスト（`requests.get` をモック、
  一部はローカルの実 HTTP スタブ）。14 桁タイムスタンプの組み立て・観測所の選択
  （風観測所の優先／雨量計のみへの縮退）・品質フラグ付き値の除外・天候文の推定・
  Latest から前スロットへの遡り・全滅時のエラー、キャッシュ（ヒット／TTL 失効／
  参考値への縮退）、API のフォールバック（アメダス → Open-Meteo）・全滅時 503・
  座標バリデーションに加え、**取得元ごとの時間予算**（主系が遅い／接続不能でも
  代替で 200 が返る・主系のタイムアウトは再試行しない・429 は再試行する・
  全体 deadline 内で 504 を返す）・`sun_times` の付与と天文計算失敗時も 200 を維持することを検証

Gemini を呼ばないオフラインのユニットテストは `tests/test_diagnose.py` です
（`_request_gemini_text` をモックし、正常系・画像検証・エラー対応を確認）。

```bash
cd drone-log-bff
.venv/bin/python tests/test_diagnose.py -v
```

### バックアップAPIのテスト

`tests/backup_test.sh` は、本番の `data/backup.json` を壊さないよう
一時ディレクトリを `DRONE_LOG_DATA_DIR` に指定し、別ポート（既定: 8011）で
BFF を起動して検証します。

```bash
cd drone-log-bff
./tests/backup_test.sh
```

1. ファイル無しの `GET` → `{}`
2. `POST`（PII 含む）→ `200`、保存ファイルは **PII を除去した内容**（送信した生JSONと一致しない）
3. `GET` → 保存ファイルと一致、`Cache-Control: no-store`
4. （3b）旧バックアップ（PII 入りファイル）への `GET` でも PII を返さない
5. パーミッション（`data/` = 700、`backup.json` = 600）
6. 不正JSON・配列は `400`、既存バックアップは保持

最後に `ALL BACKUP TESTS PASSED` を表示します。

`sanitize_backup_payload` と `tools/cleanup_backup_pii.py`（dry-run / `--apply` / 値の非表示）は
オフラインのユニットテストで検証します。

```bash
.venv/bin/python tests/test_backup_pii.py -v
```

### 飛行記録APIのテスト

`tests/flight_records_test.sh` は一時データディレクトリ・別ポート（既定: 8012）で BFF を起動し、
`/api/flight-records` のスキーマ検証と upsert を確認します。

```bash
cd drone-log-bff
./tests/flight_records_test.sh
```

1. 空の `GET` → `records: []`
2. `pre_flight_ready`（離着陸時刻なし）→ `200` / `FLT-0001`（`inspections[].inspector` は保存時に空になる）
3. `completed` で飛行後点検なし → `422`
4. 不正な `status` → `422`
5. 点検項目が12件 → `422`
6. 同じ `flight_id` で `completed` → 1件のまま更新（点検2件）
7. `?status=pre_flight_ready` / `?status=completed` の絞り込み
8. `data/flight_records.json` の権限 `600`
9. `export-log` が `status` / `inspections` を受け入れる
10. `cancelled`（中止・理由あり / 離着陸時刻・飛行後点検なし）→ `200` / `FLT-0002`
11. `cancelled` で中止理由なし → `422`
12. `?status=cancelled` の絞り込み
13. `export-log` に `cancelled` → `422`（様式1の対象外）
14. 三層フィールド付き `POST` → `200` / PII は保存しない
15. 旧ペイロード（三層フィールドなし）→ 既定値を補完して `200`
16. `?plan_status=ready&notification_status=pending` の絞り込み
17. ストア `version=2` / 移行は冪等
18. `DELETE` 未完了（`cancelled` / `pre_flight_ready`）→ `200` / 一覧から消える / `tombstones` に記録
19. `DELETE` 完了（`completed`）→ `409`
20. `DELETE` 存在しないID → `404`
21. 削除済み `flight_id` の `POST`（upsert）→ `410`
22. 新規 `POST` → `tombstones` の番号を飛ばして `FLT-0005`

最後に「すべての flight-records テストが成功しました。」を表示します。

## CORS

`allow_credentials=False`（cookie を使わない）のうえで、以下のオリジンだけを許可します。

| 種別 | オリジン |
|---|---|
| 本番 PWA | `https://aromabird.github.io` |
| 本番 HTTPS（tailnet） | `https://mac-mini-m4.tail95f7a2.ts.net` |
| ローカル開発 | `http://localhost:<任意ポート>` / `http://127.0.0.1:<任意ポート>` / `http://[::1]:<任意ポート>` |
| Tailscale IP | `http://100.64.0.0/10` の任意 IP・任意ポート |

- `file://` で開いた場合（`Origin: null`）は許可されません。ローカル確認は
  `python3 -m http.server` を使ってください。
- 別の LAN IP（例: `http://192.168.1.20:8811`）から配信する場合は、
  `main.py` の `CORS_ALLOW_ORIGIN_REGEX` にそのオリジンを追加してください。
- 許可外オリジンのプリフライトは `400` を返し、`Access-Control-Allow-Origin` は付きません。
- **Chrome の Private Network Access (PNA)**: 公開 HTTPS の
  `https://aromabird.github.io` から Tailscale の `100.64.0.0/10` へ fetch すると、
  Chrome は「local address space」へのアクセスとして追加のプリフライトを送ります。
  本 BFF は `CORSMiddleware(allow_private_network=True)` により、許可オリジンへ
  `Access-Control-Allow-Private-Network: true` を返します（プリフライトは 200）。
  この設定が無いと PWA は `Failed to fetch` になります。
- Chrome 142 以降の **Local Network Access (LNA)** では、公開 HTTPS ページから
  ローカルネットワークへ接続する際に**ユーザーの許可プロンプト**が表示されます。
  ヘッダだけでは権限は付与されないため、初回は「許可」を選んでください。
  Safari や `http://localhost` のローカルプレビューではプロンプトは出ません。

## ファイル構成

```text
drone-log-bff/
├── main.py
├── legal.py                   # DID（地理院タイル）/ 空港周辺の判定・カテゴリー下限・日の出/日の入り
├── requirements.txt
├── .gitignore
├── README.md
├── template/
│   └── flight_record_template.xlsx  # 国交省様式1の公式Excelテンプレート
├── assets/
│   └── airports_jp.json       # 日本の主要空港108件（OurAirports / public domain）
├── tools/
│   ├── build_airports_json.py # airports_jp.json の再生成
│   └── cleanup_backup_pii.py  # 既存 backup.json の個人情報を除去（既定 dry-run）
├── data/                      # 実行時に自動作成（.gitignore / 0700）
│   ├── backup.json            # PWAのlocalStorageバックアップ（0600）
│   └── flight_records.json    # status付き飛行記録（0600 / 最大5000件）
└── tests/
    ├── sample_dji.txt          # 実ログ v4（Details フォールバック検証）
    ├── invalid_dji.txt         # 解析失敗の検証
    ├── export_sample.json      # export-log のリクエスト例
    ├── smoke_test.sh
    ├── backup_test.sh          # バックアップAPI（一時データディレクトリ・PII 除去）
    ├── flight_records_test.sh  # /api/flight-records（status・点検13項目）
    ├── test_backup_pii.py      # sanitize_backup_payload と cleanup_backup_pii.py の単体テスト
    ├── test_legal.py           # DID / 空港判定のオフラインテスト
    ├── test_infrastructure_live.py  # 実 API テスト（DRONE_LOG_LIVE=1）
    └── fixtures/
        ├── README.md           # 出典・ライセンス・期待値
        └── minimal_v14.txt     # v14 最小ログ（Details 復号検証）
```

## ライセンス表記

テスト用ログの出典とライセンスは
[`tests/fixtures/README.md`](tests/fixtures/README.md) に記載しています。
`pydjirecord` は MIT ライセンス、`astral` は Apache License 2.0 です。
