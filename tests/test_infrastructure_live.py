"""`GET /api/check-infrastructure` の実 API テスト（任意実行）。

Overpass API / OSM API と国土地理院タイルへ実際にアクセスするため、既定では
スキップする。OSM の電力設備マッピングは完全ではないため、Katori / Kawasaki は
「周辺未確認」または「登録なし」の場合にスキップし、マッピング変更で壊れない
ようにしている。
実行: `DRONE_LOG_LIVE=1 .venv/bin/python tests/test_infrastructure_live.py -v`
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402

client = TestClient(main.app)

LIVE = os.getenv("DRONE_LOG_LIVE") == "1"
WHY = "DRONE_LOG_LIVE=1 を指定したときだけ実行します（実 API へ接続）"

SHINAGAWA = {"lat": 35.6284, "lon": 139.7387}  # 品川駅（DID 内）
HANEDA = {"lat": 35.5494, "lon": 139.7798}  # 羽田空港の敷地内
DAISETSUZAN = {"lat": 43.66, "lon": 142.85}  # 大雪山（DID 外・空港から遠い）
KATORI = {"lat": 35.858913, "lon": 140.613144}  # 香取（300m内0件・1km内に発電所）
KAWASAKI = {"lat": 35.5703003, "lon": 139.6640855}  # 川崎（変電所・発電機）


@unittest.skipUnless(LIVE, WHY)
class LiveInfrastructureTests(unittest.TestCase):
    def _get(self, params: dict, radius: int = 300) -> dict:
        response = client.get(
            "/api/check-infrastructure", params={**params, "radius": radius}
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_shinagawa_is_did_and_specific_flight(self) -> None:
        body = self._get(SHINAGAWA)

        self.assertTrue(body["is_did"], body)
        self.assertEqual(body["did_source"], "gsi-did2020")
        self.assertIn("did", [flag["key"] for flag in body["legal_flags"]])
        self.assertTrue(body["is_specific_flight"])
        self.assertEqual(body["specific_flight_basis"], "legal")
        self.assertEqual(body["category_min"], "IIB")
        self.assertLess(body["elapsed_ms"], 9000)
        # 建物（30m）の項目は常に返す（旧クライアントは無視できる追加項目）。
        self.assertIn("nearby_buildings_30m_count", body)
        self.assertIn("nearest_building_30m_m", body)
        self.assertIn("buildings_30m_unknown", body)

    def test_haneda_is_airport_vicinity(self) -> None:
        body = self._get(HANEDA)

        self.assertTrue(body["is_airport_vicinity"], body)
        self.assertEqual(body["airport"]["icao"], "RJTT")
        self.assertLessEqual(body["airport"]["distance_m"], 6000)
        self.assertEqual(body["category_min"], "IIA")

    def test_rural_point_is_category_one(self) -> None:
        body = self._get(DAISETSUZAN, radius=100)

        self.assertFalse(body["is_did"], body)
        self.assertFalse(body["is_airport_vicinity"])
        self.assertFalse(body["is_specific_flight"])
        self.assertEqual(body["category_min"], "I")
        self.assertFalse(body["legal_unknown"])
        if body["nearby_unknown"]:
            self.skipTest("Overpass が使えず周辺1kmを走査できなかった")
        self.assertEqual(body["power_scan"]["scan_radius_m"], 1000)

    def test_katori_reports_nearby_power_facility(self) -> None:
        body = self._get(KATORI)

        self.assertIn("power_scan", body)
        if body["nearby_unknown"]:
            self.skipTest("Overpass が使えず周辺1kmを走査できなかった")
        if body["power_risk_level"] == "none":
            self.skipTest("OSM に Katori 周辺の電力設備が登録されていない")
        # 現在の OSM では300m以内の鉄塔・送電線は0件。将来マッピングが
        # 追加された場合に備え、low のときだけ0件を厳密に確認する。
        if body["power_risk_level"] == "low":
            self.assertEqual(body["towers_count"], 0)
            self.assertEqual(body["lines_count"], 0)
        self.assertTrue(body["power_nearby_detected"])
        self.assertTrue(body["power_scan"]["nearest"])
        self.assertIn(body["power_risk_level"], {"low", "medium", "high"})
        self.assertNotIn("異常なし", body["message"])

    def test_kawasaki_reports_facility_without_auto_escalation(self) -> None:
        body = self._get(KAWASAKI)

        self.assertIn("power_scan", body)
        if body["nearby_unknown"]:
            self.skipTest("Overpass が使えず周辺1kmを走査できなかった")
        if body["power_risk_level"] == "none":
            self.skipTest("OSM に Kawasaki 周辺の電力設備が登録されていない")
        self.assertTrue(body["power_nearby_detected"])
        self.assertTrue(body["power_scan"]["nearest"])
        self.assertNotIn("異常なし", body["message"])
        # 変電所・発電機のみでは safety_flags に自動で引き上げない。
        if body["power_risk_level"] != "high":
            self.assertNotIn(
                "power", [flag["key"] for flag in body["safety_flags"]]
            )


if __name__ == "__main__":
    unittest.main()
