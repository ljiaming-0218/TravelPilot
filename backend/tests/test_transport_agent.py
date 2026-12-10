from __future__ import annotations

import datetime

import pytest
from pydantic import ValidationError

from app.agents import transport_agent as ta
from app.models.budget import BudgetItem


def option(**overrides: object) -> ta.TransportOption:
    data: dict[str, object] = {
        "mode": "train",
        "code": "G8613",
        "dep_station": "重庆北",
        "arr_station": "成都东",
        "depart_time": "08:12",
        "arrive_time": "09:30",
        "duration_minutes": 78,
        "seat_class": "二等座",
        "price": 154.0,
        "queried_at": "2026-12-09T17:00:00+08:00",
        "source_url": "https://cmcp.variflight.com/tools",
    }
    data.update(overrides)
    return ta.TransportOption.model_validate(data)


# --- 模型约束 -----------------------------------------------------------------


def test_option_requires_price_and_queried_at() -> None:
    """价格与查询时间必须同时存在，否则等于把旧价格当现价展示。"""
    with pytest.raises(ValidationError):
        ta.TransportOption.model_validate(
            {
                "mode": "train",
                "code": "G8613",
                "dep_station": "重庆北",
                "arr_station": "成都东",
                "depart_time": "08:12",
                "arrive_time": "09:30",
                "duration_minutes": 78,
                "seat_class": "二等座",
                "source_url": "https://example.com",
            }
        )


def test_option_requires_source_url() -> None:
    """无来源的价格不采信。"""
    with pytest.raises(ValidationError):
        option(source_url="")


def test_option_rejects_negative_price() -> None:
    with pytest.raises(ValidationError):
        option(price=-1)


def test_option_rejects_unknown_mode() -> None:
    with pytest.raises(ValidationError):
        option(mode="bus")


# --- 筛选 ---------------------------------------------------------------------


def test_select_prefers_train_by_default() -> None:
    """默认假设是高铁优先，所以有直达高铁时不选飞机。"""
    train = option()
    flight = option(mode="flight", code="CA4312", seat_class="经济舱", price=520.0, duration_minutes=70)
    picked = ta.select_transport([flight, train])
    assert picked is not None
    assert picked.mode == "train"


def test_select_respects_explicit_flight_preference() -> None:
    train = option()
    flight = option(mode="flight", code="CA4312", seat_class="经济舱", price=520.0, duration_minutes=70)
    picked = ta.select_transport([flight, train], preference="flight")
    assert picked is not None
    assert picked.mode == "flight"


def test_select_picks_cheapest_within_same_mode() -> None:
    cheap = option(code="G8615", price=154.0)
    pricey = option(code="G8617", price=199.0)
    picked = ta.select_transport([pricey, cheap])
    assert picked is not None
    assert picked.code == "G8615"


def test_select_is_deterministic_for_ties() -> None:
    a = option(code="G1", price=154.0)
    b = option(code="G2", price=154.0)
    first = ta.select_transport([a, b])
    second = ta.select_transport([b, a])
    assert first is not None and second is not None
    assert first.code == second.code


def test_select_returns_none_when_no_options() -> None:
    assert ta.select_transport([]) is None


def test_select_skips_options_without_price() -> None:
    """缺价格的候选不能参与排序，否则会选出「看起来最便宜」的假选项。"""
    with pytest.raises(ValidationError):
        option(price=None)
    unpriced = option(code="G9999")
    priced = option(code="G8613", price=154.0)
    picked = ta.select_transport([unpriced, priced])
    assert picked is not None
    assert picked.code == "G8613"


# --- 预算回填 -----------------------------------------------------------------


def test_budget_item_is_actual_and_scales_with_people() -> None:
    picked = option(price=154.0)
    item = ta.transport_budget_item(picked, people=2, legs=2)
    assert isinstance(item, BudgetItem)
    assert item.category == "transport"
    assert item.source == "actual"
    assert item.amount == 154.0 * 2 * 2
    assert item.verified is True


def test_budget_item_note_carries_price_timestamp_and_disclaimer() -> None:
    """所有价格必须标查询时间并写明以预订页为准。"""
    item = ta.transport_budget_item(option(), people=2, legs=2)
    assert "2026-12-09" in item.note
    assert "预订" in item.note


def test_budget_item_labels_seat_class_and_code() -> None:
    item = ta.transport_budget_item(option(), people=2, legs=2)
    assert "G8613" in item.label
    assert "二等座" in item.label


# --- 票价不缓存 ---------------------------------------------------------------


def test_snapshot_price_older_than_one_hour_is_rejected() -> None:
    """票价与余票不缓存：超过 1 小时的快照不能当现价用。"""
    fresh = option(queried_at="2026-12-09T17:00:00+08:00")
    stale = option(code="G0001", queried_at="2026-12-09T15:00:00+08:00")
    now = datetime.datetime.fromisoformat("2026-12-09T17:30:00+08:00")
    kept = ta.drop_stale_prices([fresh, stale], now=now)
    assert [o.code for o in kept] == ["G8613"]


def test_stale_drop_records_reason_not_silent() -> None:
    stale = option(code="G0001", queried_at="2026-12-09T15:00:00+08:00")
    now = datetime.datetime.fromisoformat("2026-12-09T17:30:00+08:00")
    kept, dropped = ta.drop_stale_prices([stale], now=now, with_reasons=True)
    assert kept == []
    assert len(dropped) == 1
    assert "G0001" in dropped[0]


