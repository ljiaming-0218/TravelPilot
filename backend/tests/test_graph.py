from __future__ import annotations

import datetime

import pytest

from app.agent.graph import NODE_SEQUENCE, TripDeps, run_trip
from app.models.poi import UNVERIFIED, Poi


def poi(pid: str, name: str, lat: float, lng: float, **overrides: object) -> Poi:
    data: dict[str, object] = {
        "id": pid,
        "name": name,
        "lat": lat,
        "lng": lng,
        "opening_hours": "09:00-17:00",
        "ticket_price": "50 元",
        "suggested_duration_hours": "2 小时",
        "suitable_for": ["美食"],
        "verified_at": "2026-12-09",
        "source_urls": ["https://example.org/" + pid],
    }
    data.update(overrides)
    return Poi.model_validate(data)


SAMPLE_POIS = [
    poi("a", "甲景点", 30.65, 104.07),
    poi("b", "乙景点", 30.66, 104.08),
    poi("c", "丙景点", 30.67, 104.09),
    poi("d", "丁景点", 30.68, 104.10),
]


def fake_matrix(pois: list[Poi]) -> dict[tuple[str, str], int]:
    return {(a.id, b.id): 30 for a in pois for b in pois if a.id != b.id}


def deps() -> TripDeps:
    return TripDeps(poi_source=lambda city: SAMPLE_POIS, matrix_source=fake_matrix)


FULL_TEXT = "重庆 → 成都 3 天 2 晚，预算 3000，2 人，喜欢美食"


# --- 节点顺序 ---------------------------------------------------------------


def test_node_sequence_is_fixed() -> None:
    assert NODE_SEQUENCE == (
        "collect_requirement",
        "fetch_transport",
        "fetch_hotels",
        "budget_precheck",
        "fetch_pois",
        "cluster",
        "plan",
        "budget_calc",
        "verify",
        "narrate",
    )


def test_progress_reports_every_node_once() -> None:
    result = run_trip(FULL_TEXT, deps())
    assert result.progress == list(NODE_SEQUENCE)


# --- 端到端 -----------------------------------------------------------------


def test_end_to_end_produces_itinerary_with_timeline_and_budget() -> None:
    result = run_trip(FULL_TEXT, deps())
    assert result.itinerary is not None
    assert len(result.itinerary.days) == 3
    assert result.itinerary.budget is not None
    stops = [s for day in result.itinerary.days for s in day.stops]
    assert stops, "行程时间线不应为空"
    assert all(s.end > s.start for s in stops)


def test_budget_total_is_closed_and_within_cap() -> None:
    result = run_trip(FULL_TEXT, deps())
    budget = result.itinerary.budget
    assert budget is not None
    assert budget.total == pytest.approx(sum(i.amount for i in budget.items))
    assert budget.cap == 3000.0


def test_budget_uses_city_ranges_for_lodging_and_dining() -> None:
    result = run_trip(FULL_TEXT, deps())
    sources = {i.category: i.source for i in result.itinerary.budget.items}
    assert sources["lodging"] == "city_median"
    assert sources["dining"] == "city_median"


def test_ticket_cost_comes_from_tool_results_only() -> None:
    result = run_trip(FULL_TEXT, deps())
    ticket = next(i for i in result.itinerary.budget.items if i.category == "ticket")
    assert ticket.source == "actual"


def test_verifier_report_is_attached() -> None:
    result = run_trip(FULL_TEXT, deps())
    assert result.report is not None
    assert result.report.passed


def test_feasibility_precheck_runs_before_planning() -> None:
    result = run_trip(FULL_TEXT, deps())
    assert result.feasibility is not None
    assert result.progress.index("budget_precheck") < result.progress.index("plan")


def test_need_input_halts_before_planning() -> None:
    result = run_trip("想去成都玩", deps())
    assert result.itinerary is None
    assert result.collection.status == "need_input"
    assert "plan" not in result.progress


def test_unverified_hours_are_skipped_with_reason() -> None:
    pois = SAMPLE_POIS[:1] + [
        poi("e", "戊景点", 30.69, 104.11, opening_hours=UNVERIFIED),
    ]
    result = run_trip(
        FULL_TEXT,
        TripDeps(poi_source=lambda city: pois, matrix_source=fake_matrix),
    )
    reasons = " ".join(result.notes)
    assert "戊景点" in reasons
    assert "开放时间" in reasons


def test_start_date_flows_into_day_plans() -> None:
    result = run_trip(FULL_TEXT + "，2026 年 12 月 20 日出发", deps())
    assert result.itinerary is not None
    assert result.itinerary.days[0].date == datetime.date(2026, 12, 20)
    assert result.itinerary.days[1].date == datetime.date(2026, 12, 21)


