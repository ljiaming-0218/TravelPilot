from __future__ import annotations

from datetime import date, time

import pytest

from app.models.poi import Poi
from app.services import route_optimizer as ro

TUESDAY = date(2026, 12, 15)
MONDAY = date(2026, 12, 14)


def poi(
    poi_id: str,
    lat: float | None = 30.65,
    lng: float | None = 104.05,
    hours: str = "9:00-18:00",
    duration: str = "2",
    status: str = "open",
) -> Poi:
    return Poi(
        id=poi_id,
        name=poi_id,
        lat=lat,
        lng=lng,
        coord_source="test",
        opening_hours=hours,
        ticket_price="免费",
        suggested_duration_hours=duration,
        source_urls=["http://example.com"],
        verified_at="2026-12-09",
        status=status,
    )


# --- 地理聚类分区 ---


def test_cluster_splits_geographic_groups() -> None:
    pois = [
        poi("a1", 30.65, 104.05),
        poi("a2", 30.66, 104.06),
        poi("a3", 30.64, 104.04),
        poi("b1", 30.75, 104.13),
        poi("b2", 30.76, 104.14),
        poi("b3", 30.74, 104.12),
    ]
    result = ro.cluster_pois(pois, 2)
    groups = [set(p.id for p in cluster) for cluster in result.clusters]
    assert len(result.clusters) == 2
    assert {"a1", "a2", "a3"} in groups
    assert {"b1", "b2", "b3"} in groups


def test_cluster_is_deterministic() -> None:
    pois = [poi(f"p{i}", 30.6 + i * 0.01, 104.0 + i * 0.01) for i in range(6)]
    first = ro.cluster_pois(pois, 3)
    second = ro.cluster_pois(list(reversed(pois)), 3)
    assert [[p.id for p in c] for c in first.clusters] == [[p.id for p in c] for c in second.clusters]


def test_cluster_excludes_pois_without_coordinates() -> None:
    result = ro.cluster_pois([poi("with", 30.65, 104.05), poi("without", None, None)], 1)
    assert [p.id for p in result.no_coord] == ["without"]
    assert [p.id for p in result.clusters[0]] == ["with"]


def test_cluster_excludes_closed_pois() -> None:
    result = ro.cluster_pois([poi("open"), poi("closed", status="closed")], 1)
    assert [p.id for p in result.closed] == ["closed"]


def test_cluster_packs_pois_instead_of_padding_empty_days() -> None:
    """景点比天数少时按每天至少 min_per_day 个压缩分区，不退化成一天一个景点。"""
    result = ro.cluster_pois([poi("a"), poi("b")], 3)
    assert len(result.clusters) == 1
    assert sum(len(c) for c in result.clusters) == 2


def test_cluster_keeps_requested_days_when_pois_are_enough() -> None:
    pois = [poi(f"p{i}", 30.6 + i * 0.01, 104.0 + i * 0.01) for i in range(6)]
    result = ro.cluster_pois(pois, 3)
    assert len(result.clusters) == 3


def test_cluster_rejects_non_positive_min_per_day() -> None:
    with pytest.raises(ValueError):
        ro.cluster_pois([poi("a")], 1, min_per_day=0)


def test_cluster_rejects_non_positive_day_count() -> None:
    with pytest.raises(ValueError):
        ro.cluster_pois([poi("a")], 0)


# --- 建议时长解析 ---


def test_parse_duration_uses_upper_bound_of_range() -> None:
    assert ro.parse_duration_hours("3-5（经验值，官网未给建议时长）") == 5.0


def test_parse_duration_single_value() -> None:
    assert ro.parse_duration_hours("3（官网明确：游览约需 3 小时）") == 3.0


def test_parse_duration_unverified_is_none() -> None:
    assert ro.parse_duration_hours("未获取") is None


# --- 贪心插入排线 ---


def test_plan_day_picks_nearest_feasible_first() -> None:
    a = poi("a", 30.65, 104.05)
    b = poi("b", 30.66, 104.06)
    matrix = {("hotel", "a"): 30, ("hotel", "b"): 60, ("a", "b"): 20, ("b", "a"): 20}
    route = ro.plan_day([b, a], matrix, start_time=time(9, 0), end_time=time(18, 0), date=TUESDAY, anchor_id="hotel")
    assert [s.poi_id for s in route.stops] == ["a", "b"]
    assert route.stops[0].start == time(9, 30)
    assert route.stops[0].commute_minutes == 30
    assert route.stops[0].end == time(11, 30)
    assert route.stops[1].start == time(11, 50)
    assert route.skipped == []


