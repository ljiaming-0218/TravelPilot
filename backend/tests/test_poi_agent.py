from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agents.poi_agent import (
    POI_PATH,
    AmapPoiResult,
    apply_amap_supplement,
    load_local_pois,
    merge_preferences,
    select_candidates,
)
from app.models.poi import UNVERIFIED, Poi


def make_poi(**overrides: object) -> Poi:
    data: dict[str, object] = {
        "id": "p1",
        "name": "甲景点",
        "opening_hours": UNVERIFIED,
        "ticket_price": UNVERIFIED,
        "suggested_duration_hours": "2 小时",
        "suitable_for": ["美食"],
        "verified_at": "2026-12-09",
        "source_urls": ["https://example.org/a"],
    }
    data.update(overrides)
    return Poi.model_validate(data)


# --- 本地优先 ---------------------------------------------------------------


def test_load_local_pois_reads_project_data() -> None:
    pois = load_local_pois()
    assert len(pois) == 20
    assert all(isinstance(p, Poi) for p in pois)


def test_local_pois_are_used_without_network() -> None:
    pois = load_local_pois()
    assert any(p.id == "wuhou_shrine" for p in pois)


def test_amap_result_is_only_applied_to_missing_fields() -> None:
    local = make_poi(opening_hours="09:00-17:00", ticket_price="50 元")
    supplement = AmapPoiResult(
        poi_id="p1",
        opening_hours="08:00-18:00",
        ticket_price="60 元",
        source_url="https://restapi.amap.com/v3/place/detail",
    )
    merged = apply_amap_supplement(local, supplement)
    assert merged.opening_hours == "09:00-17:00"
    assert merged.ticket_price == "50 元"


def test_amap_result_fills_missing_field_and_records_source() -> None:
    local = make_poi()
    supplement = AmapPoiResult(
        poi_id="p1",
        opening_hours="08:00-18:00",
        ticket_price=None,
        source_url="https://restapi.amap.com/v3/place/detail",
    )
    merged = apply_amap_supplement(local, supplement)
    assert merged.opening_hours == "08:00-18:00"
    assert merged.ticket_price == UNVERIFIED
    assert "https://restapi.amap.com/v3/place/detail" in merged.source_urls


def test_amap_supplement_does_not_touch_coordinates_without_explicit_pair() -> None:
    local = make_poi(lat=None, lng=None)
    supplement = AmapPoiResult(poi_id="p1", lat=30.65, lng=None, source_url="https://amap")
    merged = apply_amap_supplement(local, supplement)
    assert merged.lat is None
    assert merged.lng is None


def test_amap_supplement_applies_complete_coordinate_pair() -> None:
    local = make_poi(lat=None, lng=None)
    supplement = AmapPoiResult(
        poi_id="p1",
        lat=30.65,
        lng=104.07,
        coord_source="高德 POI 详情（GCJ-02）",
        source_url="https://amap",
    )
    merged = apply_amap_supplement(local, supplement)
    assert merged.lat == 30.65
    assert merged.lng == 104.07
    assert "GCJ-02" in merged.coord_source


def test_supplement_requires_source_url() -> None:
    local = make_poi()
    supplement = AmapPoiResult(poi_id="p1", opening_hours="08:00-18:00", source_url="")
    merged = apply_amap_supplement(local, supplement)
    assert merged.opening_hours == UNVERIFIED


# --- 候选筛选 ---------------------------------------------------------------


def test_closed_pois_are_excluded_from_candidates() -> None:
    pois = [make_poi(id="open1"), make_poi(id="closed1", status="closed", closed_note="闭馆")]
    selected = select_candidates(pois, preferences=[], limit=10)
    assert [p.id for p in selected] == ["open1"]


def test_preferences_rank_matching_pois_first() -> None:
    pois = [
        make_poi(id="a", suitable_for=["历史"]),
        make_poi(id="b", suitable_for=["美食", "夜游"]),
    ]
    selected = select_candidates(pois, preferences=["美食"], limit=10)
    assert selected[0].id == "b"


def test_priced_poi_ranks_before_unpriced_on_tie() -> None:
    """偏好命中数相同时，票价已核实的排前面：没票价的景点进预算表只能算 0。"""
    pois = [
        make_poi(id="a", ticket_price=UNVERIFIED),
        make_poi(id="b", ticket_price="50 元"),
    ]
    selected = select_candidates(pois, preferences=[], limit=10)
    assert [p.id for p in selected] == ["b", "a"]


def test_preference_hits_still_outrank_ticket_price() -> None:
    """票价只是次级排序键，不能盖过用户明说的偏好。"""
    pois = [
        make_poi(id="a", suitable_for=["美食"], ticket_price=UNVERIFIED),
        make_poi(id="b", suitable_for=[], ticket_price="50 元"),
    ]
    selected = select_candidates(pois, preferences=["美食"], limit=10)
    assert selected[0].id == "a"


def test_unparseable_ticket_text_counts_as_unpriced() -> None:
    """票价原文存在但解析不出唯一成人价，对预算表同样没有贡献。"""
    pois = [
        make_poi(id="a", ticket_price="常设展免费预约入馆；特展单人票 50 元/人"),
        make_poi(id="b", ticket_price="50 元"),
    ]
    selected = select_candidates(pois, preferences=[], limit=10)
    assert [p.id for p in selected] == ["b", "a"]


def test_candidate_limit_is_respected() -> None:
    pois = [make_poi(id=f"p{i}", suitable_for=["美食"]) for i in range(20)]
    selected = select_candidates(pois, preferences=["美食"], limit=8)
    assert len(selected) == 8


def test_selection_is_deterministic() -> None:
    pois = [make_poi(id=f"p{i}", suitable_for=["美食"]) for i in range(10)]
    first = select_candidates(pois, preferences=["美食"], limit=5)
    second = select_candidates(pois, preferences=["美食"], limit=5)
    assert [p.id for p in first] == [p.id for p in second]


def test_pois_without_tags_still_enter_candidate_pool() -> None:
    pois = [make_poi(id="a", suitable_for=[]), make_poi(id="b", suitable_for=["美食"])]
    selected = select_candidates(pois, preferences=["美食"], limit=10)
    assert {p.id for p in selected} == {"a", "b"}


def test_merge_preferences_dedupes_and_keeps_order() -> None:
    assert merge_preferences(["美食", "历史"], ["历史", "摄影"]) == ["美食", "历史", "摄影"]


def test_merge_preferences_drops_unknown_tags() -> None:
    assert merge_preferences(["美食"], ["随便逛逛"]) == ["美食"]


def test_poi_path_points_to_project_data() -> None:
    assert POI_PATH.name == "chengdu_poi.json"
    assert json.loads(POI_PATH.read_text(encoding="utf-8"))["pois"]
