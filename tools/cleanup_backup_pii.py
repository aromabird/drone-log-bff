#!/usr/bin/env python3
"""既存の data/backup.json から個人情報（PII）を除去するメンテナンス用スクリプト。

段階C（backup PII 整合）の一環。0.8.0 以降の BFF は POST / GET で PII を除去するが、
それ以前に保存されたファイルには PII が残っているため、明示的に掃除する。

使い方::

    python3 tools/cleanup_backup_pii.py           # dry-run（既定・ファイルは変更しない）
    python3 tools/cleanup_backup_pii.py --apply   # 除去して上書き

``--apply`` でも退避コピー（.bak）は作らない（コピーに PII が残るため）。
代わりに除去件数と変更前後の sha256 を記録として出力する。

値は出力しない（キー名と件数・ハッシュのみ表示する）。
保存先は環境変数 ``DRONE_LOG_DATA_DIR``（既定は BFF の ``./data``）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main  # noqa: E402


def count_pii_keys(payload: dict[str, Any]) -> dict[str, int]:
    """除去対象のキーの出現回数を数える（値は読まない・返さない）。"""

    counts: dict[str, int] = {}

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            for key, value in node.items():
                if key in main.BACKUP_PII_KEYS:
                    counts[key] = counts.get(key, 0) + 1
                walk(value)

    for key, value in (payload or {}).items():
        if key in main.BACKUP_PII_DROP_KEYS:
            counts[key] = counts.get(key, 0) + 1
            continue
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except (ValueError, TypeError):
                continue
            if isinstance(parsed, (dict, list)):
                walk(parsed)
    return counts


def main_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="data/backup.json から個人情報（PII）を除去する（既定は dry-run）。"
    )
    parser.add_argument("--apply", action="store_true", help="実際に除去して上書き保存する")
    parser.add_argument("--path", type=Path, default=main.BACKUP_PATH, help="対象ファイル")
    args = parser.parse_args(argv)

    path: Path = args.path
    if not path.is_file():
        print(f"対象ファイルがありません: {path}")
        return 1

    raw = path.read_text(encoding="utf-8")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        print("ERROR: JSON として読み込めませんでした（ファイルは変更していません）。")
        return 1
    if not isinstance(payload, dict):
        print("ERROR: backup.json の形式が不正です（dict ではありません）。")
        return 1

    counts = count_pii_keys(payload)
    total = sum(counts.values())
    summary = ", ".join(f"{key}={count}" for key, count in sorted(counts.items()))
    print(f"対象: {path}")
    if not total:
        print("PII キーは見つかりませんでした（変更は不要です）。")
        return 0
    print(f"PII キーを {total} 件検出: {summary}")

    sanitized = main.sanitize_backup_payload(payload)
    before_sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if not args.apply:
        print(f"変更前 sha256: {before_sha}")
        print("dry-run のためファイルは変更していません。--apply で除去します。")
        return 0

    out_text = json.dumps(sanitized, ensure_ascii=False, separators=(",", ":"))
    after_sha = hashlib.sha256(out_text.encode("utf-8")).hexdigest()
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(out_text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    print(f"除去しました（退避コピーは作成しません）。")
    print(f"除去件数: {total} 件 / 変更前 sha256: {before_sha} / 変更後 sha256: {after_sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main_cli())