def test_plan_day_waits_for_opening_time() -> None:
    p = poi("p", hours="10:00-18:00")
    route = ro.plan_day(
        [p], {("hotel", "p"): 30}, start_time=time(9, 0), end_time=time(18, 0), date=TUESDAY, anchor_id="hotel"
    )
    assert route.stops[0].start == time(10, 0)


def test_plan_day_skips_poi_without_commute_entry() -> None:
    route = ro.plan_day([poi("p")], {}, start_time=time(9, 0), end_time=time(18, 0), date=TUESDAY, anchor_id="hotel")
    assert route.stops == []
    assert "通勤矩阵" in route.skipped[0].reason


def test_plan_day_skips_unverified_opening_hours() -> None:
    p = poi("p", hours="未获取")
    route = ro.plan_day(
        [p], {("hotel", "p"): 10}, start_time=time(9, 0), end_time=time(18, 0), date=TUESDAY, anchor_id="hotel"
    )
    assert route.stops == []
    assert "开放时间" in route.skipped[0].reason


def test_plan_day_skips_ambiguous_opening_hours() -> None:
    p = poi("p", hours="9:00-18:00；节假日延时为 8:30-18:30")
    route = ro.plan_day(
        [p], {("hotel", "p"): 10}, start_time=time(9, 0), end_time=time(18, 0), date=TUESDAY, anchor_id="hotel"
    )
    assert route.stops == []
    assert "开放时间" in route.skipped[0].reason


def test_plan_day_skips_arrival_after_last_entry() -> None:
    p = poi("p", hours="9:00-18:00（17:00 停止入馆）")
    route = ro.plan_day(
        [p], {("hotel", "p"): 500}, start_time=time(9, 0), end_time=time(20, 0), date=TUESDAY, anchor_id="hotel"
    )
    assert route.stops == []
    assert "停止入馆" in route.skipped[0].reason


def test_plan_day_skips_closed_weekday() -> None:
    p = poi("p", hours="9:00-17:00；周一闭馆")
    route = ro.plan_day(
        [p], {("hotel", "p"): 10}, start_time=time(9, 0), end_time=time(18, 0), date=MONDAY, anchor_id="hotel"
    )
    assert route.stops == []
    assert "闭馆" in route.skipped[0].reason


def test_plan_day_skips_unverified_duration() -> None:
    p = poi("p", duration="未获取")
    route = ro.plan_day(
        [p], {("hotel", "p"): 10}, start_time=time(9, 0), end_time=time(18, 0), date=TUESDAY, anchor_id="hotel"
    )
    assert route.stops == []
    assert "建议时长" in route.skipped[0].reason


def test_plan_day_respects_day_end() -> None:
    p = poi("p", duration="3")
    route = ro.plan_day(
        [p], {("hotel", "p"): 30}, start_time=time(9, 0), end_time=time(12, 0), date=TUESDAY, anchor_id="hotel"
    )
    assert route.stops == []
    assert "当日结束" in route.skipped[0].reason


def test_plan_day_records_assumption_when_no_anchor() -> None:
    route = ro.plan_day([poi("p")], {}, start_time=time(9, 0), end_time=time(18, 0), date=TUESDAY)
    assert route.stops[0].commute_minutes == 0
    assert any("首站" in note for note in route.assumptions)


# --- 远郊景点单独成天 ---


def test_far_suburb_gets_its_own_day() -> None:
    pois = [
        poi("city1", 30.65, 104.05),
        poi("city2", 30.66, 104.06),
        poi("city3", 30.64, 104.04),
        poi("city4", 30.67, 104.07),
        poi("far", 31.00, 103.62),
    ]
    result = ro.cluster_pois(pois, 3, min_per_day=2, far_suburb_ids={"far"})
    groups = [[p.id for p in cluster] for cluster in result.clusters]
    assert ["far"] in groups  # 远郊单独一天，不混排
    assert all(len(group) >= 2 for group in groups if group != ["far"])


def test_far_suburb_respects_day_limit() -> None:
    pois = [
        poi("city1"), poi("city2"),
        poi("far1", 31.00, 103.62), poi("far2", 31.01, 103.60),
    ]
    result = ro.cluster_pois(pois, 2, min_per_day=1, far_suburb_ids={"far1", "far2"})
    # 天数只有 2，全部给远郊，主城景点不排
    assert len(result.clusters) == 2
    assert all(len(cluster) == 1 for cluster in result.clusters)


def test_load_far_suburb_ids_reads_config() -> None:
    ids = ro.load_far_suburb_ids()
    assert "dujiangyan" in ids
