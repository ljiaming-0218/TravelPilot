"""坐标转换与高德链接的测试。

实测依据（2026-12-10，对成都 19 个景点用高德 /v3/assistant/coordinate/convert 核对）：
- 直接把 WGS84 当 GCJ-02 用，偏差约 358 米；
- 本地算法与高德官方转换接口最大偏差 0.7 米。
"""

from __future__ import annotations

import datetime
import math

from app.models.itinerary import Stop
from app.services import itinerary as itinerary_service
from app.tools.coords import gcj02_to_wgs84, wgs84_to_gcj02


def _meters(lng1: float, lat1: float, lng2: float, lat2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    )
    return 2 * r * math.asin(math.sqrt(a))


def test_conversion_matches_amap_official_within_one_meter() -> None:
    """本地算法与高德官方接口的实测结果（熊猫基地 / 武侯祠 / 都江堰）偏差在 1 米内。"""
    cases = [
        # (wgs84, 高德官方转换结果)
        ((104.1329312, 30.7432278), (104.13546061198, 30.740848795573)),  # panda_base
        ((104.0489307, 30.6475766), (104.051404893664, 30.645125054254)),  # wuhou_shrine
        ((103.6093046, 31.0034377), (103.611327039931, 31.000854492188)),  # dujiangyan
    ]
    for (lng, lat), (alng, alat) in cases:
        mlng, mlat = wgs84_to_gcj02(lng, lat)
        assert _meters(mlng, mlat, alng, alat) < 1.0


def test_unconverted_wgs84_is_hundreds_of_meters_off() -> None:
    """不转换直接用会偏几百米——这正是原实现的问题。"""
    lng, lat = 104.1329312, 30.7432278
    alng, alat = 104.135461, 30.740849
    assert _meters(lng, lat, alng, alat) > 300


def test_roundtrip_is_stable() -> None:
    lng, lat = 104.06, 30.66
    glng, glat = wgs84_to_gcj02(lng, lat)
    back_lng, back_lat = gcj02_to_wgs84(glng, glat)
    assert _meters(back_lng, back_lat, lng, lat) < 5.0


def test_marker_url_declares_wgs84() -> None:
    stop = Stop(kind="poi", poi_id="p", name="景点", start=datetime.time(9, 0),
                end=datetime.time(10, 0), lat=30.74, lng=104.13)
    url = itinerary_service.amap_marker_url(stop)
    assert url is not None
    assert "coordinate=wgs84" in url
    assert "position=104.13,30.74" in url  # 原始 WGS84，由高德按声明的坐标系解读


def test_route_url_converts_to_gcj02_and_has_no_via() -> None:
    """navigation 没有 coordinate 参数，必须转 GCJ-02；via 文档限 1 个途经点，故不传。"""
    stops = [
        Stop(kind="poi", poi_id="a", name="A", start=datetime.time(9, 0),
             end=datetime.time(10, 0), lat=30.74, lng=104.13),
        Stop(kind="poi", poi_id="b", name="B", start=datetime.time(11, 0),
             end=datetime.time(12, 0), lat=30.65, lng=104.05),
        Stop(kind="poi", poi_id="c", name="C", start=datetime.time(13, 0),
             end=datetime.time(14, 0), lat=30.66, lng=104.06),
    ]
    url = itinerary_service.amap_route_url(stops)
    assert url is not None
    assert "via=" not in url
    assert "mode=bus" in url
    expect_lng, expect_lat = wgs84_to_gcj02(104.13, 30.74)
    assert f"from={expect_lng},{expect_lat}" in url


def test_route_url_needs_two_points() -> None:
    single = [Stop(kind="poi", poi_id="a", name="A", start=datetime.time(9, 0),
                   end=datetime.time(10, 0), lat=30.74, lng=104.13)]
    assert itinerary_service.amap_route_url(single) is None
