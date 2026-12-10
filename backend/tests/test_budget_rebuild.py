"""导出 / 增量修改 / 主链路三处预算必须一致；门票按人数计；未获取票价按占位价计入。"""

from __future__ import annotations

import datetime

import pytest
from fastapi.testclient import TestClient

from app.agent.graph import default_poi_source, run_trip
from app.main import app
from app.models.budget import BudgetItem
from app.models.itinerary import DayPlan, Itinerary, Stop
from app.models.poi import UNVERIFIED, Poi
from app.models.requirement import TripRequirement
from app.services import budget_rebuild, itinerary_store, ticket_budget

FULL_TEXT = "重庆 → 成都 3 天 2 晚，预算 3000，2 人，喜欢美食"

client = TestClient(app)


def _poi(pid: str, name: str, ticket: str) -> Poi:
    return Poi(
        id=pid,
        name=name,
        lat=30.65,
        lng=104.06,
        coord_source="test",
        opening_hours="9:00-18:00",
        ticket_price=ticket,
        suggested_duration_hours="2",
        source_urls=["https://example.com"],
        verified_at="2026-12-10",
    )


def _days(*poi_ids: str) -> list[DayPlan]:
    return [
        DayPlan(
            day_index=1,
            stops=[
                Stop(
                    kind="poi",
                    poi_id=pid,
                    name=pid,
                    start=datetime.time(9, 30),
                    end=datetime.time(11, 30),
                )
                for pid in poi_ids
            ],
        )
    ]


def _req(people: int = 2) -> TripRequirement:
    return TripRequirement(
        origin_city="重庆",
        destination_city="成都",
        days=1,
        nights=0,
        people=people,
        total_budget=3000,
    )


def _trip_json_with(poi_id: str) -> dict:
    return Itinerary(requirement=_req(), days=_days(poi_id)).model_dump(mode="json")


# --- 导出合计必须等于主链路合计 ---------------------------------------------


