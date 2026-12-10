from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from app.models.budget import BudgetSummary
from app.models.itinerary import DayPlan, Itinerary, Stop
from app.models.requirement import TripRequirement
from app.services import incremental, itinerary as itinerary_service
from app.services import preferences as pref_service


def make_itinerary() -> Itinerary:
    req = TripRequirement(
        origin_city="重庆",
        destination_city="成都",
        days=3,
        nights=2,
        people=2,
        total_budget=3000,
        preferences=["美食"],
    )
    stops_day1 = [
        Stop(kind="poi", poi_id="panda_base", name="熊猫基地", start=datetime.time(9, 30),
             end=datetime.time(12, 0), lat=30.743, lng=104.133),
        Stop(kind="poi", poi_id="jinli_street", name="锦里", start=datetime.time(14, 0),
             end=datetime.time(15, 30), lat=30.648, lng=104.047),
    ]
    stops_day2 = [
        Stop(kind="poi", poi_id="wuhou_shrine", name="武侯祠", start=datetime.time(9, 30),
             end=datetime.time(11, 30), lat=30.648, lng=104.025),
    ]
    return Itinerary(
        requirement=req,
        days=[DayPlan(day_index=1, stops=stops_day1), DayPlan(day_index=2, stops=stops_day2)],
        budget=BudgetSummary(items=[], cap=3000),
    )


# --- 增量修改：重算范围写死 ---


def test_swap_poi_scope_freezes_transport_and_lodging() -> None:
    scope = incremental.plan_scope("swap_poi", day_index=2)
    assert scope.replan_days == (2,)
    assert scope.requery_transport is False
    assert scope.rebook_lodging is False
    assert scope.recluster is False
    assert scope.full_rerun is False
    assert "第 2 天" in scope.describe()


def test_swap_poi_requires_day_index() -> None:
    with pytest.raises(ValueError):
        incremental.plan_scope("swap_poi")


def test_change_days_scope_reclusters_and_requeries_transport() -> None:
    scope = incremental.plan_scope("change_days")
    assert scope.recluster is True
    assert scope.rebook_lodging is True
    assert scope.requery_transport is True
    assert scope.full_rerun is False


@pytest.mark.parametrize("kind", ["change_budget", "change_destination"])
def test_full_rerun_scope(kind) -> None:
    scope = incremental.plan_scope(kind)
    assert scope.full_rerun is True
    assert "全量" in scope.describe()


def test_freeze_unchanged_days_keeps_original_objects() -> None:
    trip = make_itinerary()
    scope = incremental.plan_scope("swap_poi", day_index=1)
    frozen = incremental.freeze_unchanged_days(trip, scope)
    assert list(frozen) == [2]
    assert frozen[2] is trip.days[1]  # 同一对象，证明未重排


def test_replace_poi_only_touches_target_day() -> None:
    from app.models.poi import Poi

    trip = make_itinerary()
    new = Poi(
        id="new_poi", name="新景点", lat=30.65, lng=104.06, coord_source="test",
        opening_hours="9:00-18:00", ticket_price="免费", suggested_duration_hours="2",
        source_urls=["http://example.com"], verified_at="2026-12-10",
    )
    updated = incremental.replace_poi_in_day(trip, 1, "panda_base", new, [])
    assert updated.days[0].stops[0].poi_id == "new_poi"
    assert updated.days[0].stops[0].name == "新景点"
    assert updated.days[1] is trip.days[1]  # 另一天冻结
    assert trip.days[0].stops[0].poi_id == "panda_base"  # 原对象未改


# --- 导出 ---


def test_export_markdown_includes_amap_links() -> None:
    trip = make_itinerary()
    md = itinerary_service.export_markdown(trip, [], narrative="测试说明", notes=["测试备注"])
    assert "成都 3 天 2 晚行程单" in md
    assert "uri.amap.com/marker" in md
    assert "uri.amap.com/navigation" in md
    assert "熊猫基地" in md
    assert "¥3000" in md
    assert "测试说明" in md
    assert "测试备注" in md


def test_export_skips_amap_link_when_no_coords() -> None:
    trip = make_itinerary()
    trip = trip.model_copy(
        update={
            "days": [
                DayPlan(day_index=1, stops=[
                    Stop(kind="meal", name="无坐标用餐", start=datetime.time(9, 0), end=datetime.time(10, 0))
                ])
            ]
        }
    )
    md = itinerary_service.export_markdown(trip, [])
    assert "uri.amap.com" not in md


def test_export_marks_unverified_budget() -> None:
    from app.models.budget import BudgetItem

    item = BudgetItem(category="ticket", label="门票", amount=50, source="city_median", verified=False)
    trip = make_itinerary()
    trip = trip.model_copy(
        update={"budget": BudgetSummary(items=[item], cap=3000)}
    )
    md = itinerary_service.export_markdown(trip, [])
    assert "未核实占位价" in md


# --- 偏好记忆 ---