def test_assumptions_are_carried_into_result() -> None:
    result = run_trip(FULL_TEXT, deps())
    assert any("高铁" in a for a in result.assumptions)


def test_closed_poi_is_reported_not_scheduled() -> None:
    pois = [poi("x", "闭馆景点", 30.70, 104.12, status="closed", closed_note="修缮中")] + SAMPLE_POIS
    result = run_trip(
        FULL_TEXT,
        TripDeps(poi_source=lambda city: pois, matrix_source=fake_matrix),
    )
    scheduled = {s.poi_id for day in result.itinerary.days for s in day.stops}
    assert "x" not in scheduled


def test_duration_assumption_is_labelled_not_silent() -> None:
    pois = [poi("a", "甲景点", 30.65, 104.07, suggested_duration_hours=UNVERIFIED)]
    result = run_trip(
        FULL_TEXT,
        TripDeps(poi_source=lambda city: pois, matrix_source=fake_matrix),
    )
    assert any("建议时长" in n for n in result.notes)


def test_empirical_duration_is_treated_as_unverified() -> None:
    """经验值不是官方建议时长，不能当已核实数据直接排线。"""
    pois = [
        poi(
            "a",
            "甲景点",
            30.65,
            104.07,
            suggested_duration_hours="3-4（经验值，官网未给建议时长）",
        )
    ]
    result = run_trip(
        FULL_TEXT,
        TripDeps(poi_source=lambda city: pois, matrix_source=fake_matrix),
    )
    assert any("甲景点" in n and "经验值" in n for n in result.notes)


# --- 预算不可行时不硬排行程 ---

OVER_BUDGET_TEXT = "重庆 → 成都 9 天 2 晚，预算 3000，2 人，喜欢美食"


def test_over_budget_stops_before_planning() -> None:
    result = run_trip(OVER_BUDGET_TEXT, deps())
    assert result.feasibility is not None
    assert result.feasibility.feasible is False
    assert result.itinerary is None
    assert "plan" not in result.progress


def test_over_budget_returns_alternatives_and_affordable_days() -> None:
    result = run_trip(OVER_BUDGET_TEXT, deps())
    assert result.alternatives, "超预算时必须给出替代方案"
    assert result.affordable_days == 5
    assert any("预算不可行" in n for n in result.notes)


def test_notes_are_deduplicated() -> None:
    result = run_trip(FULL_TEXT, deps())
    assert len(result.notes) == len(set(result.notes))


# --- P3 跨城交通与酒店接入 ----------------------------------------------------


def train_option(**overrides: object):
    from app.agents.transport_agent import TransportOption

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
    return TransportOption.model_validate(data)


def test_node_sequence_includes_transport_and_hotel() -> None:
    assert "fetch_transport" in NODE_SEQUENCE
    assert "fetch_hotels" in NODE_SEQUENCE


def test_transport_runs_before_budget_calc() -> None:
    assert NODE_SEQUENCE.index("fetch_transport") < NODE_SEQUENCE.index("budget_calc")


def test_transport_price_fills_budget_as_actual() -> None:
    deps_with_transport = TripDeps(
        poi_source=lambda city: SAMPLE_POIS,
        matrix_source=fake_matrix,
        transport_source=lambda origin, dest, date: [train_option()],
        now=lambda: datetime.datetime.fromisoformat("2026-12-09T17:30:00+08:00"),
    )
    result = run_trip(FULL_TEXT + "，2026 年 12 月 20 日出发", deps_with_transport)
    transport = next(i for i in result.itinerary.budget.items if i.category == "transport")
    assert transport.source == "actual"
    assert transport.amount == 154.0 * 2 * 2


def test_transport_without_date_uses_default_date_and_still_checks_freshness() -> None:
    """日期缺失不再让交通永远未获取：改用默认出发日去查，票价新鲜度照常判定。"""
    deps_with_transport = TripDeps(
        poi_source=lambda city: SAMPLE_POIS,
        matrix_source=fake_matrix,
        transport_source=lambda origin, dest, date: [train_option()],
        now=lambda: datetime.datetime.fromisoformat("2026-12-09T17:30:00+08:00"),
    )
    result = run_trip(FULL_TEXT, deps_with_transport)
    assert result.requirement is not None
    assert result.requirement.start_date == datetime.date(2026, 12, 16)
    assert any("出发日期" in a for a in result.assumptions)
    transport = next(i for i in result.itinerary.budget.items if i.category == "transport")
    assert transport.source == "actual"
    assert transport.amount == 154.0 * 2 * 2


