from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.models.poi import UNVERIFIED, Poi

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
POI_FILE = DATA_DIR / "chengdu_poi.json"
EXPECTED_COUNT = 20


@pytest.fixture(scope="module")
def pois() -> list[Poi]:
    raw = json.loads(POI_FILE.read_text(encoding="utf-8"))
    return [Poi.model_validate(item) for item in raw["pois"]]


def test_poi_count(pois: list[Poi]) -> None:
    assert len(pois) == EXPECTED_COUNT


def test_ids_unique(pois: list[Poi]) -> None:
    ids = [p.id for p in pois]
    assert len(set(ids)) == len(ids)


def test_verified_facts_have_sources(pois: list[Poi]) -> None:
    """门票 / 开放时间 / 坐标只要有值，就必须有来源支撑。"""
    for p in pois:
        has_fact = (
            p.opening_hours != UNVERIFIED
            or p.ticket_price != UNVERIFIED
            or p.lat is not None
        )
        if has_fact:
            assert p.source_urls, f"{p.id} 有已核实字段但没有来源"


def test_price_and_hours_never_blank(pois: list[Poi]) -> None:
    for p in pois:
        for field in ("ticket_price", "opening_hours"):
            assert getattr(p, field).strip(), f"{p.id}.{field} 为空"


def test_no_blank_strings(pois: list[Poi]) -> None:
    for p in pois:
        for field in ("name", "coord_source", "suggested_duration_hours", "verified_at"):
            assert getattr(p, field).strip(), f"{p.id}.{field} 为空"


def test_coordinates_are_paired(pois: list[Poi]) -> None:
    for p in pois:
        assert (p.lat is None) == (p.lng is None), f"{p.id} 坐标只给了一半"
        if p.lat is not None:
            assert 30.0 < p.lat < 31.5 and 103.0 < p.lng < 104.5, f"{p.id} 坐标不在成都范围内"


def test_verified_at_format(pois: list[Poi]) -> None:
    for p in pois:
        assert len(p.verified_at) == 10 and p.verified_at[4] == "-", f"{p.id}.verified_at 应为 YYYY-MM-DD"


def test_closed_pois_explain_why(pois: list[Poi]) -> None:
    for p in pois:
        if p.status == "closed":
            assert p.closed_note.strip(), f"{p.id} 标记闭馆但没写原因"


def test_verified_fact_without_source_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Poi.model_validate(
            {
                "id": "x",
                "name": "x",
                "opening_hours": "09:00-17:00",
                "ticket_price": "免费",
                "suggested_duration_hours": "1-2 小时",
                "source_urls": [],
                "verified_at": "2026-12-09",
            }
        )


def test_all_unverified_placeholder_is_allowed() -> None:
    poi = Poi.model_validate(
        {
            "id": "x",
            "name": "x",
            "opening_hours": UNVERIFIED,
            "ticket_price": UNVERIFIED,
            "suggested_duration_hours": UNVERIFIED,
            "source_urls": [],
            "verified_at": "2026-12-09",
        }
    )
    assert not poi.has_verified("opening_hours")
