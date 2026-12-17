"""段階C: /api/backup の PII 除去（sanitize_backup_payload）と掃除ツールのテスト。

実行: `.venv/bin/python tests/test_backup_pii.py -v`
（HTTP 経由の保存・取得は tests/backup_test.sh が実サーバーで検証する）
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main  # noqa: E402


class SanitizeBackupPayloadTest(unittest.TestCase):
    def test_removes_pii_keys_and_inspector_entry(self) -> None:
        db = {
            "pilots": [
                {
                    "pilotId": "PLT-0001",
                    "name": "山田 太郎",
                    "licenseNo": "LIC-123",
                    "contact": "090-0000-0000",
                    "licenseType": "一等",
                }
            ],
            "insurances": [{"insuranceId": "INSR-0001", "company": "A社", "policyNo": "POL-999"}],
            "flights": [
                {
                    "flightId": "FLT-0001",
                    "pilotSnapshot": {"pilotId": "PLT-0001", "name": "山田 太郎", "licenseNo": "LIC-123"},
                    "insuranceSnapshot": {"insuranceId": "INSR-0001", "policyNo": "POL-999"},
                }
            ],
            "inspections": [
                {"inspectionId": "INS-0001", "type": "飛行前", "inspector": "山田 太郎"}
            ],
            "drones": [{"droneId": "DRN-0001", "modelName": "テスト機"}],
        }
        payload = {
            "drone-log:mock:v1": json.dumps(db, ensure_ascii=False),
            "drone-log:inspector": "山田 太郎",
            "drone-log:last-pilot": "PLT-0001",
            "drone-log:bff-base-url:v1": "https://example.ts.net",
        }
        sanitized = main.sanitize_backup_payload(payload)

        self.assertNotIn("drone-log:inspector", sanitized)
        self.assertEqual(sanitized["drone-log:last-pilot"], "PLT-0001")
        self.assertEqual(sanitized["drone-log:bff-base-url:v1"], "https://example.ts.net")

        restored = json.loads(sanitized["drone-log:mock:v1"])
        self.assertEqual(restored["pilots"], [{"pilotId": "PLT-0001", "licenseType": "一等"}])
        self.assertEqual(restored["insurances"], [{"insuranceId": "INSR-0001", "company": "A社"}])
        self.assertEqual(restored["flights"][0]["pilotSnapshot"], {"pilotId": "PLT-0001"})
        self.assertEqual(restored["flights"][0]["insuranceSnapshot"], {"insuranceId": "INSR-0001"})
        self.assertNotIn("inspector", restored["inspections"][0])
        self.assertEqual(restored["drones"], [{"droneId": "DRN-0001", "modelName": "テスト機"}])

        text = json.dumps(sanitized, ensure_ascii=False)
        for secret in ("LIC-123", "POL-999", "090-0000-0000", "山田"):
            self.assertNotIn(secret, text)

        # 入力は変更しない
        self.assertIn("LIC-123", payload["drone-log:mock:v1"])
        self.assertEqual(payload["drone-log:inspector"], "山田 太郎")

    def test_tolerates_non_json_and_broken_values(self) -> None:
        self.assertEqual(
            main.sanitize_backup_payload({"drone-log:x": "{broken"}),
            {"drone-log:x": "{broken"},
        )
        self.assertEqual(main.sanitize_backup_payload({}), {})
        # JSON 配列の値も再帰的に除去する
        value = json.dumps([{"name": "x", "keep": 1}])
        self.assertEqual(json.loads(main.sanitize_backup_payload({"k": value})["k"]), [{"keep": 1}])


class CleanupToolTest(unittest.TestCase):
    script = ROOT / "tools" / "cleanup_backup_pii.py"

    def _run(self, data_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["DRONE_LOG_DATA_DIR"] = str(data_dir)
        return subprocess.run(
            [sys.executable, str(self.script), *args],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _write_backup(self, data_dir: Path) -> Path:
        data_dir.mkdir(parents=True, exist_ok=True)
        path = data_dir / "backup.json"
        db = {"pilots": [{"pilotId": "PLT-0001", "name": "山田 太郎", "licenseNo": "LIC-123"}]}
        payload = {
            "drone-log:mock:v1": json.dumps(db, ensure_ascii=False),
            "drone-log:inspector": "山田 太郎",
            "drone-log:last-pilot": "PLT-0001",
        }
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_dry_run_does_not_modify_and_hides_values(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        path = self._write_backup(tmp)
        before = path.read_text(encoding="utf-8")

        result = self._run(tmp)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        self.assertIn("PII キーを", result.stdout)
        for secret in ("LIC-123", "山田"):
            self.assertNotIn(secret, result.stdout)
            self.assertNotIn(secret, result.stderr)

    def test_apply_removes_pii_and_keeps_backup_copy(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        path = self._write_backup(tmp)

        result = self._run(tmp, "--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        sanitized = json.loads(path.read_text(encoding="utf-8"))
        self.assertNotIn("drone-log:inspector", sanitized)
        self.assertEqual(sanitized["drone-log:last-pilot"], "PLT-0001")
        restored = json.loads(sanitized["drone-log:mock:v1"])
        self.assertEqual(restored["pilots"], [{"pilotId": "PLT-0001"}])
        text = path.read_text(encoding="utf-8")
        for secret in ("LIC-123", "山田"):
            self.assertNotIn(secret, text)

        backups = list(tmp.glob("backup.json.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_missing_file_is_reported(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        result = self._run(tmp)
        self.assertEqual(result.returncode, 1)
        self.assertIn("対象ファイルがありません", result.stdout)


if __name__ == "__main__":
    unittest.main()

