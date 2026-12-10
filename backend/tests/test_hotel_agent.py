from __future__ import annotations

import datetime

import pytest
from pydantic import ValidationError

from app.agents import hotel_agent as ha
from app.models.budget import BudgetItem


def lead(**overrides: object) -> ha.HotelLead:
    data: dict[str, object] = {
        "name": "成都春熙路某某连锁酒店",
        "area": "春熙路",
        "source_url": "https://www.tavily.com/result/1",
        "snippet": "位于春熙路商圈，步行可达地铁站",
    }
    data.update(overrides)
    return ha.HotelLead.model_validate(data)


# --- 线索不做价格 -------------------------------------------------------------


def test_lead_has_no_price_field() -> None:
    """酒店线索只做线索不做价格：模型里根本不该有价格字段。"""
    assert "price" not in ha.HotelLead.model_fields
    assert "nightly_rate" not in ha.HotelLead.model_fields


def test_lead_rejects_price_field() -> None:
    with pytest.raises(ValidationError):
        ha.HotelLead.model_validate(
            {
                "name": "某酒店",
                "area": "春熙路",
                "source_url": "https://example.com",
                "snippet": "x",
                "price": 300,
            }
        )


def test_lead_requires_source_url() -> None:
    with pytest.raises(ValidationError):
        lead(source_url="")


def test_lead_rejects_blank_name() -> None:
    with pytest.raises(ValidationError):
        lead(name="   ")


# --- 搜索页链接 ---------------------------------------------------------------


def test_search_links_are_real_booking_entry_points() -> None:
    """只给真实预订搜索页链接，人工确认后用户自己下单。"""
    links = ha.search_links("成都", "春熙路", datetime.date(2026, 12, 20), nights=2)
    assert links
    for link in links:
        assert link.url.startswith("https://")
        assert link.label


def test_search_links_include_city_and_dates() -> None:
    links = ha.search_links("成都", "春熙路", datetime.date(2026, 12, 20), nights=2)
    joined = " ".join(link.url for link in links)
    assert "成都" in joined or "%E6%88%90%E9%83%BD" in joined
    assert "2026-12-20" in joined or "2026%2D12%2D20" in joined


def test_search_links_never_assert_price() -> None:
    """搜索页链接是入口，不能声称页面上是什么价格。"""
    for link in ha.search_links("成都", "春熙路", datetime.date(2026, 12, 20), nights=2):
        assert "元" not in link.label
        assert not any(ch.isdigit() for ch in link.label.replace("12306", ""))


# --- 外发字段 -----------------------------------------------------------------


def test_query_never_leaks_budget_or_dietary() -> None:
    """预算、偏好、过敏/忌口不外发给 Tavily。"""
    query = ha.build_query(
        city="成都",
        area="春熙路",
        lodging_pref="市中心连锁",
        budget=3000,
        dietary_restrictions=["花生过敏"],
        preferences=["美食"],
    )
    assert "3000" not in query
    assert "花生" not in query
    assert "过敏" not in query
    assert "美食" not in query
    assert "成都" in query


def test_query_includes_city_and_area() -> None:
    query = ha.build_query(city="成都", area="春熙路", lodging_pref=None, budget=None, dietary_restrictions=[], preferences=[])
    assert "成都" in query
    assert "春熙路" in query


# --- 预算口径 -----------------------------------------------------------------


def test_lodging_item_stays_city_median_and_is_marked_not_a_quote() -> None:
    """没有真实报价时住宿仍走区间中位数，但必须标注不是报价。"""
    item = ha.lodging_item(
        city="成都",
        nights=2,
        people=2,
        ranges={"chengdu": {"display_name": "成都", "lodging": {"min": 200, "max": 350, "median": 275, "scope": "市中心连锁酒店"}, "source": "经验区间，未核实"}},
        leads=[],
    )
    assert isinstance(item, BudgetItem)
    assert item.category == "lodging"
    assert item.source == "city_median"
    assert item.amount == 550.0
    assert "预订" in item.note


def test_lodging_item_note_points_to_search_links_when_leads_exist() -> None:
    item = ha.lodging_item(
        city="成都",
        nights=2,
        people=2,
        ranges={"chengdu": {"display_name": "成都", "lodging": {"min": 200, "max": 350, "median": 275}, "source": "经验区间，未核实"}},
        leads=[lead()],
    )
    assert "线索" in item.note


def test_leads_are_capped_to_avoid_noise() -> None:
    leads = [lead(name=f"酒店{i}") for i in range(20)]
    result = ha.plan_hotels(
        city="成都",
        area="春熙路",
        check_in=datetime.date(2026, 12, 20),
        nights=2,
        people=2,
        leads=leads,
        ranges={"chengdu": {"display_name": "成都", "lodging": {"min": 200, "max": 350, "median": 275}, "source": "经验区间，未核实"}},
    )
    assert len(result.leads) <= ha.MAX_LEADS


def test_plan_hotels_without_leads_still_returns_budget_item() -> None:
    """线索搜不到时预算表不能空着，也不能编酒店名。"""
    result = ha.plan_hotels(
        city="成都",
        area="春熙路",
        check_in=datetime.date(2026, 12, 20),
        nights=2,
        people=2,
        leads=[],
        ranges={"chengdu": {"display_name": "成都", "lodging": {"min": 200, "max": 350, "median": 275}, "source": "经验区间，未核实"}},
    )
    assert result.item is not None
    assert result.leads == []
    assert result.search_links


def test_lead_rejects_non_https_source() -> None:
    with pytest.raises(ValidationError):
        lead(source_url="http://insecure.example.com")


# --- 本地线索快照 -------------------------------------------------------------


def test_snapshot_leads_load_for_chengdu() -> None:
    """离线演示必须有真实线索快照，且线索里不能出现任何价格。"""
    leads = ha.StaticHotelProvider.from_json().search("成都")
    assert leads
    for item in leads:
        assert item.source_url.startswith("https://")
        assert "元" not in item.snippet
        assert "¥" not in item.snippet
