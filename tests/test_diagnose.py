"""`POST /api/diagnose` のオフラインテスト。

Gemini API へは接続せず、HTTP 呼び出しと応答解析だけを検証する。
実行: `.venv/bin/python tests/test_diagnose.py -v`
"""

from __future__ import annotations

import base64
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402

client = TestClient(main.app)

PNG_BASE64 = base64.b64encode(
    base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/"
        "q842ZQAAAABJRU5ErkJggg=="
    )
).decode("ascii")

BASE_PAYLOAD = {
    "source": "conditions",
    "flight": {
        "date": "2026-11-14",
        "takeoff_place": "千葉県香取市小見川",
        "landing_place": "千葉県香取市小見川",
        "lat": 35.9,
        "lng": 140.5,
        "takeoff_time": "09:00",
        "landing_time": "09:20",
        "duration_min": 20,
        "purpose": "空撮",
        "specific_flags": ["DID", "150m"],
        "has_clear_zone": True,
    },
    "weather": {
        "text": "晴れ",
        "temperature": 18.5,
        "humidity": 55.0,
        "precipitation": 0.0,
        "wind_speed": 4.2,
        "wind_gust": 7.8,
        "safety_status": "CAUTION",
        "safety_label": "突風に注意",
    },
    "elevation": {
        "ground_elevation": 12.3,
        "max_150m_limit": 162.3,
        "note": "国土地理院の標高データ",
    },
    "regulations": {
        "is_did": True,
        "note": "人口集中地区（DID）内",
        "source": "国土地理院 地理院タイル（DID2020）",
    },
    "infrastructure": {
        "power_risk_detected": True,
        "towers_count": 2,
        "lines_count": 3,
        "message": "鉄塔2件・送電線3件",
        "source": "osm-api",
    },
    "drone": {
        "model_name": "DJI Mavic 3 Enterprise",
        "maker": "DJI",
        "weight_g": 920,
        "registration_no": "JU1234567890",
    },
    "pilot": {
        "license_type": "一等無人航空機操縦士",
        "license_endorsements": ["目視外飛行", "夜間飛行"],
    },
}


class FakeResponse:
    """requests.post の戻り値を模した最小オブジェクト。"""

    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self) -> dict:
        return self._payload


def detail_code(response) -> str:
    return response.json().get("detail", {}).get("code", "")


