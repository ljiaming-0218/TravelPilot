from __future__ import annotations

import json
from datetime import date, time
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.models.budget import BudgetItem, BudgetSummary
from app.models.itinerary import DayPlan, Itinerary, Stop
from app.models.poi import Poi
from app.models.requirement import TripRequirement
from app.agents import verifier as vf

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
TUESDAY = date(2026, 12, 15)
MONDAY = date(2026, 12, 14)


@pytest.fixture(scope="module")
def poi_lookup() -> dict[str, Poi]:
    raw = json.loads((DATA_DIR / "chengdu_poi.json").read_text(encoding="utf-8"))
    return {item["id"]: Poi.model_validate(item) for item in raw["pois"]}


def stop(poi_id: str, name: str, start: str, end: str) -> Stop:
    return Stop(poi_id=poi_id, name=name, start=time.fromisoformat(start), end=time.fromisoformat(end))


def summary(amount: float, cap: float) -> BudgetSummary:
    return BudgetSummary.from_items(
        [BudgetItem(category="lodging", label="住宿", amount=amount, source="city_median")],
        cap=cap,
    )


def itinerary(days: list[DayPlan], budget: BudgetSummary | None = None, cap: float = 3000) -> Itinerary:
    req = TripRequirement(
        origin_city="重庆",
        destination_city="chengdu",
        days=len(days),
        nights=0,
        people=2,
        total_budget=cap,
        start_date=TUESDAY,
    )
    return Itinerary(requirement=req, days=days, budget=budget)


# --- 规则一：时间不重叠 ---


def test_time_overlap_detected() -> None:
    day = DayPlan(
        day_index=1,
        date=TUESDAY,
        stops=[
            stop("wuhou_shrine", "武侯祠", "09:00", "11:00"),
            stop("dufu_thatched_cottage", "杜甫草堂", "10:30", "12:00"),
        ],
    )
    issues = vf.check_time_overlap(day)
    assert [i.code for i in issues] == ["time_overlap"]
    assert issues[0].severity == "error"


def test_reversed_time_range_detected() -> None:
    day = DayPlan(day_index=1, date=TUESDAY, stops=[stop("wuhou_shrine", "武侯祠", "11:00", "09:00")])
    issues = vf.check_time_overlap(day)
    assert [i.code for i in issues] == ["time_overlap"]


def test_adjacent_stops_are_not_overlap() -> None:
    day = DayPlan(
        day_index=1,
        date=TUESDAY,
        stops=[
            stop("wuhou_shrine", "武侯祠", "09:00", "11:00"),
            stop("dufu_thatched_cottage", "杜甫草堂", "11:00", "13:00"),
        ],
    )
    assert vf.check_time_overlap(day) == []


# --- 规则二：预算不超 ---


def test_budget_exceeded_detected() -> None:
    issues = vf.check_budget(summary(3200, cap=3000), cap=3000)
    assert [i.code for i in issues] == ["budget_exceeded"]
    assert issues[0].severity == "error"


def test_budget_within_cap_has_no_issue() -> None:
    assert vf.check_budget(summary(1450, cap=3000), cap=3000) == []


# --- 规则三：景点开放时间 ---


