"""`GET /api/check-infrastructure` のオフラインテスト。

OSM API / Overpass API へは接続せず、電力設備の分類・距離計算・詳細半径と
周辺スキャン半径の分離・取得元の切り替え・総処理時間の上限を検証する。
実行: `.venv/bin/python tests/test_check_infrastructure.py -v`
"""

from __future__ import annotations

import asyncio
import math
import sys
import time
import unittest
from datetime import datetime
from pathlib import Path
from typing import Iterator, cast
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import requests  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402

client = TestClient(main.app)

LAT = 35.681236
LON = 139.767125
KATORI = (35.858913, 140.613144)
KAWASAKI = (35.5703003, 139.6640855)


def offset(lat: float, lon: float, north_m: float, east_m: float) -> tuple[float, float]:
    """中心から北・東へメートル指定で移動した座標（テスト用の近似）。"""

    lat2 = lat + north_m / 111_320.0
    lon2 = lon + east_m / (111_320.0 * math.cos(math.radians(lat)))
    return lat2, lon2


def node(
    node_id: int,
    lat: float,
    lon: float,
    tags: dict[str, str],
) -> dict:
    return {"type": "node", "id": node_id, "lat": lat, "lon": lon, "tags": tags}


def katori_payload() -> dict:
    """Katori: 詳細300m内は0件、463mに発電所（power=plant）。"""

    lat, lon = offset(*KATORI, 463, 0)
    return {
        "elements": [
            node(1001, lat, lon, {"power": "plant", "name": "Katori Solar"}),
        ]
    }


def kawasaki_payload() -> dict:
    """Kawasaki: 133mに発電機、149mに66kV変電所、608mに鉄塔。"""

    gen_lat, gen_lon = offset(*KAWASAKI, 133, 0)
    sub_lat, sub_lon = offset(*KAWASAKI, 100, 110)
    tower_lat, tower_lon = offset(*KAWASAKI, 600, 100)
    return {
        "elements": [
            node(
                2001,
                gen_lat,
                gen_lon,
                {"power": "generator", "name": "Kawasaki Generator"},
            ),
            node(
                2002,
                sub_lat,
                sub_lon,
                {
                    "power": "substation",
                    "name": "Kawasaki Traction Substation",
                    "voltage": "66000",
                },
            ),
            node(2003, tower_lat, tower_lon, {"power": "tower"}),
        ]
    }


def make_counts(**kwargs: int) -> main.PowerCounts:
    return main.PowerCounts(**kwargs)


def make_scan(
    *,
    risk: str = "none",
    detail: main.PowerCounts | None = None,
    scan: main.PowerCounts | None = None,
    complete: bool = True,
    detail_radius: int = 300,
    scan_radius: int = 1000,
    nearest: list[main.PowerFeature] | None = None,
    building_count: int = 0,
    nearest_building: int | None = None,
    buildings_unknown: bool = False,
) -> main.PowerScan:
    detail_counts = detail or make_counts()
    return main.PowerScan(
        detail_radius_m=detail_radius,
        scan_radius_m=scan_radius,
        scan_complete=complete,
        risk_level=risk,  # type: ignore[arg-type]
        within_detail=detail_counts,
        within_scan=scan or detail_counts,
        nearest=nearest or [],
        nearby_buildings_30m_count=building_count,
        nearest_building_30m_m=nearest_building,
        buildings_30m_unknown=buildings_unknown,
    )


# 中心から数百m以内に鉄塔1基・送電線1本がある最小の OSM XML。
OSM_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6">
  <node id="1" lat="35.681300" lon="139.767200"><tag k="power" v="tower"/></node>
  <node id="2" lat="35.681400" lon="139.767300"/>
  <node id="3" lat="35.681500" lon="139.767400"/>
  <way id="10"><nd ref="2"/><nd ref="3"/><tag k="power" v="line"/></way>
</osm>
"""

OSM_XML_FACILITY = b"""<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6">
  <node id="11" lat="35.571495" lon="139.664086">
    <tag k="power" v="generator"/></node>
  <node id="12" lat="35.571198" lon="139.665192">
    <tag k="power" v="substation"/><tag k="voltage" v="66000"/></node>
</osm>
"""

EMPTY_OSM_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6"></osm>
"""


class FakeResponse:
    """requests.Response の最小限の代用（ストリーミング読み取り対応）。"""

    def __init__(
        self,
        body: bytes = b"",
        status_code: int = 200,
        chunks: list[bytes] | None = None,
        delay: float = 0.0,
    ) -> None:
        self.status_code = status_code
        self._chunks = chunks if chunks is not None else [body]
        self._delay = delay
        self.content = body
        self.closed = False

    def iter_content(self, chunk_size: int) -> Iterator[bytes]:  # noqa: ARG002
        for chunk in self._chunks:
            if self._delay:
                time.sleep(self._delay)
            yield chunk

    def close(self) -> None:
        self.closed = True


import xml.etree.ElementTree as ET  # noqa: E402


def make_feature(
    kind: str,
    distance_m: int,
    *,
    voltage_kv: float | None = None,
    underground: bool = False,
    detail_radius: int = 300,
) -> main.PowerFeature:
    return main.PowerFeature(
        kind=kind,  # type: ignore[arg-type]
        osm_type="node",
        distance_m=distance_m,
        within_detail=distance_m <= detail_radius,
        voltage_kv=voltage_kv,
        underground=underground,
    )