def test_preference_remember_and_explain(tmp_path: Path) -> None:
    store = pref_service.load(tmp_path / "prefs.json")
    store = pref_service.remember(store, "no_early", "10:00 出发", "不喜欢早起")
    explanation = store.explain("no_early")
    assert explanation is not None
    assert "不喜欢早起" in explanation
    assert "10:00" in explanation
    pref_service.save(store, tmp_path / "prefs.json")

    reloaded = pref_service.load(tmp_path / "prefs.json")
    assert reloaded.get("no_early") == "10:00 出发"


def test_preference_overwrites_same_key(tmp_path: Path) -> None:
    store = pref_service.load(tmp_path / "prefs.json")
    store = pref_service.remember(store, "hotel_area", "春熙路", "想住市中心")
    store = pref_service.remember(store, "hotel_area", "宽窄巷子", "改住景区附近")
    assert len(store.preferences) == 1
    assert store.get("hotel_area") == "宽窄巷子"


def test_preference_load_corrupt_file_returns_empty(tmp_path: Path) -> None:
    broken = tmp_path / "prefs.json"
    broken.write_text("{bad json", encoding="utf-8")
    assert pref_service.load(broken).preferences == []


def test_export_joins_coords_from_poi_library() -> None:
    """Stop 不带坐标是主链路的真实情况（graph 只给 poi_id），坐标必须从景点库 join。"""
    from app.models.poi import Poi

    trip = make_itinerary()
    poi = Poi(
        id="panda_base",
        name="熊猫基地",
        city="成都",
        lat=30.74,
        lng=104.13,
        opening_hours="7:30-18:00",
        ticket_price="55 元",
        suggested_duration_hours="3 小时",
        source_urls=["https://example.com"],
        verified_at="2026-12-10",
    )
    # 模拟主链路：所有 stop 的 lat/lng 都是 None
    trip = trip.model_copy(
        update={
            "days": [
                DayPlan(
                    day_index=1,
                    stops=[
                        s.model_copy(update={"lat": None, "lng": None})
                        for s in trip.days[0].stops
                    ],
                )
            ]
        }
    )
    md = itinerary_service.export_markdown(trip, [poi])
    assert "uri.amap.com/marker" in md
    assert "104.13,30.74" in md
    # marker 声明坐标系，避免高德按 GCJ-02 解读 WGS84 造成几百米偏移
    assert "coordinate=wgs84" in md


def test_apply_change_swap_replans_only_target_day() -> None:
    from app.models.poi import Poi
    from app.services.incremental import ChangeRequest

    trip = make_itinerary()
    old = trip.days[0].stops[0]
    new = Poi(
        id="new_poi", name="新景点", lat=30.65, lng=104.06, coord_source="test",
        opening_hours="9:00-18:00", ticket_price="免费", suggested_duration_hours="2",
        source_urls=["http://example.com"], verified_at="2026-12-10",
    )
    result = incremental.apply_change(
        trip,
        ChangeRequest(kind="swap_poi", day_index=1, old_poi_id=old.poi_id, new_poi_id="new_poi"),
        [new],
        {},
    )
    assert result.needs_full_rerun is False
    assert result.itinerary is not None
    assert result.itinerary.days[1] is trip.days[1]  # 另一天冻结
    assert any(s.poi_id == "new_poi" for s in result.itinerary.days[0].stops)


def test_apply_change_days_refuses_local_patch() -> None:
    from app.services.incremental import ChangeRequest

    trip = make_itinerary()
    result = incremental.apply_change(trip, ChangeRequest(kind="change_days"), [])
    assert result.needs_full_rerun is True
    assert result.itinerary is None
    assert "重新走完整链路" in "".join(result.notes)


# --- 红线：预算必须按新行程重算，且不采信任何外部金额 ---


def _poi(pid: str, name: str, ticket: str) -> "Poi":
    from app.models.poi import Poi

    return Poi(
        id=pid, name=name, lat=30.65, lng=104.06, coord_source="test",
        opening_hours="9:00-18:00", ticket_price=ticket,
        suggested_duration_hours="2", source_urls=["http://example.com"],
        verified_at="2026-12-10",
    )


def _trip_with(poi_id: str, name: str) -> Itinerary:
    req = TripRequirement(
        origin_city="重庆", destination_city="成都", days=1, nights=0,
        people=2, total_budget=3000, preferences=[],
    )
    return Itinerary(
        requirement=req,
        days=[DayPlan(day_index=1, stops=[
            Stop(kind="poi", poi_id=poi_id, name=name,
                 start=datetime.time(9, 30), end=datetime.time(11, 30))
        ])],
    )