def test_arrival_before_open_detected(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(day_index=1, date=TUESDAY, stops=[stop("wuhou_shrine", "武侯祠", "08:00", "10:00")])
    issues = vf.check_opening_hours(day, poi_lookup)
    assert [i.code for i in issues] == ["opening_hours"]
    assert "开放" in issues[0].message


def test_arrival_after_last_entry_detected(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(day_index=1, date=TUESDAY, stops=[stop("wuhou_shrine", "武侯祠", "17:30", "18:00")])
    issues = vf.check_opening_hours(day, poi_lookup)
    assert [i.code for i in issues] == ["opening_hours"]
    assert "停止入馆" in issues[0].message


def test_end_after_close_detected(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(day_index=1, date=TUESDAY, stops=[stop("wuhou_shrine", "武侯祠", "17:00", "18:30")])
    issues = vf.check_opening_hours(day, poi_lookup)
    assert [i.code for i in issues] == ["opening_hours"]
    assert "闭馆" in issues[0].message


def test_closed_weekday_detected(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(day_index=1, date=MONDAY, stops=[stop("chengdu_museum", "成都博物馆", "10:00", "12:00")])
    issues = vf.check_opening_hours(day, poi_lookup)
    assert [i.code for i in issues] == ["opening_hours"]


def test_closed_poi_detected(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(day_index=1, date=TUESDAY, stops=[stop("jinsha_site_museum", "金沙遗址", "10:00", "12:00")])
    issues = vf.check_opening_hours(day, poi_lookup)
    assert [i.code for i in issues] == ["poi_closed"]


def test_unverified_hours_is_warning_not_error(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(day_index=1, date=TUESDAY, stops=[stop("kuanzhai_alley", "宽窄巷子", "10:00", "12:00")])
    issues = vf.check_opening_hours(day, poi_lookup)
    assert [i.code for i in issues] == ["unverified_hours"]
    assert issues[0].severity == "warning"


def test_ambiguous_hours_is_warning_not_error(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(day_index=1, date=TUESDAY, stops=[stop("peoples_park", "人民公园", "10:00", "12:00")])
    issues = vf.check_opening_hours(day, poi_lookup)
    assert [i.code for i in issues] == ["ambiguous_hours"]
    assert issues[0].severity == "warning"


def test_missing_date_is_warning(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(day_index=1, date=None, stops=[stop("wuhou_shrine", "武侯祠", "09:30", "11:30")])
    issues = vf.check_opening_hours(day, poi_lookup)
    assert [i.code for i in issues] == ["missing_date"]
    assert issues[0].severity == "warning"


def test_unknown_poi_is_warning(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(day_index=1, date=TUESDAY, stops=[stop("not_in_library", "未知景点", "10:00", "12:00")])
    issues = vf.check_opening_hours(day, poi_lookup)
    assert [i.code for i in issues] == ["poi_unknown"]


# --- 汇总 ---


def test_valid_itinerary_passes(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(
        day_index=1,
        date=TUESDAY,
        stops=[
            stop("wuhou_shrine", "武侯祠", "09:30", "11:30"),
            stop("sichuan_museum", "四川博物院", "14:00", "16:00"),
        ],
    )
    report = vf.verify(itinerary([day], summary(1450, 3000)), poi_lookup)
    assert report.errors == []
    assert report.passed is True


def test_warnings_do_not_fail_the_report(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(day_index=1, date=TUESDAY, stops=[stop("kuanzhai_alley", "宽窄巷子", "10:00", "12:00")])
    report = vf.verify(itinerary([day], summary(1450, 3000)), poi_lookup)
    assert report.passed is True
    assert [i.code for i in report.warnings] == ["unverified_hours"]


def test_verify_collects_budget_and_hours_issues(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(day_index=1, date=TUESDAY, stops=[stop("wuhou_shrine", "武侯祠", "08:00", "10:00")])
    report = vf.verify(itinerary([day], summary(3200, 3000)), poi_lookup)
    codes = {i.code for i in report.errors}
    assert codes == {"budget_exceeded", "opening_hours"}
    assert report.passed is False


def test_verify_warns_when_budget_missing(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(day_index=1, date=TUESDAY, stops=[])
    report = vf.verify(itinerary([day], None), poi_lookup)
    assert [i.code for i in report.warnings] == ["budget_missing"]


# --- 开放时间解析 ---


def test_parse_simple_window() -> None:
    spec = vf.parse_opening_hours("9:00-18:00（17:00 停止入馆）；夏季延时开放以官方公示为准")
    assert spec is not None
    assert spec.default_window == (time(9, 0), time(18, 0))
    assert spec.default_last_entry == time(17, 0)
    assert spec.ambiguous is False


def test_parse_weekday_windows_and_closed_day() -> None:
    spec = vf.parse_opening_hours(
        "周二—周四、周日 9:00-17:00（16:30 停止入馆）；周五、周六 9:00-20:30（20:00 停止入馆）；周一闭馆（法定节假日除外）"
    )
    assert spec is not None
    assert spec.weekday_windows[4] == (time(9, 0), time(20, 30))
    assert spec.weekday_windows[1] == (time(9, 0), time(17, 0))
    assert spec.closed_weekdays == {0}
    assert spec.ambiguous is False


def test_parse_marks_seasonal_text_ambiguous() -> None:
    spec = vf.parse_opening_hours(
        "9:00-18:00（17:00 停止售票）；春节、劳动节、暑期、国庆等重大节假日延时为 8:30-18:30（17:30 停止售票），以公告为准"
    )
    assert spec is not None
    assert spec.ambiguous is True


def test_parse_unverified_returns_none() -> None:
    assert vf.parse_opening_hours("未获取") is None


def test_parse_text_without_time_range_returns_none() -> None:
    assert vf.parse_opening_hours("全年开放") is None


def test_parse_accepts_24_hour_closing() -> None:
    spec = vf.parse_opening_hours("周一至周日 00:00-24:00")
    assert spec is not None
    assert spec.ambiguous is False
    assert spec.window_for(0) == (time(0, 0), time(23, 59))


def test_window_without_date_uses_common_open_window() -> None:
    spec = vf.parse_opening_hours(
        "周二—周四、周日 9:00-17:00（16:30 停止入馆）；周五、周六 9:00-20:30（20:00 停止入馆）；周一闭馆"
    )
    assert spec is not None
    assert spec.window_for(None) == (time(9, 0), time(17, 0))
    assert spec.last_entry_for(None) == time(16, 30)


def test_window_without_date_returns_none_when_no_overlap() -> None:
    spec = vf.parse_opening_hours("周一 9:00-12:00；周三 14:00-18:00")
    assert spec is not None
    assert spec.window_for(None) is None


def test_window_with_date_still_uses_that_weekday() -> None:
    spec = vf.parse_opening_hours("周二—周四 9:00-17:00；周五 9:00-20:30")
    assert spec is not None
    assert spec.window_for(4) == (time(9, 0), time(20, 30))


# --- 节点类型 ---


def test_poi_stop_requires_poi_id() -> None:
    with pytest.raises(ValidationError):
        Stop(kind="poi", name="宽窄巷子", start=time(9, 30), end=time(11, 30))


def test_meal_stop_needs_no_poi_id() -> None:
    meal = Stop(kind="meal", name="午餐", start=time(12, 0), end=time(13, 0))
    assert meal.poi_id is None


def test_non_poi_stop_skips_opening_hours_check(poi_lookup: dict[str, Poi]) -> None:
    day = DayPlan(
        day_index=1,
        date=TUESDAY,
        stops=[Stop(kind="meal", name="午餐", start=time(8, 0), end=time(9, 0))],
    )
    assert vf.check_opening_hours(day, poi_lookup) == []