class DiagnoseEndpointTest(unittest.TestCase):
    """正常系と入力検証。"""

    def test_conditions_success(self) -> None:
        captured: dict = {}

        def fake_gemini(prompt, image_base64, image_mime_type):
            captured["prompt"] = prompt
            captured["image"] = image_base64
            return "・総合判断: 飛行可能です。\n・突風7.8m/sに注意。"

        with patch.object(main, "GEMINI_API_KEY", "test-key"), \
                patch.object(main, "_request_gemini_text", side_effect=fake_gemini):
            response = client.post("/api/diagnose", json=BASE_PAYLOAD)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["source"], "conditions")
        self.assertEqual(body["model"], main.GEMINI_MODEL)
        self.assertIn("総合判断", body["diagnosis"])
        self.assertIn("generatedAt", body)
        self.assertEqual(captured["image"], "")
        self.assertIn("千葉県香取市小見川", captured["prompt"])
        self.assertIn("突風: 7.8m/s", captured["prompt"])
        self.assertIn("DID判定: DID内", captured["prompt"])
        self.assertIn("鉄塔数: 2件", captured["prompt"])
        self.assertIn("添付画像: なし", captured["prompt"])
        # 地上・周辺リスク（30m距離・配電線・ストリートビュー）の確認を必ず含める。
        self.assertIn("30m", captured["prompt"])
        self.assertIn("配電線", captured["prompt"])
        self.assertIn("ストリートビュー", captured["prompt"])
        self.assertIn("離着陸", captured["prompt"])
        self.assertIn("AI診断は補助", captured["prompt"])

    def test_ground_risk_and_location_note_are_reflected(self) -> None:
        captured: dict = {}

        def fake_gemini(prompt, image_base64, image_mime_type):
            captured["prompt"] = prompt
            return "・総合判断: 現地確認が必要です。"

        payload = dict(BASE_PAYLOAD)
        payload["flight"] = dict(BASE_PAYLOAD["flight"])
        payload["flight"]["location_note"] = "住所検索の結果が入力住所と一致していません。"
        payload["infrastructure"] = dict(BASE_PAYLOAD["infrastructure"])
        payload["infrastructure"]["ground_risk_note"] = (
            "第三者の物件から30m以上離れているか、配電線・電柱を確認してください。"
        )

        with patch.object(main, "GEMINI_API_KEY", "test-key"), \
                patch.object(main, "_request_gemini_text", side_effect=fake_gemini):
            response = client.post("/api/diagnose", json=payload)

        self.assertEqual(response.status_code, 200, response.text)
        prompt = captured["prompt"]
        self.assertIn("位置の精度: 住所検索の結果が入力住所と一致していません。", prompt)
        self.assertIn("地上・周辺リスクの注意: 第三者の物件から30m以上", prompt)

    def test_new_power_scan_fields_are_accepted_and_reflected(self) -> None:
        captured: dict = {}

        def fake_gemini(prompt, image_base64, image_mime_type):
            captured["prompt"] = prompt
            return "・総合判断: 変電所のため現地確認が必要です。"

        payload = dict(BASE_PAYLOAD)
        payload["infrastructure"] = {
            "power_risk_detected": False,
            "power_risk_level": "medium",
            "power_transmission_detected": False,
            "power_facility_detected": True,
            "power_nearby_detected": True,
            "nearby_unknown": False,
            "power_unknown": False,
            "towers_count": 0,
            "lines_count": 0,
            "power_scan": {
                "detail_radius_m": 300,
                "scan_radius_m": 1000,
                "scan_complete": True,
                "risk_level": "medium",
                "within_detail": {
                    "substations": 1,
                    "generators": 1,
                },
                "within_scan": {
                    "towers": 1,
                    "substations": 1,
                    "generators": 2,
                },
                "nearest": [
                    {
                        "kind": "substation",
                        "osm_type": "node",
                        "distance_m": 149,
                        "within_detail": True,
                        "voltage_kv": 66.0,
                    }
                ],
            },
            "message": "半径300m以内に変電所1件を検知しました（参考）。",
            "source": "overpass",
        }

        with patch.object(main, "GEMINI_API_KEY", "test-key"), \
                patch.object(main, "_request_gemini_text", side_effect=fake_gemini):
            response = client.post("/api/diagnose", json=payload)

        self.assertEqual(response.status_code, 200, response.text)
        prompt = captured["prompt"]
        self.assertIn("周辺インフラ: 中リスク", prompt)
        self.assertIn("リスク段階: medium", prompt)
        self.assertIn("変電所・発電所: あり", prompt)
        self.assertIn("周辺1kmの走査: 確認済み", prompt)

    def test_building_proximity_is_reflected_in_prompt(self) -> None:
        captured: dict = {}

        def fake_gemini(prompt, image_base64, image_mime_type):
            captured["prompt"] = prompt
            return "・総合判断: 建物との離隔距離を確認してください。"

        payload = dict(BASE_PAYLOAD)
        payload["infrastructure"] = {
            "power_risk_detected": False,
            "power_risk_level": "none",
            "nearby_buildings_30m_count": 2,
            "nearest_building_30m_m": 12,
            "buildings_30m_unknown": False,
            "message": "半径30m以内に建物2件を検知しました。",
            "source": "overpass",
        }

        with patch.object(main, "GEMINI_API_KEY", "test-key"), \
                patch.object(main, "_request_gemini_text", side_effect=fake_gemini):
            response = client.post("/api/diagnose", json=payload)

        self.assertEqual(response.status_code, 200, response.text)
        prompt = captured["prompt"]
        self.assertIn("30m以内の建物: 2件（最寄り約12m）", prompt)
        self.assertIn("建物の自動検出はOSMに登録されたbuilding=*のみ", prompt)

    def test_zero_power_counts_are_not_reported_as_no_anomaly(self) -> None:
        captured: dict = {}

        def fake_gemini(prompt, image_base64, image_mime_type):
            captured["prompt"] = prompt
            return "・総合判断: 現地確認が必要です。"

        payload = dict(BASE_PAYLOAD)
        payload["infrastructure"] = {
            "power_risk_detected": False,
            "towers_count": 0,
            "lines_count": 0,
            "message": "OSM上は半径300m以内に鉄塔・送電線の登録が0件でした。",
            "source": "osm-api",
        }

        with patch.object(main, "GEMINI_API_KEY", "test-key"), \
                patch.object(main, "_request_gemini_text", side_effect=fake_gemini):
            response = client.post("/api/diagnose", json=payload)

        self.assertEqual(response.status_code, 200, response.text)
        prompt = captured["prompt"]
        self.assertIn("周辺インフラ: OSM上は0件", prompt)
        self.assertNotIn("周辺インフラ: 異常なし", prompt)

    def test_photo_success_passes_inline_image(self) -> None:
        captured: dict = {}

        def fake_gemini(prompt, image_base64, image_mime_type):
            captured["prompt"] = prompt
            captured["image"] = image_base64
            captured["mime"] = image_mime_type
            return "・写真右上に電線。進入経路を変更してください。"

        payload = dict(BASE_PAYLOAD)
        payload["source"] = "photo"
        payload["image_base64"] = "data:image/png;base64," + PNG_BASE64
        payload["image_mime_type"] = "image/png"

        with patch.object(main, "GEMINI_API_KEY", "test-key"), \
                patch.object(main, "_request_gemini_text", side_effect=fake_gemini):
            response = client.post("/api/diagnose", json=payload)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["source"], "photo")
        self.assertEqual(captured["image"], PNG_BASE64)
        self.assertEqual(captured["mime"], "image/png")
        self.assertIn("添付写真: 離陸地点周辺", captured["prompt"])

    def test_photo_requires_image(self) -> None:
        payload = dict(BASE_PAYLOAD)
        payload["source"] = "photo"
        with patch.object(main, "GEMINI_API_KEY", "test-key"):
            response = client.post("/api/diagnose", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(detail_code(response), "image_required")

    def test_map_success_passes_inline_image(self) -> None:
        captured: dict = {}

        def fake_gemini(prompt, image_base64, image_mime_type):
            captured["prompt"] = prompt
            captured["image"] = image_base64
            captured["mime"] = image_mime_type
            return "・総合判断: 周辺に建物密集。・河川沿いの進入経路に注意。"

        payload = dict(BASE_PAYLOAD)
        payload["source"] = "map"
        payload["image_base64"] = "data:image/jpeg;base64," + PNG_BASE64
        payload["image_mime_type"] = "image/jpeg"

        with patch.object(main, "GEMINI_API_KEY", "test-key"), \
                patch.object(main, "_request_gemini_text", side_effect=fake_gemini):
            response = client.post("/api/diagnose", json=payload)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["source"], "map")
        self.assertEqual(captured["image"], PNG_BASE64)
        self.assertEqual(captured["mime"], "image/jpeg")
        self.assertIn("地図（国土地理院タイル）", captured["prompt"])
        self.assertIn("添付地図から読み取れる地形", captured["prompt"])

    def test_map_requires_image(self) -> None:
        payload = dict(BASE_PAYLOAD)
        payload["source"] = "map"
        with patch.object(main, "GEMINI_API_KEY", "test-key"):
            response = client.post("/api/diagnose", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(detail_code(response), "image_required")
        self.assertIn("周辺地図", response.json()["detail"]["message"])

    def test_unknown_source_is_rejected(self) -> None:
        payload = dict(BASE_PAYLOAD)
        payload["source"] = "drone-selfie"
        with patch.object(main, "GEMINI_API_KEY", "test-key"):
            response = client.post("/api/diagnose", json=payload)
        self.assertEqual(response.status_code, 422)

    def test_rejects_unsupported_mime(self) -> None:
        payload = dict(BASE_PAYLOAD)
        payload["source"] = "photo"
        payload["image_base64"] = PNG_BASE64
        payload["image_mime_type"] = "image/gif"
        with patch.object(main, "GEMINI_API_KEY", "test-key"):
            response = client.post("/api/diagnose", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(detail_code(response), "invalid_image_type")

    def test_rejects_broken_base64(self) -> None:
        payload = dict(BASE_PAYLOAD)
        payload["source"] = "photo"
        payload["image_base64"] = "not-valid-base64!!"
        payload["image_mime_type"] = "image/jpeg"
        with patch.object(main, "GEMINI_API_KEY", "test-key"):
            response = client.post("/api/diagnose", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(detail_code(response), "invalid_image_data")

    def test_without_api_key_returns_503(self) -> None:
        with patch.object(main, "GEMINI_API_KEY", ""):
            response = client.post("/api/diagnose", json=BASE_PAYLOAD)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(detail_code(response), "ai_not_configured")

    def test_timeout_maps_to_504(self) -> None:
        with patch.object(main, "GEMINI_API_KEY", "test-key"), \
                patch.object(main.requests, "post", side_effect=main.requests.Timeout):
            response = client.post("/api/diagnose", json=BASE_PAYLOAD)
        self.assertEqual(response.status_code, 504)
        self.assertEqual(detail_code(response), "ai_timeout")

    def test_rate_limit_maps_to_503(self) -> None:
        with patch.object(main, "GEMINI_API_KEY", "test-key"), \
                patch.object(main.requests, "post", return_value=FakeResponse(429)):
            response = client.post("/api/diagnose", json=BASE_PAYLOAD)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(detail_code(response), "ai_rate_limited")

    def test_empty_candidates_maps_to_502(self) -> None:
        with patch.object(main, "GEMINI_API_KEY", "test-key"), \
                patch.object(main.requests, "post", return_value=FakeResponse(200, {})):
            response = client.post("/api/diagnose", json=BASE_PAYLOAD)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(detail_code(response), "ai_empty_response")

    def test_success_payload_from_gemini(self) -> None:
        payload = {
            "candidates": [
                {"content": {"parts": [{"text": "・OK"}, {"text": "です。"}]}}
            ]
        }
        with patch.object(main, "GEMINI_API_KEY", "test-key"), \
                patch.object(main.requests, "post", return_value=FakeResponse(200, payload)):
            response = client.post("/api/diagnose", json=BASE_PAYLOAD)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["diagnosis"], "・OKです。")

    def test_safety_block_returns_422(self) -> None:
        payload = {"promptFeedback": {"blockReason": "SAFETY"}}
        with patch.object(main, "GEMINI_API_KEY", "test-key"), \
                patch.object(main.requests, "post", return_value=FakeResponse(200, payload)):
            response = client.post("/api/diagnose", json=BASE_PAYLOAD)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(detail_code(response), "ai_blocked")


class DiagnosisTruncateTest(unittest.TestCase):
    """診断文の切り詰めは文末で行い、文を途中で欠かない。"""

    def test_short_text_is_returned_as_is(self) -> None:
        text = "・総合判断: 飛行可能です。"
        self.assertEqual(main._truncate_diagnosis_at_sentence(text, 2000), text)

    def test_cuts_at_sentence_boundary(self) -> None:
        text = "・" + "あ" * 28 + "。" + "い" * 60
        out = main._truncate_diagnosis_at_sentence(text, 40)
        self.assertTrue(out.endswith("…"), out)
        self.assertIn("。", out)
        # 文末（。）の直後で切れているため、文が途中で欠けない
        self.assertEqual(out, "・" + "あ" * 28 + "。…")

    def test_falls_back_to_hard_limit_without_boundary(self) -> None:
        out = main._truncate_diagnosis_at_sentence("あ" * 100, 30)
        self.assertEqual(out, "あ" * 30 + "…")

    def test_prompt_asks_for_four_bullets_without_preface(self) -> None:
        prompt = main._build_diagnosis_prompt(main.DiagnoseRequest(**BASE_PAYLOAD), False)
        self.assertIn("・総合判断: ", prompt)
        self.assertIn("・空域: ", prompt)
        self.assertIn("・30m・周辺: ", prompt)
        self.assertIn("・現地確認: ", prompt)
        self.assertIn("前置き・自己紹介", prompt)
        self.assertIn("途中で切れた文や言い直しを残さない", prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)