class PowerClassificationTests(unittest.TestCase):
    def test_voltage_is_normalized_to_max_kv(self) -> None:
        cases = {
            "66000": 66.0,
            "66 kV": 66.0,
            "66000;110000": 110.0,
            "22kV": 22.0,
            "500": 500.0,
            "275000 V": 275.0,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertAlmostEqual(
                    main._power_voltage_kv({"voltage": raw}) or 0.0,
                    expected,
                    places=3,
                )
        self.assertIsNone(main._power_voltage_kv({}))

    def test_tag_classification(self) -> None:
        cases = {
            "tower": "tower",
            "line": "line",
            "cable": "line",
            "portal": "portal",
            "catenary_mast": "catenary_mast",
            "minor_line": "minor_line",
            "pole": "pole",
            "substation": "substation",
            "transformer": "substation",
            "converter": "substation",
            "compensator": "substation",
            "plant": "plant",
            "generator": "generator",
        }
        for power, expected in cases.items():
            with self.subTest(power=power):
                self.assertEqual(main._power_kind({"power": power}), expected)

    def test_noise_tags_are_excluded(self) -> None:
        for power in (
            "switch",
            "insulator",
            "terminal",
            "connection",
            "street_cabinet",
            "unknown_value",
        ):
            with self.subTest(power=power):
                self.assertIsNone(main._power_kind({"power": power}))

    def test_underground_detection(self) -> None:
        self.assertTrue(main._power_is_underground({"location": "underground"}))
        self.assertTrue(main._power_is_underground({"underground": "yes"}))
        self.assertFalse(main._power_is_underground({"location": "overhead"}))

    def test_risk_levels(self) -> None:
        cases = [
            ([make_feature("tower", 100)], True, "high"),
            ([make_feature("line", 100, underground=True)], True, "low"),
            ([make_feature("minor_line", 100)], True, "medium"),
            ([make_feature("substation", 100, voltage_kv=66)], True, "medium"),
            ([make_feature("substation", 100, voltage_kv=22)], True, "low"),
            ([make_feature("plant", 450)], True, "low"),
            ([], True, "none"),
            ([], False, "unknown"),
        ]
        for features, complete, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(
                    main._power_risk_level(features, complete), expected
                )

    def test_scan_radius_is_at_least_one_km_and_capped(self) -> None:
        self.assertEqual(main._infra_scan_radius(50), 1000)
        self.assertEqual(main._infra_scan_radius(300), 1000)
        self.assertEqual(main._infra_scan_radius(1000), 1000)
        self.assertEqual(main._infra_scan_radius(1500), 1500)
        self.assertEqual(main._infra_scan_radius(2000), 2000)

    def test_overpass_query_requests_all_power_tags(self) -> None:
        query = main._overpass_query(35.858913, 140.613144, 1000)
        self.assertIn("[out:json][timeout:6]", query)
        self.assertIn('node["power"](around:1000', query)
        self.assertIn('way["power"](around:1000', query)
        self.assertIn('relation["power"](around:1000', query)
        self.assertIn("out tags geom", query)
        self.assertIn("out tags center", query)

    def test_overpass_query_requests_buildings_in_same_request(self) -> None:
        """建物は別 HTTP にせず、同じ Overpass クエリへ含めること。"""

        query = main._overpass_query(35.858913, 140.613144, 300)
        self.assertIn('node["building"](around:60', query)
        self.assertIn('way["building"](around:60', query)
        self.assertIn('relation["building"](around:60', query)
        # 電力設備は詳細半径のまま（建物だけ 60m に広げる）。
        self.assertIn('node["power"](around:300', query)

    def test_building_tag_filter(self) -> None:
        for value in ("yes", "house", "residential", "roof", "construction"):
            with self.subTest(value=value):
                self.assertTrue(main._is_target_building({"building": value}))
        for tags in (
            {"building": "no"},
            {"building": "False"},
            {"building": "0"},
            {"building": ""},
            {},
            {"power": "tower"},
        ):
            with self.subTest(tags=tags):
                self.assertFalse(main._is_target_building(tags))
        self.assertFalse(main._is_target_building(None))

    def test_default_overpass_mirror_is_fr(self) -> None:
        self.assertEqual(
            main.DEFAULT_OVERPASS_URLS[0],
            "https://overpass.openstreetmap.fr/api/interpreter",
        )


class PowerScanParsingTests(unittest.TestCase):
    def test_katori_plant_is_nearby_only(self) -> None:
        scan = main._parse_overpass_power(
            katori_payload(), *KATORI, detail_radius=300, scan_radius=1000
        )
        self.assertTrue(scan.scan_complete)
        self.assertEqual(scan.within_detail.plants, 0)
        self.assertEqual(scan.within_scan.plants, 1)
        self.assertEqual(scan.risk_level, "low")
        self.assertTrue(scan.nearest)
        self.assertGreaterEqual(scan.nearest[0].distance_m, 430)
        self.assertLessEqual(scan.nearest[0].distance_m, 500)
        self.assertFalse(scan.nearest[0].within_detail)

    def test_kawasaki_substation_and_generator_are_medium(self) -> None:
        scan = main._parse_overpass_power(
            kawasaki_payload(), *KAWASAKI, detail_radius=300, scan_radius=1000
        )
        self.assertEqual(scan.within_detail.substations, 1)
        self.assertEqual(scan.within_detail.generators, 1)
        self.assertEqual(scan.within_detail.towers, 0)
        self.assertEqual(scan.within_scan.towers, 1)
        self.assertEqual(scan.risk_level, "medium")
        substation = next(
            row for row in scan.nearest if row.kind == "substation"
        )
        self.assertEqual(substation.voltage_kv, 66.0)
        self.assertTrue(substation.within_detail)

    def test_way_geometry_uses_segment_distance(self) -> None:
        p1 = offset(*KATORI, 50, -1000)
        p2 = offset(*KATORI, 50, 1000)
        payload = {
            "elements": [
                {
                    "type": "way",
                    "id": 3001,
                    "geometry": [
                        {"lat": p1[0], "lon": p1[1]},
                        {"lat": p2[0], "lon": p2[1]},
                    ],
                    "tags": {"power": "line", "voltage": "66000"},
                }
            ]
        }
        scan = main._parse_overpass_power(
            payload, *KATORI, detail_radius=300, scan_radius=1000
        )
        self.assertEqual(scan.within_detail.lines, 1)
        self.assertEqual(scan.risk_level, "high")
        self.assertGreaterEqual(scan.nearest[0].distance_m, 40)
        self.assertLessEqual(scan.nearest[0].distance_m, 60)
        self.assertFalse(scan.nearest[0].distance_approx)

    def test_relation_center_is_approximate(self) -> None:
        lat, lon = offset(*KATORI, 800, 0)
        payload = {
            "elements": [
                {
                    "type": "relation",
                    "id": 4001,
                    "center": {"lat": lat, "lon": lon},
                    "tags": {"power": "substation", "voltage": "66000"},
                }
            ]
        }
        scan = main._parse_overpass_power(
            payload, *KATORI, detail_radius=300, scan_radius=1000
        )
        self.assertFalse(scan.nearest[0].within_detail)
        self.assertTrue(scan.nearest[0].distance_approx)
        self.assertEqual(scan.within_scan.substations, 1)

    def test_buildings_within_30m_are_counted_and_others_excluded(self) -> None:
        """node / way の壁 / relation を30mで判定し、範囲外と building=no を除外する。"""

        inside = offset(*KATORI, 20, 0)
        outside = offset(*KATORI, 45, 0)
        # 壁の両端は中心から約55m（30m超）だが、線分は中心から25m。
        wall_a = offset(*KATORI, 25, -50)
        wall_b = offset(*KATORI, 25, 50)
        rel_center = offset(*KATORI, 10, 0)
        payload = {
            "elements": [
                node(6001, inside[0], inside[1], {"building": "yes"}),
                node(6002, outside[0], outside[1], {"building": "house"}),
                node(6003, inside[0], inside[1], {"building": "no"}),
                {
                    "type": "way",
                    "id": 6101,
                    "geometry": [
                        {"lat": wall_a[0], "lon": wall_a[1]},
                        {"lat": wall_b[0], "lon": wall_b[1]},
                    ],
                    "tags": {"building": "house"},
                },
                {
                    "type": "relation",
                    "id": 6201,
                    "center": {"lat": rel_center[0], "lon": rel_center[1]},
                    "tags": {"building": "yes"},
                },
            ]
        }
        scan = main._parse_overpass_power(
            payload, *KATORI, detail_radius=300, scan_radius=1000
        )

        self.assertEqual(scan.nearby_buildings_30m_count, 3)
        self.assertEqual(scan.nearest_building_30m_m, 10)
        self.assertFalse(scan.buildings_30m_unknown)
        # 建物だけでは電力リスクを変えない。
        self.assertEqual(scan.risk_level, "none")
        self.assertEqual(scan.within_detail.towers, 0)
        self.assertEqual(scan.within_detail.lines, 0)

    def test_building_parse_failure_only_degrades_buildings(self) -> None:
        """建物の解析失敗でも電力設備の結果は返し、建物だけ unknown にする。"""

        with patch.object(
            main,
            "_building_proximity_from_elements",
            side_effect=RuntimeError("bad building"),
        ):
            scan = main._parse_overpass_power(
                kawasaki_payload(), *KAWASAKI, detail_radius=300, scan_radius=1000
            )

        self.assertEqual(scan.risk_level, "medium")
        self.assertEqual(scan.within_detail.substations, 1)
        self.assertTrue(scan.buildings_30m_unknown)
        self.assertEqual(scan.nearby_buildings_30m_count, 0)
        self.assertIsNone(scan.nearest_building_30m_m)

    def test_osm_api_building_ways_and_relations(self) -> None:
        """OSM XML でも壁（way）を判定し、relation 建物は未確認として扱う。"""

        inside = offset(*KATORI, 15, 0)
        outside = offset(*KATORI, 45, 0)
        wall_a = offset(*KATORI, 20, -40)
        wall_b = offset(*KATORI, 20, 40)
        base = f"""<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6">
  <node id="71" lat="{inside[0]}" lon="{inside[1]}"><tag k="building" v="yes"/></node>
  <node id="72" lat="{wall_a[0]}" lon="{wall_a[1]}"/>
  <node id="73" lat="{wall_b[0]}" lon="{wall_b[1]}"/>
  <way id="74"><nd ref="72"/><nd ref="73"/><tag k="building" v="house"/></way>
  <node id="75" lat="{outside[0]}" lon="{outside[1]}"><tag k="building" v="yes"/></node>
  <node id="76" lat="{inside[0]}" lon="{inside[1]}"><tag k="building" v="no"/></node>
"""
        root = ET.fromstring(base + "</osm>")
        scan = main._parse_osm_api_power(root, *KATORI, detail_radius=300)
        self.assertEqual(scan.nearby_buildings_30m_count, 2)
        self.assertEqual(scan.nearest_building_30m_m, 15)
        self.assertFalse(scan.buildings_30m_unknown)

        with_relation = ET.fromstring(
            base
            + '  <relation id="77"><tag k="building" v="yes"/>'
            + '<member type="way" ref="74" role="outer"/></relation>\n</osm>'
        )
        scan2 = main._parse_osm_api_power(with_relation, *KATORI, detail_radius=300)
        self.assertEqual(scan2.nearby_buildings_30m_count, 2)
        self.assertTrue(scan2.buildings_30m_unknown)

    def test_underground_line_is_low_and_excluded_from_lines(self) -> None:
        lat, lon = offset(*KATORI, 100, 0)
        payload = {
            "elements": [
                node(
                    5001,
                    lat,
                    lon,
                    {"power": "line", "location": "underground"},
                )
            ]
        }
        scan = main._parse_overpass_power(
            payload, *KATORI, detail_radius=300, scan_radius=1000
        )
        self.assertEqual(scan.within_detail.lines, 0)
        self.assertEqual(scan.within_detail.underground_lines, 1)
        self.assertEqual(scan.risk_level, "low")

    def test_noise_tags_do_not_create_features(self) -> None:
        payload = {
            "elements": [
                node(1, *KATORI, {"power": "switch"}),
                node(2, *KATORI, {"power": "insulator"}),
                node(3, *KATORI, {"power": "street_cabinet"}),
            ]
        }
        scan = main._parse_overpass_power(
            payload, *KATORI, detail_radius=300, scan_radius=1000
        )
        self.assertEqual(scan.nearest, [])
        self.assertEqual(scan.risk_level, "none")

    def test_osm_api_parse_is_partial_and_marks_facilities(self) -> None:
        root = ET.fromstring(OSM_XML_FACILITY)
        scan = main._parse_osm_api_power(root, *KAWASAKI, detail_radius=300)
        self.assertFalse(scan.scan_complete)
        self.assertEqual(scan.scan_radius_m, 300)
        self.assertEqual(scan.within_detail.generators, 1)
        self.assertEqual(scan.within_detail.substations, 1)
        self.assertEqual(scan.risk_level, "medium")

    def test_osm_api_parse_counts_tower_and_line(self) -> None:
        root = ET.fromstring(OSM_XML)
        scan = main._parse_osm_api_power(root, LAT, LON, detail_radius=300)
        self.assertEqual(scan.within_detail.towers, 1)
        self.assertEqual(scan.within_detail.lines, 1)
        self.assertEqual(scan.risk_level, "high")
        self.assertFalse(scan.scan_complete)

    def test_overpass_remark_error_is_not_treated_as_empty(self) -> None:
        payload = {
            "remark": "runtime error: Query timed out in 'query' at line 2.",
            "elements": [],
        }
        with self.assertRaises(HTTPException) as ctx:
            main._parse_overpass_power(
                payload, *KATORI, detail_radius=300, scan_radius=1000
            )
        self.assertEqual(ctx.exception.status_code, 502)
        self.assertEqual(ctx.exception.detail["code"], "overpass_invalid_response")

    def test_overpass_missing_elements_is_invalid(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            main._parse_overpass_power(
                {}, *KATORI, detail_radius=300, scan_radius=1000
            )
        self.assertEqual(ctx.exception.detail["code"], "overpass_invalid_response")


class CheckInfrastructureTests(unittest.TestCase):
    def setUp(self) -> None:
        # テスト間でサーキットブレーカー・キャッシュの状態を持ち越さない。
        main._OVERPASS_DOWN_UNTIL = 0.0
        main.clear_infra_cache()
        # 再試行の待機はテストでは 10ms に縮める（回数と順序だけを検証する）。
        patcher = patch.object(main, "INFRA_RETRY_BASE_SECONDS", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _get(
        self,
        *,
        scan: main.PowerScan | None = None,
        is_did: bool | None = False,
        radius: int = 300,
        lat: float = LAT,
        lon: float = LON,
        source: str = "overpass",
        cached: bool = False,
    ):
        payload = scan or make_scan()
        with patch(
            "legal.fetch_did_status", return_value=(is_did, "テスト用のDID判定")
        ), patch.object(
            main, "_fetch_power_scan", return_value=(payload, source, cached)
        ):
            return client.get(
                "/api/check-infrastructure",
                params={"lat": lat, "lon": lon, "radius": radius},
            )

    def _assert_error(self, payload, expected_code: str) -> None:
        self.assertEqual(
            payload.get("detail", {}).get("code"), expected_code, payload
        )
        self.assertTrue(payload.get("detail", {}).get("message"))

    def test_endpoint_is_async(self) -> None:
        """同期 def のままだとスレッドプールを占有して詰まるため、async であること。"""

        self.assertTrue(asyncio.iscoroutinefunction(main.check_infrastructure))

    def test_katori_plant_is_reported_as_nearby(self) -> None:
        scan = main._parse_overpass_power(
            katori_payload(), *KATORI, detail_radius=300, scan_radius=1000
        )
        response = self._get(scan=scan, lat=KATORI[0], lon=KATORI[1])

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["towers_count"], 0)
        self.assertEqual(body["lines_count"], 0)
        self.assertFalse(body["power_risk_detected"])
        self.assertEqual(body["power_risk_level"], "low")
        self.assertFalse(body["power_facility_detected"])
        self.assertTrue(body["power_nearby_detected"])
        self.assertFalse(body["nearby_unknown"])
        self.assertTrue(body["power_scan"]["scan_complete"])
        self.assertEqual(body["power_scan"]["within_scan"]["plants"], 1)
        self.assertEqual(body["safety_flags"], [])
        self.assertEqual(body["category_min"], "I")
        self.assertIn("発電所", body["message"])
        self.assertIn("詳細半径300m以内に鉄塔・送電線はありません", body["message"])
        self.assertNotIn("異常なし", body["message"])

    def test_underground_line_is_not_auto_escalated(self) -> None:
        lat, lon = offset(*KATORI, 100, 0)
        payload = {
            "elements": [
                node(
                    5001,
                    lat,
                    lon,
                    {"power": "line", "location": "underground"},
                )
            ]
        }
        scan = main._parse_overpass_power(
            payload, *KATORI, detail_radius=300, scan_radius=1000
        )
        response = self._get(scan=scan, lat=KATORI[0], lon=KATORI[1])

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["power_risk_level"], "low")
        self.assertFalse(body["power_risk_detected"])
        self.assertEqual(body["lines_count"], 0)
        self.assertEqual(body["power_scan"]["within_detail"]["underground_lines"], 1)
        self.assertEqual(body["safety_flags"], [])
        self.assertEqual(body["category_min"], "I")
        self.assertIn("地中送電線", body["message"])
        self.assertIn("高リスクの送電設備からは除外", body["message"])

    def test_kawasaki_substation_does_not_auto_escalate(self) -> None:
        scan = main._parse_overpass_power(
            kawasaki_payload(), *KAWASAKI, detail_radius=300, scan_radius=1000
        )
        response = self._get(scan=scan, lat=KAWASAKI[0], lon=KAWASAKI[1])

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertFalse(body["power_risk_detected"])
        self.assertEqual(body["power_risk_level"], "medium")
        self.assertTrue(body["power_facility_detected"])
        self.assertTrue(body["power_nearby_detected"])
        self.assertEqual(body["towers_count"], 0)
        self.assertEqual(body["lines_count"], 0)
        self.assertEqual(body["safety_flags"], [])
        self.assertEqual(body["category_min"], "I")
        self.assertIn("変電所", body["message"])
        self.assertIn("自動で引き上げていません", body["message"])
        self.assertNotIn("異常なし", body["message"])

    def test_buildings_are_advisory_and_do_not_change_category(self) -> None:
        """30m以内の建物は参考情報として返し、カテゴリー・安全フラグを変えない。"""

        first = offset(*KATORI, 20, 0)
        second = offset(*KATORI, 28, 0)
        payload = {
            "elements": [
                node(7001, first[0], first[1], {"building": "yes"}),
                node(7002, second[0], second[1], {"building": "house"}),
            ]
        }
        scan = main._parse_overpass_power(
            payload, *KATORI, detail_radius=300, scan_radius=1000
        )
        response = self._get(scan=scan, lat=KATORI[0], lon=KATORI[1])

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["nearby_buildings_30m_count"], 2)
        self.assertEqual(body["nearest_building_30m_m"], 20)
        self.assertFalse(body["buildings_30m_unknown"])
        self.assertFalse(body["power_risk_detected"])
        self.assertEqual(body["power_risk_level"], "none")
        self.assertEqual(body["safety_flags"], [])
        self.assertEqual(body["category_min"], "I")
        self.assertFalse(body["is_specific_flight"])
        self.assertIn("建物2件", body["message"])
        self.assertIn("カテゴリーⅡB以上", body["message"])
        self.assertNotIn("異常なし", body["message"])
        # 建物は PowerScan にも保持する（PWA / AI 診断が参照する）。
        self.assertEqual(body["power_scan"]["nearby_buildings_30m_count"], 2)

    def test_complete_zero_is_not_reported_as_safe(self) -> None:
        response = self._get(scan=make_scan(risk="none"))

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["power_risk_level"], "none")
        self.assertFalse(body["power_nearby_detected"])
        self.assertFalse(body["nearby_unknown"])
        self.assertIn("半径1000m以内に電力設備の登録が0件", body["message"])
        self.assertNotIn("異常なし", body["message"])
        self.assertEqual(body["safety_flags"], [])
        self.assertEqual(body["category_min"], "I")
        self.assertIn("30m", body["ground_risk_note"])
        self.assertIn("ストリートビュー", body["ground_risk_note"])

    def test_high_risk_uses_safety_basis(self) -> None:
        counts = make_counts(towers=2, lines=1)
        response = self._get(
            scan=make_scan(risk="high", detail=counts, scan=counts)
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["power_risk_detected"])
        self.assertTrue(body["power_transmission_detected"])
        self.assertEqual(body["power_risk_level"], "high")
        self.assertEqual([flag["key"] for flag in body["safety_flags"]], ["power"])
        self.assertTrue(body["is_specific_flight"])
        self.assertEqual(body["specific_flight_basis"], "safety")
        self.assertEqual(body["category_min"], "IIB")
        self.assertIn("鉄塔2基", body["message"])
        self.assertIn("安全上の要確認", body["message"])


    def test_did_inside_upgrades_category_to_iib(self) -> None:
        response = self._get(scan=make_scan(), is_did=True)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["is_did"])
        self.assertEqual(body["did_source"], "gsi-did2020")
        self.assertTrue(body["is_specific_flight"])
        self.assertEqual(body["specific_flight_basis"], "legal")
        self.assertEqual(body["category_min"], "IIB")
        self.assertEqual([flag["key"] for flag in body["legal_flags"]], ["did"])
        self.assertEqual(body["safety_flags"], [])
        self.assertFalse(body["is_airport_vicinity"])
        self.assertIn("DID", body["message"])

    def test_airport_vicinity_is_category_iia(self) -> None:
        response = self._get(
            scan=make_scan(), is_did=False, lat=35.5494, lon=139.7798
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["is_airport_vicinity"])
        self.assertEqual(body["airport"]["icao"], "RJTT")
        self.assertEqual([flag["key"] for flag in body["legal_flags"]], ["airport"])
        self.assertEqual(body["category_min"], "IIA")
        self.assertTrue(body["is_specific_flight"])
        self.assertIn("空港", body["message"])

    def test_unknown_did_is_reported_without_upgrade(self) -> None:
        response = self._get(scan=make_scan(), is_did=None)

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIsNone(body["is_did"])
        self.assertTrue(body["legal_unknown"])
        self.assertFalse(body["is_specific_flight"])
        self.assertEqual(body["category_min"], "I")
        self.assertIn("DIPS", body["message"])

    def test_osm_api_success_marks_nearby_unknown(self) -> None:
        with patch.object(
            main,
            "OVERPASS_API_URLS",
            ["https://overpass.invalid/api/interpreter"],
        ), patch(
            "main.requests.post", side_effect=requests.ConnectionError("down")
        ), patch(
            "main.requests.get", return_value=FakeResponse(OSM_XML)
        ), patch(
            "legal.fetch_did_status", return_value=(False, "テスト用のDID判定")
        ):
            response = client.get(
                "/api/check-infrastructure",
                params={"lat": LAT, "lon": LON, "radius": 300},
            )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["source"], "osm-api")
        self.assertEqual(body["towers_count"], 1)
        self.assertEqual(body["lines_count"], 1)
        self.assertTrue(body["power_risk_detected"])
        self.assertEqual(body["power_risk_level"], "high")
        self.assertFalse(body["power_scan"]["scan_complete"])
        # 要求した周辺半径（1km）を保持し、実際は詳細半径のみと scan_complete で示す。
        self.assertEqual(body["power_scan"]["scan_radius_m"], 1000)
        self.assertTrue(body["nearby_unknown"])
        # 取得できた詳細半径内には設備があるため true。1km 側は未確認。
        self.assertTrue(body["power_nearby_detected"])

    def test_osm_api_fallback_zero_says_one_km_unknown(self) -> None:
        """OSM API フォールバックで0件なら「周辺1kmは未確認」と明示すること。"""

        with patch.object(
            main,
            "OVERPASS_API_URLS",
            ["https://overpass.invalid/api/interpreter"],
        ), patch(
            "main.requests.post", side_effect=requests.ConnectionError("down")
        ), patch(
            "main.requests.get", return_value=FakeResponse(EMPTY_OSM_XML)
        ), patch(
            "legal.fetch_did_status", return_value=(False, "テスト用のDID判定")
        ):
            response = client.get(
                "/api/check-infrastructure",
                params={"lat": LAT, "lon": LON, "radius": 300},
            )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["power_risk_level"], "unknown")
        self.assertEqual(body["power_scan"]["scan_radius_m"], 1000)
        self.assertFalse(body["power_scan"]["scan_complete"])
        self.assertTrue(body["nearby_unknown"])
        self.assertIn("周辺1000mは未確認", body["message"])
        self.assertNotIn("異常なし", body["message"])

    def test_total_timeout_returns_safe_defaults(self) -> None:
        """全体の時間切れでは 504 ではなく「判定不能」の既定値を返すこと。"""

        def hanging(*_args, **_kwargs):
            time.sleep(2.0)
            return make_scan()

        with patch.object(main, "INFRA_TOTAL_TIMEOUT_SECONDS", 0.5), patch.object(
            main, "INFRA_DEADLINE_SECONDS", 0.4
        ), patch.object(
            main, "_fetch_power_scan", side_effect=hanging
        ), patch(
            "legal.fetch_did_status", return_value=(None, "テスト用のDID判定")
        ):
            response = client.get(
                "/api/check-infrastructure",
                params={"lat": LAT, "lon": LON, "radius": 300},
            )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertLess(body["elapsed_ms"], 1500, f"打ち切りが効いていない: {body}")
        self.assertTrue(body["power_unknown"])
        self.assertFalse(body["power_risk_detected"])
        self.assertEqual(body["power_risk_level"], "unknown")
        self.assertTrue(body["nearby_unknown"])
        self.assertEqual(body["towers_count"], 0)
        self.assertEqual(body["lines_count"], 0)
        self.assertEqual(body["nearby_buildings_30m_count"], 0)
        self.assertIsNone(body["nearest_building_30m_m"])
        self.assertTrue(body["buildings_30m_unknown"])
        self.assertIn("建物の有無", body["message"])
        self.assertEqual(body["source"], "unknown")
        self.assertTrue(body["legal_unknown"])
        self.assertIsNone(body["is_did"])
        self.assertIn("DIPS", body["message"])
        self.assertIn("30m", body["ground_risk_note"])
        self.assertEqual(
            set(body["sun_times"]),
            {"sunrise", "sunset", "is_night", "is_twilight_margin"},
        )


    def test_sun_times_are_formatted_from_legal(self) -> None:
        fake = {
            "sunrise": datetime(2026, 11, 19, 6, 20, tzinfo=main.JST),
            "sunset": datetime(2026, 11, 19, 16, 31, tzinfo=main.JST),
            "is_night": False,
            "is_twilight_margin": True,
        }
        with patch("legal.sun_times", return_value=fake), patch(
            "legal.fetch_did_status", return_value=(False, "テスト用のDID判定")
        ), patch.object(
            main,
            "_fetch_power_scan",
            return_value=(make_scan(), "overpass", False),
        ):
            response = client.get(
                "/api/check-infrastructure",
                params={"lat": LAT, "lon": LON, "radius": 300},
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json()["sun_times"],
            {
                "sunrise": "06:20",
                "sunset": "16:31",
                "is_night": False,
                "is_twilight_margin": True,
            },
        )

    def test_sun_times_failure_does_not_break_response(self) -> None:
        with patch(
            "legal.sun_times", side_effect=RuntimeError("astral failure")
        ), patch(
            "legal.fetch_did_status", return_value=(False, "テスト用のDID判定")
        ), patch.object(
            main,
            "_fetch_power_scan",
            return_value=(make_scan(), "overpass", False),
        ):
            response = client.get(
                "/api/check-infrastructure",
                params={"lat": LAT, "lon": LON, "radius": 300},
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json()["sun_times"],
            {
                "sunrise": None,
                "sunset": None,
                "is_night": False,
                "is_twilight_margin": False,
            },
        )

    def test_did_fetch_failure_does_not_break_response(self) -> None:
        with patch(
            "legal.fetch_did_status", side_effect=RuntimeError("boom")
        ), patch.object(
            main,
            "_fetch_power_scan",
            return_value=(make_scan(), "overpass", False),
        ):
            response = client.get(
                "/api/check-infrastructure",
                params={"lat": LAT, "lon": LON, "radius": 300},
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["is_did"])

    def test_slow_did_does_not_block_infra_result(self) -> None:
        def slow_did(*_args, **_kwargs) -> tuple[bool, str]:
            time.sleep(2.0)
            return True, "遅いDID判定"

        counts = make_counts(towers=2, lines=1)
        scan = make_scan(risk="high", detail=counts, scan=counts)
        with patch.object(main, "INFRA_TOTAL_TIMEOUT_SECONDS", 0.8), patch.object(
            main, "INFRA_DEADLINE_SECONDS", 0.7
        ), patch.object(
            main, "_fetch_power_scan", return_value=(scan, "overpass", False)
        ), patch(
            "legal.fetch_did_status", side_effect=slow_did
        ):
            response = client.get(
                "/api/check-infrastructure",
                params={"lat": LAT, "lon": LON, "radius": 300},
            )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["towers_count"], 2)
        self.assertEqual(body["lines_count"], 1)
        self.assertFalse(body["power_unknown"])
        self.assertIsNone(body["is_did"])
        self.assertTrue(body["legal_unknown"])


    def test_did_and_infra_run_in_parallel(self) -> None:
        """DID と電力インフラの取得が並列に走り、待ち時間が直列にならないこと。"""

        def slow_scan(*_args, **_kwargs):
            time.sleep(0.4)
            return make_scan(), "overpass", False

        def slow_did(*_args, **_kwargs) -> tuple[bool, str]:
            time.sleep(0.4)
            return True, "テスト用のDID判定"

        with patch.object(
            main, "_fetch_power_scan", side_effect=slow_scan
        ), patch("legal.fetch_did_status", side_effect=slow_did):
            response = client.get(
                "/api/check-infrastructure",
                params={"lat": LAT, "lon": LON, "radius": 300},
            )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        # 直列なら 800ms 以上。BFF 側の計測が 600ms 未満なら並列に走っている。
        self.assertLess(body["elapsed_ms"], 600, f"直列実行になっている: {body}")
        self.assertTrue(body["is_did"])

    def test_both_providers_fail(self) -> None:
        with patch.object(
            main,
            "OVERPASS_API_URLS",
            ["https://overpass.invalid/api/interpreter"],
        ), patch(
            "main.requests.get", side_effect=requests.ConnectionError("osm down")
        ), patch(
            "main.requests.post", side_effect=requests.ConnectionError("overpass down")
        ):
            response = client.get(
                "/api/check-infrastructure",
                params={"lat": LAT, "lon": LON, "radius": 300},
            )

        self.assertEqual(response.status_code, 502, response.text)
        self._assert_error(response.json(), "osm_api_unavailable")

    def test_cache_hit_is_returned_via_endpoint(self) -> None:
        """エンドポイント経由でも 2 回目は cached=true になること。"""

        with patch.object(
            main,
            "OVERPASS_API_URLS",
            ["https://overpass.invalid/api/interpreter"],
        ), patch(
            "main.requests.post", side_effect=requests.ConnectionError("down")
        ), patch(
            "main.requests.get", return_value=FakeResponse(OSM_XML)
        ), patch(
            "legal.fetch_did_status", return_value=(True, "テスト用のDID判定")
        ):
            first = client.get(
                "/api/check-infrastructure",
                params={"lat": LAT, "lon": LON, "radius": 300},
            ).json()
            second = client.get(
                "/api/check-infrastructure",
                params={"lat": LAT, "lon": LON, "radius": 300},
            ).json()

        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(second["towers_count"], 1)


class InfraProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        main._OVERPASS_DOWN_UNTIL = 0.0
        main.clear_infra_cache()
        patcher = patch.object(main, "INFRA_RETRY_BASE_SECONDS", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_transient_failure_is_retried(self) -> None:
        """Overpass は即諦め、OSM API の一時的な 503 は再試行して成功すること。"""

        scan = make_scan()
        calls: list[str] = []

        def fake(provider, *_args, **_kwargs):
            calls.append(provider)
            if provider == "overpass":
                raise main._overpass_error(
                    "overpass_invalid_response", "bad", 502
                )
            if calls.count("osm-api") == 1:
                raise main._overpass_error("osm_api_unavailable", "busy", 503)
            return scan

        with patch.object(main, "_fetch_power_scan_once", side_effect=fake):
            result, source, cached = main._fetch_power_scan(
                LAT, LON, 300, time.monotonic() + 5.0
            )

        self.assertIs(result, scan)
        self.assertEqual(source, "osm-api")
        self.assertFalse(cached)
        self.assertEqual(calls, ["overpass", "osm-api", "osm-api"])

    def test_retry_gives_up_after_attempts(self) -> None:
        """再試行の上限に達したらエラーを返すこと。"""

        calls: list[str] = []

        def fake(provider, *_args, **_kwargs):
            calls.append(provider)
            if provider == "overpass":
                raise main._overpass_error(
                    "overpass_invalid_response", "bad", 502
                )
            raise main._overpass_error("osm_api_unavailable", "busy", 503)

        with patch.object(main, "_fetch_power_scan_once", side_effect=fake):
            with self.assertRaises(HTTPException) as ctx:
                main._fetch_power_scan(LAT, LON, 300, time.monotonic() + 10.0)

        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(calls.count("overpass"), 1)
        self.assertEqual(calls.count("osm-api"), main.INFRA_RETRY_ATTEMPTS)

    def test_retry_stops_when_deadline_is_too_close(self) -> None:
        """残り時間が足りないときは待たずに諦めること。"""

        calls: list[str] = []

        def fake(provider, *_args, **_kwargs):
            calls.append(provider)
            if provider == "overpass":
                raise main._overpass_error(
                    "overpass_invalid_response", "bad", 502
                )
            raise main._overpass_error("osm_api_unavailable", "busy", 503)

        with patch.object(main, "_fetch_power_scan_once", side_effect=fake):
            with self.assertRaises(HTTPException):
                main._fetch_power_scan(
                    LAT, LON, 300, time.monotonic() + 0.2
                )

        self.assertEqual(calls.count("osm-api"), 1)

    def test_permanent_failure_is_not_retried(self) -> None:
        """範囲が広すぎる等の恒久的な失敗は再試行しないこと。"""

        calls: list[str] = []

        def fake(provider, *_args, **_kwargs):
            calls.append(provider)
            if provider == "overpass":
                raise main._overpass_error(
                    "overpass_invalid_response", "bad", 502
                )
            raise main._overpass_error("osm_api_area_too_large", "too large", 503)

        with patch.object(main, "_fetch_power_scan_once", side_effect=fake):
            with self.assertRaises(HTTPException):
                main._fetch_power_scan(LAT, LON, 2000, time.monotonic() + 10.0)

        self.assertEqual(calls.count("osm-api"), 1)

    def test_repeated_check_uses_cache(self) -> None:
        """同じエリアの再チェックは外部を叩かず、cached=true で返すこと。"""

        scan = make_scan(risk="low", building_count=2, nearest_building=17)
        with patch.object(
            main, "_fetch_power_scan_once", return_value=scan
        ) as fetch:
            first = main._fetch_power_scan(LAT, LON, 300, time.monotonic() + 5.0)
            second = main._fetch_power_scan(LAT, LON, 300, time.monotonic() + 5.0)

        self.assertEqual(first, (scan, "overpass", False))
        self.assertEqual(second, (scan, "overpass", True))
        self.assertEqual(second[0].nearby_buildings_30m_count, 2)
        self.assertEqual(second[0].nearest_building_30m_m, 17)
        self.assertEqual(fetch.call_count, 1)

    def test_cache_expires(self) -> None:
        """TTL を過ぎたキャッシュは使わないこと。"""

        key = main._infra_cache_key(LAT, LON, 300, 1000)
        with patch.object(main, "INFRA_CACHE_TTL_SECONDS", -1.0):
            main._infra_cache_put(key, make_scan(), "overpass")

        self.assertIsNone(main._infra_cache_get(key))

    def test_partial_cache_uses_short_ttl(self) -> None:
        """周辺未確認（OSM API フォールバック）は短い TTL で失効すること。"""

        key = main._infra_cache_key(LAT, LON, 300, 1000)
        partial = make_scan(complete=False, risk="unknown", scan_radius=300)
        with patch.object(main, "INFRA_PARTIAL_CACHE_TTL_SECONDS", -1.0):
            main._infra_cache_put(key, partial, "osm-api")

        self.assertIsNone(main._infra_cache_get(key))

    def test_building_unknown_also_uses_short_ttl(self) -> None:
        """建物だけ判定不能の結果も短い TTL で失効させること。"""

        key = main._infra_cache_key(LAT, LON, 300, 1000)
        partial = make_scan(buildings_unknown=True)
        with patch.object(main, "INFRA_PARTIAL_CACHE_TTL_SECONDS", -1.0):
            main._infra_cache_put(key, partial, "overpass")

        self.assertIsNone(main._infra_cache_get(key))

    def test_cache_key_rounds_coordinates_and_includes_scan(self) -> None:
        """キーは約100mで丸め、詳細半径・スキャン半径・版を区別すること。"""

        base = main._infra_cache_key(35.628412, 139.738694, 300, 1000)
        near = main._infra_cache_key(35.628388, 139.738711, 300, 1000)
        far = main._infra_cache_key(35.640000, 139.738694, 300, 1000)

        self.assertEqual(base, near)
        self.assertNotEqual(base, far)
        self.assertNotEqual(base, main._infra_cache_key(35.628412, 139.738694, 200, 1000))
        self.assertNotEqual(base, main._infra_cache_key(35.628412, 139.738694, 300, 1500))
        self.assertEqual(base[-1], main.INFRA_SCHEMA_VERSION)


    def test_osm_api_once_at_full_scan_radius_is_complete(self) -> None:
        """詳細半径が要求した周辺半径以上なら OSM API でも走査完了とすること。"""

        with patch(
            "main.requests.get", return_value=FakeResponse(OSM_XML)
        ):
            scan = main._fetch_power_scan_once(
                "osm-api", LAT, LON, 1000, 1000, time.monotonic() + 5.0
            )

        self.assertTrue(scan.scan_complete)
        self.assertEqual(scan.scan_radius_m, 1000)
        self.assertEqual(scan.risk_level, "high")

    def test_overpass_falls_back_to_next_mirror_on_timeout(self) -> None:
        """先頭のミラーがタイムアウトしても、次のミラーで取得できること。"""

        scan = make_scan()
        ok = FakeResponse(b'{"elements": []}')
        urls = [
            "https://overpass.invalid/api/interpreter",
            "https://overpass2.invalid/api/interpreter",
        ]
        with patch.object(main, "OVERPASS_API_URLS", urls), patch(
            "main.requests.post", side_effect=[requests.Timeout("slow"), ok]
        ) as post, patch.object(
            main, "_parse_overpass_power", return_value=scan
        ):
            result = main._fetch_power_scan_once(
                "overpass", LAT, LON, 300, 1000, time.monotonic() + 5.0
            )

        self.assertIs(result, scan)
        self.assertEqual(post.call_count, 2)
        # 1つ目で諦めず、2つ目の URL を試している。
        self.assertEqual(post.call_args_list[1].args[0], urls[1])
        # 全ミラーが失敗したわけではないのでブレーカーは開かない。
        self.assertEqual(main._OVERPASS_DOWN_UNTIL, 0.0)

    def test_overpass_mirror_timeout_leaves_room_for_fallback(self) -> None:
        """先頭ミラーが残り時間を使い切らず、次へ回す余裕を残すこと。"""

        deadline = time.monotonic() + 3.0

        first_connect, first_read = main._overpass_mirror_timeout(deadline, 3)
        last_connect, last_read = main._overpass_mirror_timeout(deadline, 1)

        # 3 台中の 1 台目は残り時間の 6 割まで（3.0 * 0.6 = 1.8 秒）。
        self.assertAlmostEqual(first_read, 1.8, delta=0.2)
        self.assertLessEqual(first_connect, first_read)
        # 最後の 1 台は残り時間をすべて使う（上限は OVERPASS_REQUEST_TIMEOUT）。
        self.assertGreater(last_read, first_read)
        self.assertLessEqual(last_read, main.OVERPASS_REQUEST_TIMEOUT[1])

    def test_read_body_raises_504_after_deadline(self) -> None:
        clock = {"now": 100.0}

        class DripResponse:
            status_code = 200

            def iter_content(self, chunk_size: int) -> Iterator[bytes]:
                for _ in range(10):
                    clock["now"] += 1.0
                    yield b"x"

            def close(self) -> None:
                pass

        with patch.object(main.time, "monotonic", side_effect=lambda: clock["now"]):
            with self.assertRaises(HTTPException) as ctx:
                # DripResponse は requests.Response のダックタイピング代用。
                main._read_body_with_deadline(
                    cast(requests.Response, DripResponse()), deadline=101.5
                )

        self.assertEqual(ctx.exception.status_code, 504)
        # `_overpass_error()` は detail に dict（code / message）を入れるが、
        # starlette の型定義は `str | None` なので cast して取り出す。
        detail = cast(dict[str, object], ctx.exception.detail)
        self.assertEqual(detail["code"], "infra_deadline_exceeded")

    def test_bounded_timeout_uses_remaining_time(self) -> None:
        connect, read = main._bounded_timeout(time.monotonic() + 1.0, 3.5, 9.0)
        self.assertLessEqual(connect, 1.0)
        self.assertLessEqual(read, 1.0)
        self.assertGreater(connect, 0.0)

    def test_deadline_already_passed_still_allows_attempt(self) -> None:
        """残り時間が無くても 0.5 秒は確保し、即座に例外にはしない。"""

        connect, read = main._bounded_timeout(time.monotonic() - 10.0, 3.5, 9.0)
        self.assertEqual(connect, 0.5)
        self.assertEqual(read, 0.5)


if __name__ == "__main__":
    unittest.main()