def test_fresh_price_within_window_is_kept() -> None:
    fresh = option(queried_at="2026-12-09T17:00:00+08:00")
    now = datetime.datetime.fromisoformat("2026-12-09T17:30:00+08:00")
    assert ta.drop_stale_prices([fresh], now=now) == [fresh]


# --- 下单入口 -----------------------------------------------------------------


def test_booking_links_are_official_and_never_auto_order() -> None:
    """不碰支付、不自动下单：只给官方查询入口链接。"""
    links = ta.booking_links("重庆", "成都", "2026-12-20")
    assert links
    for link in links:
        assert link.url.startswith("https://")
        assert "12306.cn" in link.url or "variflight" in link.url


def test_booking_links_never_contain_price() -> None:
    """链接只是入口，不能在链接里塞价格当报价。"""
    for link in ta.booking_links("重庆", "成都", "2026-12-20"):
        assert not any(ch.isdigit() for ch in link.label.replace("12306", ""))


# --- 降级 ---------------------------------------------------------------------


def test_missing_date_does_not_fabricate_query() -> None:
    """没有出发日期就查不了真实票价，不能编一个日期去查。"""
    result = ta.plan_transport(
        origin="重庆",
        destination="成都",
        depart_date=None,
        people=2,
        options=[],
    )
    assert result.item is None
    assert result.notes
    assert any("日期" in n for n in result.notes)


def test_plan_transport_builds_item_from_options() -> None:
    result = ta.plan_transport(
        origin="重庆",
        destination="成都",
        depart_date=datetime.date(2026, 12, 20),
        people=2,
        options=[option()],
        now=datetime.datetime.fromisoformat("2026-12-09T17:30:00+08:00"),
    )
    assert result.item is not None
    assert result.item.source == "actual"
    assert result.picked is not None


def test_plan_transport_without_options_keeps_unpriced() -> None:
    """拿不到车次就保持 unpriced，不能退回去编一个价格。"""
    result = ta.plan_transport(
        origin="重庆",
        destination="成都",
        depart_date=datetime.date(2026, 12, 20),
        people=2,
        options=[],
    )
    assert result.item is None
    assert any("未获取" in n or "无" in n for n in result.notes)


# --- 离线快照价 ---------------------------------------------------------------


def test_snapshot_price_is_kept_but_never_dropped_as_stale() -> None:
    """离线快照价不参与 1 小时窗口，否则演示永远拿不到交通价；代价是必须标未核实。"""
    snap = option(price_source="snapshot", queried_at="2026-11-01T10:00:00+08:00")
    now = datetime.datetime.fromisoformat("2026-12-10T10:00:00+08:00")
    kept, dropped = ta.drop_stale_prices([snap], now=now, with_reasons=True)
    assert kept == [snap]
    assert dropped == []


def test_snapshot_budget_item_is_never_marked_verified() -> None:
    item = ta.transport_budget_item(option(price_source="snapshot"), people=2, legs=2)
    assert item.source == "snapshot"
    assert item.verified is False
    assert "非现价" in item.note
    assert "12306" in item.note


def test_plan_notes_that_snapshot_price_is_not_current() -> None:
    result = ta.plan_transport(
        origin="重庆",
        destination="成都",
        depart_date=datetime.date(2026, 12, 20),
        people=2,
        options=[option(price_source="snapshot")],
        now=datetime.datetime.fromisoformat("2026-12-10T10:00:00+08:00"),
    )
    assert result.item is not None
    assert any("非现价" in n for n in result.notes)


def test_plan_notes_when_snapshot_date_differs_from_trip_date() -> None:
    result = ta.plan_transport(
        origin="重庆",
        destination="成都",
        depart_date=datetime.date(2026, 12, 20),
        people=2,
        options=[option(price_source="snapshot", quoted_for_date="2026-12-14")],
        now=datetime.datetime.fromisoformat("2026-12-10T10:00:00+08:00"),
    )
    assert any("2026-12-14" in n for n in result.notes)


def test_real_snapshot_marks_every_entry_as_snapshot() -> None:
    """本地快照里的价格一律是快照价，不能因为来自文件就被当成工具现价。"""
    options = ta.StaticTransportProvider.from_json().search(
        "重庆", "成都", datetime.date(2026, 12, 20)
    )
    assert options
    assert all(o.price_source == "snapshot" for o in options)


# --- provider 接口 ------------------------------------------------------------


def test_static_provider_reads_snapshot_file(tmp_path) -> None:
    import json

    snapshot = tmp_path / "transport.json"
    snapshot.write_text(
        json.dumps(
            {
                "routes": {
                    "重庆-成都": [option().model_dump(mode="json")],
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    provider = ta.StaticTransportProvider.from_json(snapshot)
    found = provider.search("重庆", "成都", datetime.date(2026, 12, 20))
    assert len(found) == 1
    assert found[0].code == "G8613"


def test_static_provider_returns_empty_for_unknown_route(tmp_path) -> None:
    import json

    snapshot = tmp_path / "transport.json"
    snapshot.write_text(json.dumps({"routes": {}}, ensure_ascii=False), encoding="utf-8")
    provider = ta.StaticTransportProvider.from_json(snapshot)
    assert provider.search("北京", "广州", datetime.date(2026, 12, 20)) == []