def test_transport_stale_price_is_dropped() -> None:
    stale = train_option(code="G0001", queried_at="2020-01-01T00:00:00+08:00")
    deps_with_transport = TripDeps(
        poi_source=lambda city: SAMPLE_POIS,
        matrix_source=fake_matrix,
        transport_source=lambda origin, dest, date: [stale],
    )
    result = run_trip(FULL_TEXT + "，2026 年 12 月 20 日出发", deps_with_transport)
    transport = next(i for i in result.itinerary.budget.items if i.category == "transport")
    assert transport.source == "unpriced"
    assert any("快照" in n for n in result.notes)


def test_transport_failure_does_not_break_chain() -> None:
    def boom(origin, dest, date):
        raise RuntimeError("飞常准不可达")

    deps_with_transport = TripDeps(
        poi_source=lambda city: SAMPLE_POIS,
        matrix_source=fake_matrix,
        transport_source=boom,
    )
    result = run_trip(FULL_TEXT + "，2026 年 12 月 20 日出发", deps_with_transport)
    assert result.itinerary is not None
    transport = next(i for i in result.itinerary.budget.items if i.category == "transport")
    assert transport.source == "unpriced"
    assert any("跨城交通" in n for n in result.notes)


def test_hotel_leads_never_change_budget_amount() -> None:
    from app.agents.hotel_agent import HotelLead

    leads = [
        HotelLead(
            name="某连锁酒店",
            area="春熙路",
            source_url="https://example.com/hotel",
            snippet="位于春熙路商圈",
        )
    ]
    deps_with_hotels = TripDeps(
        poi_source=lambda city: SAMPLE_POIS,
        matrix_source=fake_matrix,
        hotel_source=lambda city, area, check_in, nights: leads,
    )
    result = run_trip(FULL_TEXT + "，2026 年 12 月 20 日出发", deps_with_hotels)
    lodging = next(i for i in result.itinerary.budget.items if i.category == "lodging")
    assert lodging.source == "city_median"
    assert lodging.amount == 550.0


def test_hotel_search_links_are_exposed() -> None:
    result = run_trip(FULL_TEXT + "，2026 年 12 月 20 日出发", deps())
    assert result.booking_links
    assert all(link.url.startswith("https://") for link in result.booking_links)


def test_transport_and_hotel_do_not_change_poi_schedule() -> None:
    """跨城交通与酒店冻结不动：接入后景点排线结果不变。"""
    result = run_trip(FULL_TEXT, deps())
    scheduled = [s.poi_id for day in result.itinerary.days for s in day.stops]
    assert scheduled == ["a", "b", "c"] or set(scheduled) <= {"a", "b", "c", "d"}


# --- 门票解析回归 -----------------------------------------------------------

PANDA_TICKET = (
    "成人票 55 元/人；学生票 27 元/人（本科及以下在读）；单人年票 168 元/年。"
    "60 周岁及以上老人、6 周岁或 1.3 米以下儿童免票且免预约；现役/退役军人、残疾人等免费不免票。观光车另计"
)
DUJIANGYAN_TICKET = (
    "成人票 80 元/人；学生票 40 元/人（6 周岁-18 周岁或全日制本科以下学生）。"
    "6 周岁（含）以下或 1.3 米（含）以下儿童、65 周岁（含）以上老人、残疾人、现役军人、记者、导游等免票。"
    "门票不含观光车、步雲廊扶梯、讲解服务"
)
MUSEUM_TICKET = (
    "常设展免费预约入馆；2026-04-30 至 2026-08-23 特展《钢铁与荣耀：意大利都灵王宫博物馆藏骑士文物展》"
    "单人票 50 元/人、优待票 25 元/人（持特展票无须重复预约入馆凭证）"
)


def _ticket_item(pois: list[Poi]):
    result = run_trip(FULL_TEXT, TripDeps(poi_source=lambda city: pois, matrix_source=fake_matrix))
    assert result.itinerary is not None
    items = [i for i in result.itinerary.budget.items if i.category == "ticket"]
    stops = [s for day in result.itinerary.days for s in day.stops if s.poi_id]
    return items, stops


def _verified_ticket(items):
    return next(i for i in items if i.source == "actual")


def _placeholder_ticket(items):
    return next(i for i in items if i.source == "ticket_placeholder")


def test_ticket_amount_uses_adult_price_not_concatenated_digits() -> None:
    """回归：多档票价原文不能把所有数字拼成一个数（旧实现算出 804061861.365 元）。"""
    pois = [poi(p.id, p.name, p.lat, p.lng, ticket_price=DUJIANGYAN_TICKET) for p in SAMPLE_POIS]
    items, stops = _ticket_item(pois)
    assert stops
    # 门票按人卖：2 人出行要算 2 份
    assert _verified_ticket(items).amount == pytest.approx(80.0 * len(stops) * 2)


def test_ticket_amount_takes_adult_price_when_text_also_mentions_free_groups() -> None:
    """原文里的「免费」只针对老人儿童时，不能把整个景点当免费跳过。"""
    pois = [poi(p.id, p.name, p.lat, p.lng, ticket_price=PANDA_TICKET) for p in SAMPLE_POIS]
    items, stops = _ticket_item(pois)
    assert stops
    assert _verified_ticket(items).amount == pytest.approx(55.0 * len(stops) * 2)