def test_swap_free_to_paid_changes_budget_total() -> None:
    """把免费景点换成收费景点，门票分项与合计必须变化。"""
    from app.services.incremental import ChangeRequest

    pois = [_poi("free_poi", "免费景点", "免费"), _poi("paid_poi", "收费景点", "80 元")]
    trip = _trip_with("free_poi", "免费景点")
    before = incremental.apply_change(
        trip, ChangeRequest(kind="swap_poi", day_index=1,
                            old_poi_id="free_poi", new_poi_id="free_poi"),
        pois, {},
    )
    after = incremental.apply_change(
        trip, ChangeRequest(kind="swap_poi", day_index=1,
                            old_poi_id="free_poi", new_poi_id="paid_poi"),
        pois, {},
    )
    before_ticket = before.itinerary.budget.by_category("ticket")
    after_ticket = after.itinerary.budget.by_category("ticket")
    assert before_ticket == 0.0
    assert after_ticket == 80.0 * 2  # 门票按 2 人计
    assert after.itinerary.budget.total > before.itinerary.budget.total


def test_apply_change_ignores_incoming_budget_amounts() -> None:
    """请求里带来的预算金额一律不采信：门票由景点库重算。"""
    from app.models.budget import BudgetItem
    from app.services.incremental import ChangeRequest

    pois = [_poi("free_poi", "免费景点", "免费"), _poi("paid_poi", "收费景点", "80 元")]
    trip = _trip_with("free_poi", "免费景点")
    # 伪造一份「门票 0 元」的预算，模拟前端篡改
    tampered = trip.model_copy(update={
        "budget": BudgetSummary(
            items=[BudgetItem(category="ticket", label="门票", amount=0.0,
                              source="actual", verified=True)],
            cap=3000,
        )
    })
    result = incremental.apply_change(
        tampered, ChangeRequest(kind="swap_poi", day_index=1,
                                old_poi_id="free_poi", new_poi_id="paid_poi"),
        pois, {},
    )
    assert result.itinerary.budget.by_category("ticket") == 80.0 * 2  # 门票按 2 人计


def test_swap_unknown_old_poi_raises_instead_of_appending() -> None:
    """找不到要换掉的旧景点必须报错，不能静默变成追加。"""
    from app.services.incremental import ChangeRequest

    pois = [_poi("free_poi", "免费景点", "免费"), _poi("paid_poi", "收费景点", "80 元")]
    trip = _trip_with("free_poi", "免费景点")
    with pytest.raises(ValueError, match="没有"):
        incremental.apply_change(
            trip, ChangeRequest(kind="swap_poi", day_index=1,
                                old_poi_id="not_in_day", new_poi_id="paid_poi"),
            pois, {},
        )


def test_swap_without_old_poi_raises() -> None:
    from app.services.incremental import ChangeRequest

    pois = [_poi("free_poi", "免费景点", "免费"), _poi("paid_poi", "收费景点", "80 元")]
    trip = _trip_with("free_poi", "免费景点")
    with pytest.raises(ValueError, match="old_poi_id"):
        incremental.apply_change(
            trip, ChangeRequest(kind="swap_poi", day_index=1,
                                old_poi_id=None, new_poi_id="paid_poi"),
            pois, {},
        )


def test_replan_keeps_non_poi_stops_and_coords() -> None:
    """重排只动景点：当天的用餐/住宿节点与坐标必须保留。"""
    from app.services.incremental import ChangeRequest

    pois = [_poi("free_poi", "免费景点", "免费"), _poi("paid_poi", "收费景点", "80 元")]
    trip = _trip_with("free_poi", "免费景点")
    trip = trip.model_copy(update={"days": [DayPlan(day_index=1, stops=[
        Stop(kind="poi", poi_id="free_poi", name="免费景点",
             start=datetime.time(9, 30), end=datetime.time(11, 30)),
        Stop(kind="meal", name="午餐", start=datetime.time(12, 0),
             end=datetime.time(13, 0)),
    ])]})
    result = incremental.apply_change(
        trip, ChangeRequest(kind="swap_poi", day_index=1,
                            old_poi_id="free_poi", new_poi_id="paid_poi"),
        pois, {},
    )
    stops = result.itinerary.days[0].stops
    assert any(s.kind == "meal" and s.name == "午餐" for s in stops)
    poi_stops = [s for s in stops if s.kind == "poi"]
    assert poi_stops and poi_stops[0].lat == 30.65 and poi_stops[0].lng == 104.06


def test_replan_without_date_is_deterministic() -> None:
    """没有出行日期时不能兜底成「今天」，同一份行程重排结果必须稳定。"""
    from app.services.incremental import ChangeRequest

    pois = [_poi("free_poi", "免费景点", "免费"), _poi("paid_poi", "收费景点", "80 元")]
    trip = _trip_with("free_poi", "免费景点")
    assert trip.requirement.start_date is None
    results = [
        incremental.apply_change(
            trip, ChangeRequest(kind="swap_poi", day_index=1,
                                old_poi_id="free_poi", new_poi_id="paid_poi"),
            pois, {},
        ).itinerary.days[0].stops
        for _ in range(2)
    ]
    assert [(s.poi_id, s.start, s.end) for s in results[0]] == \
           [(s.poi_id, s.start, s.end) for s in results[1]]
