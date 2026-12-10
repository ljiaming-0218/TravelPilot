from __future__ import annotations

import json
from pathlib import Path

from app.models.poi import UNVERIFIED, Poi
from app.services.duration_assumptions import load_assumptions, planning_duration

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
TABLE = load_assumptions()


def make_poi(poi_id: str, duration: str) -> Poi:
    return Poi(
        id=poi_id,
        name=poi_id,
        opening_hours="9:00-18:00",
        ticket_price="免费",
        suggested_duration_hours=duration,
        source_urls=["https://example.com"],
        verified_at="2026-12-10",
    )


def test_every_poi_without_official_duration_has_planning_assumption() -> None:
    raw = json.loads((DATA_DIR / "chengdu_poi.json").read_text(encoding="utf-8"))
    for item in raw["pois"]:
        text = item["suggested_duration_hours"]
        if UNVERIFIED in text or "经验值" in text:
            assert item["id"] in TABLE, f"{item['id']} 缺少规划假设"


def test_assumption_is_explicitly_labelled() -> None:
    label, note = planning_duration(make_poi("qingyang_palace", UNVERIFIED), TABLE)
    assert label == "1 小时（规划假设，非官方建议时长）"
    assert note is not None and "未获取" in note and "规划假设" in note


def test_empirical_duration_keeps_its_warning_word() -> None:
    _, note = planning_duration(make_poi("wuhou_shrine", "2-3（经验值，官网未给建议时长）"), TABLE)
    assert note is not None and "经验值" in note


def test_verified_duration_is_untouched() -> None:
    text = "3（官网明确：游览约需 3 小时）"
    label, note = planning_duration(make_poi("dujiangyan", text), TABLE)
    assert label == text
    assert note is None


def test_unknown_poi_uses_default_with_note() -> None:
    label, note = planning_duration(make_poi("unknown", UNVERIFIED), TABLE, default_hours=2.0)
    assert label == "2 小时（规划假设，非官方建议时长）"
    assert note is not None and "统一默认值" in note


def test_assumption_does_not_mutate_poi() -> None:
    poi = make_poi("qingyang_palace", UNVERIFIED)
    planning_duration(poi, TABLE)
    assert poi.suggested_duration_hours == UNVERIFIED