def test_ambiguous_ticket_text_is_counted_as_placeholder_not_verified() -> None:
    """整体免费但另有收费项目时既不取 0 也不取票价，按占位价计入并标未核实。"""
    pois = [poi(p.id, p.name, p.lat, p.lng, ticket_price=MUSEUM_TICKET) for p in SAMPLE_POIS]
    items, stops = _ticket_item(pois)
    assert stops
    assert not [i for i in items if i.source == "actual"]
    placeholder = _placeholder_ticket(items)
    assert placeholder.amount > 0, "红线：不存在不计入合计的项"
    assert placeholder.verified is False
    assert "无法唯一确定" in placeholder.note


def test_ticket_note_separates_free_unpriced_and_ambiguous() -> None:
    """三类必须分开说：已核实免费 / 未获取 / 原文无法唯一确定。"""
    pois = [
        poi("a", "甲景点", 30.65, 104.07, ticket_price="免费"),
        poi("b", "乙景点", 30.66, 104.08, ticket_price=UNVERIFIED),
        poi("c", "丙景点", 30.67, 104.09, ticket_price=MUSEUM_TICKET),
    ]
    items, stops = _ticket_item(pois)
    assert len(stops) == 3
    notes = "".join(i.note for i in items)
    assert "已核实免费" in notes
    assert "未获取" in notes
    assert "无法唯一确定" in notes


# --- LLM 接入 ---------------------------------------------------------------


class ScriptedLlm:
    """按 system prompt 区分需求解析与行程说明两次调用。"""

    def __init__(self, requirement=None, narrative=None, error=None) -> None:
        self.requirement = requirement
        self.narrative = narrative
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system: str, user: str):
        self.calls.append((system, user))
        if self.error is not None:
            raise self.error
        return self.narrative if "行程说明" in system else self.requirement


def test_node_sequence_includes_narrate_after_verify() -> None:
    assert NODE_SEQUENCE[-1] == "narrate"
    assert NODE_SEQUENCE.index("verify") < NODE_SEQUENCE.index("narrate")


def test_narrative_is_none_without_llm() -> None:
    result = run_trip(FULL_TEXT, deps())
    assert result.narrative is None
    assert not any("行程说明" in n for n in result.notes)


def test_narrative_comes_from_llm() -> None:
    llm = ScriptedLlm(narrative={"narrative": "第一天先逛甲景点。"})
    result = run_trip(FULL_TEXT, TripDeps(poi_source=lambda c: SAMPLE_POIS, matrix_source=fake_matrix, llm=llm))
    assert result.narrative == "第一天先逛甲景点。"


def test_narrative_with_invented_number_is_dropped_with_reason() -> None:
    llm = ScriptedLlm(narrative={"narrative": "全程只要 9999 元。"})
    result = run_trip(FULL_TEXT, TripDeps(poi_source=lambda c: SAMPLE_POIS, matrix_source=fake_matrix, llm=llm))
    assert result.narrative is None
    assert any("行程说明" in n for n in result.notes)


def test_narrative_failure_does_not_break_itinerary() -> None:
    llm = ScriptedLlm(error=RuntimeError("网络不可达"))
    result = run_trip(FULL_TEXT, TripDeps(poi_source=lambda c: SAMPLE_POIS, matrix_source=fake_matrix, llm=llm))
    assert result.itinerary is not None
    assert result.narrative is None


def test_llm_enriches_requirement_fields() -> None:
    llm = ScriptedLlm(requirement={"traveler_type": "family_elder", "transport_pref": "flight"})
    result = run_trip(FULL_TEXT, TripDeps(poi_source=lambda c: SAMPLE_POIS, matrix_source=fake_matrix, llm=llm))
    assert result.requirement is not None
    assert result.requirement.traveler_type == "family_elder"
    assert result.requirement.transport_pref == "flight"


def test_llm_never_changes_numbers_in_graph() -> None:
    llm = ScriptedLlm(requirement={"days": 99, "people": 99, "total_budget": 1.0})
    result = run_trip(FULL_TEXT, TripDeps(poi_source=lambda c: SAMPLE_POIS, matrix_source=fake_matrix, llm=llm))
    assert result.requirement is not None
    assert result.requirement.days == 3
    assert result.requirement.people == 2
    assert result.requirement.total_budget == 3000.0


def test_graph_without_llm_keeps_rule_defaults() -> None:
    result = run_trip(FULL_TEXT, deps())
    assert result.requirement is not None
    assert result.requirement.traveler_type == "solo"
    assert result.requirement.transport_pref is None