def test_export_total_equals_main_chain_total() -> None:
    """回归：导出曾经只传门票分项，跨城交通整项丢失（页面 1930 / 导出 1590）。"""
    result = run_trip(FULL_TEXT)
    assert result.itinerary is not None
    chain_total = result.itinerary.budget.total

    res = client.post(
        "/api/trip/export",
        json={"itinerary": result.itinerary.model_dump(mode="json")},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["budget"]["total"] == pytest.approx(chain_total)
    transport = sum(
        i["amount"] for i in body["budget"]["items"] if i["category"] == "transport"
    )
    assert transport > 0, "导出不能把跨城交通算成 0"
    assert f"**¥{chain_total:.0f}**" in body["markdown"]


def test_export_rebuild_uses_same_function_as_main_chain() -> None:
    """三处共用同一份重建逻辑：导出结果与 rebuild_budget 直接算出来的一致。"""
    result = run_trip(FULL_TEXT)
    assert result.itinerary is not None
    itinerary = result.itinerary
    pois = default_poi_source(itinerary.requirement.destination_city)
    rebuilt = budget_rebuild.rebuild_budget(
        itinerary.requirement,
        itinerary.days,
        pois,
        [i for i in itinerary.budget.items if i.category == "transport"],
    )
    assert rebuilt.total == pytest.approx(itinerary.budget.total)


# --- 门票必须乘人数 ---------------------------------------------------------


def test_ticket_amount_multiplies_people() -> None:
    pois = [_poi("a", "甲", "50 元"), _poi("b", "乙", "80 元")]
    items = ticket_budget.build_ticket_items(_days("a", "b"), pois, people=2)
    verified = next(i for i in items if i.source == "actual")
    assert verified.amount == pytest.approx((50 + 80) * 2)


def test_ticket_amount_for_one_person_unchanged() -> None:
    pois = [_poi("a", "甲", "50 元")]
    items = ticket_budget.build_ticket_items(_days("a"), pois, people=1)
    assert next(i for i in items if i.source == "actual").amount == 50.0


# --- 未获取票价必须计入合计 -------------------------------------------------


def test_unverified_ticket_is_counted_as_placeholder() -> None:
    pois = [_poi("a", "甲", "50 元"), _poi("b", "乙", UNVERIFIED)]
    items = ticket_budget.build_ticket_items(_days("a", "b"), pois, people=2)
    placeholder = next(i for i in items if i.source == "ticket_placeholder")
    # 占位单价 = 景点库已核实成人票价中位数（这里只有 50）
    assert placeholder.amount == pytest.approx(50 * 2)
    assert placeholder.verified is False
    assert "乙" in placeholder.note


def test_undecidable_ticket_text_is_also_placeholder() -> None:
    text = "常设展免费预约入馆；特展单人票 50 元/人、优待票 25 元/人"
    pois = [_poi("a", "甲", "80 元"), _poi("b", "乙", text)]
    items = ticket_budget.build_ticket_items(_days("a", "b"), pois, people=1)
    placeholder = next(i for i in items if i.source == "ticket_placeholder")
    assert placeholder.amount == pytest.approx(80)
    assert "无法唯一确定" in placeholder.note


def test_placeholder_unit_price_is_median_of_verified_paid_prices() -> None:
    pois = [
        _poi("a", "甲", "10 元"),
        _poi("b", "乙", "50 元"),
        _poi("c", "丙", "50 元"),
        _poi("d", "丁", "55 元"),
        _poi("e", "戊", "80 元"),
        _poi("f", "己", "免费"),
        _poi("g", "庚", UNVERIFIED),
    ]
    items = ticket_budget.build_ticket_items(_days("g"), pois, people=1)
    placeholder = next(i for i in items if i.source == "ticket_placeholder")
    assert placeholder.amount == pytest.approx(50.0)
    assert "中位数" in placeholder.note


def test_placeholder_falls_back_when_library_has_no_paid_price() -> None:
    pois = [_poi("a", "甲", UNVERIFIED), _poi("b", "乙", "免费")]
    items = ticket_budget.build_ticket_items(_days("a"), pois, people=1)
    placeholder = next(i for i in items if i.source == "ticket_placeholder")
    assert placeholder.amount > 0, "全库无正价样本时也必须给出占位价，不能按 0 计入"
    assert placeholder.verified is False


def test_verified_and_placeholder_are_separate_items() -> None:
    pois = [_poi("a", "甲", "50 元"), _poi("b", "乙", UNVERIFIED)]
    items = ticket_budget.build_ticket_items(_days("a", "b"), pois, people=1)
    assert [i.source for i in items] == ["actual", "ticket_placeholder"]
    assert items[0].verified is True
    assert items[1].verified is False


def test_placeholder_ticket_counts_toward_budget_total() -> None:
    """红线：不存在「不计入合计」的项。"""
    pois = [_poi("a", "甲", "50 元"), _poi("b", "乙", UNVERIFIED)]
    summary = budget_rebuild.rebuild_budget(_req(people=1), _days("a", "b"), pois)
    assert summary.by_category("ticket") == pytest.approx(100.0)
    assert summary.unverified_total >= 50.0


# --- 冻结交通取后端存档 -----------------------------------------------------


def _change_payload(itinerary_id: str | None) -> dict:
    payload = {
        "itinerary": _trip_json_with("wuhou_shrine"),
        "change": {
            "kind": "swap_poi",
            "day_index": 1,
            "old_poi_id": "wuhou_shrine",
            "new_poi_id": "dufu_thatched_cottage",
        },
    }
    if itinerary_id is not None:
        payload["itinerary_id"] = itinerary_id
    return payload


def test_change_uses_frozen_transport_from_store(monkeypatch) -> None:
    """冻结项必须取原行程里的交通项，不能每次重新查（实时票价不缓存）。"""
    itinerary_store.clear()
    frozen = BudgetItem(
        category="transport",
        label="跨城交通（存档）",
        amount=340.0,
        source="snapshot",
        verified=False,
        note="原行程存档",
    )
    itinerary_id = itinerary_store.register([frozen], ["存档说明"])

    def boom(requirement):
        raise AssertionError("有存档时不得重新查询跨城交通")

    monkeypatch.setattr("app.main.plan_transport_for", boom)

    res = client.post("/api/trip/change", json=_change_payload(itinerary_id))
    assert res.status_code == 200
    body = res.json()
    assert body.get("error") is None, body
    transport = [
        i for i in body["itinerary"]["budget"]["items"] if i["category"] == "transport"
    ]
    assert transport and transport[0]["amount"] == 340.0
    assert body["itinerary_id"]


def test_change_without_store_falls_back_to_requery(monkeypatch) -> None:
    itinerary_store.clear()
    from app.agents import transport_agent

    plan = transport_agent.TransportPlan()
    plan.item = BudgetItem(
        category="transport",
        label="跨城交通（重查）",
        amount=400.0,
        source="snapshot",
        verified=False,
    )
    monkeypatch.setattr("app.main.plan_transport_for", lambda requirement: plan)

    res = client.post("/api/trip/change", json=_change_payload(None))
    body = res.json()
    assert body.get("error") is None, body
    transport = [
        i for i in body["itinerary"]["budget"]["items"] if i["category"] == "transport"
    ]
    assert transport and transport[0]["amount"] == 400.0
    assert any("未找到后端行程存档" in n for n in body["notes"])


def test_export_uses_frozen_transport_from_store(monkeypatch) -> None:
    itinerary_store.clear()
    frozen = BudgetItem(
        category="transport",
        label="跨城交通（存档）",
        amount=340.0,
        source="snapshot",
        verified=False,
    )
    itinerary_id = itinerary_store.register([frozen], [])

    def boom(requirement):
        raise AssertionError("有存档时导出不得重新查询跨城交通")

    monkeypatch.setattr("app.main.plan_transport_for", boom)

    res = client.post(
        "/api/trip/export",
        json={
            "itinerary": _trip_json_with("wuhou_shrine"),
            "itinerary_id": itinerary_id,
        },
    )
    assert res.status_code == 200
    body = res.json()
    transport = [i for i in body["budget"]["items"] if i["category"] == "transport"]
    assert transport and transport[0]["amount"] == 340.0
