from __future__ import annotations

import datetime
import os
from dataclasses import dataclass, field
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents import hotel_agent, transport_agent
from app.agents.poi_agent import load_city_pois, select_candidates
from app.agents.super_agent import CollectionState, collect
from app.agents.verifier import VerificationReport, parse_opening_hours, resolve_opening_rule, verify
from app.models.budget import BudgetItem, BudgetSummary
from app.models.itinerary import DayPlan, Itinerary, Stop
from app.models.poi import UNVERIFIED, Poi
from app.models.requirement import TripRequirement
from app.services import budget_service
from app.services.duration_assumptions import load_assumptions, planning_duration
from app.services.narrative import write_narrative
from app.services.route_optimizer import cluster_pois, load_far_suburb_ids, plan_day
from app.services.ticket_price import parse_ticket_price
from app.tools.snapshot import load_snapshot_matrix, load_snapshot_pois, snapshot_available

NODE_SEQUENCE = (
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

DAY_START = datetime.time(9, 30)
DAY_END = datetime.time(20, 0)
CANDIDATE_LIMIT = 14
MIN_POIS_PER_DAY = 2


def _use_snapshot() -> bool:
    return os.environ.get("USE_SNAPSHOT", "true").strip().lower() != "false"


def dedupe_notes(notes: list[str]) -> list[str]:
    """同一条说明在多天重复出现时只留一条，保持原有顺序。"""
    seen: set[str] = set()
    result: list[str] = []
    for note in notes:
        if note not in seen:
            seen.add(note)
            result.append(note)
    return result


def default_poi_source(city: str) -> list[Poi]:
    """有高德补缺快照且开关打开就用快照，否则回落到纯本地景点库。"""
    if _use_snapshot() and snapshot_available():
        return load_snapshot_pois()
    return load_city_pois(city)


def default_matrix_source(pois: list[Poi]) -> dict[tuple[str, str], int]:
    if not (_use_snapshot() and snapshot_available()):
        return {}
    return load_snapshot_matrix()


def default_transport_source(
    origin: str, destination: str, depart_date: datetime.date | None
) -> list[transport_agent.TransportOption]:
    """默认读本地快照，开发期不消耗飞常准额度。"""
    if not _use_snapshot():
        return []
    return transport_agent.StaticTransportProvider.from_json().search(
        origin, destination, depart_date or datetime.date.today()
    )


def default_hotel_source(
    city: str, area: str | None, check_in: datetime.date | None, nights: int
) -> list[hotel_agent.HotelLead]:
    if not _use_snapshot():
        return []
    return hotel_agent.StaticHotelProvider.from_json().search(city)


@dataclass
class TripDeps:
    poi_source: Callable[[str], list[Poi]] = default_poi_source
    matrix_source: Callable[[list[Poi]], dict[tuple[str, str], int]] | None = default_matrix_source
    transport_source: Callable[
        [str, str, datetime.date | None], list[transport_agent.TransportOption]
    ] = default_transport_source
    hotel_source: Callable[
        [str, str | None, datetime.date | None, int], list[hotel_agent.HotelLead]
    ] = default_hotel_source
    now: Callable[[], datetime.datetime] | None = None
    llm: Any | None = None


@dataclass
class TripResult:
    collection: CollectionState
    requirement: TripRequirement | None = None
    feasibility: budget_service.FeasibilityResult | None = None
    alternatives: list[budget_service.Alternative] = field(default_factory=list)
    affordable_days: int | None = None
    itinerary: Itinerary | None = None
    report: VerificationReport | None = None
    progress: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    transport: transport_agent.TransportPlan | None = None
    hotels: hotel_agent.HotelPlan | None = None
    booking_links: list[Any] = field(default_factory=list)
    narrative: str | None = None


class GraphState(TypedDict, total=False):
    user_text: str
    deps: TripDeps
    collection: CollectionState
    requirement: TripRequirement | None
    feasibility: budget_service.FeasibilityResult | None
    alternatives: list[budget_service.Alternative]
    affordable_days: int | None
    pois: list[Poi]
    candidates: list[Poi]
    clusters: list[list[Poi]]
    days: list[DayPlan]
    matrix: dict[tuple[str, str], int]
    transport: transport_agent.TransportPlan | None
    hotels: hotel_agent.HotelPlan | None
    extra_items: list[BudgetItem]
    booking_links: list[Any]
    itinerary: Itinerary | None
    report: VerificationReport | None
    narrative: str | None
    progress: list[str]
    notes: list[str]


def _append(state: GraphState, node: str) -> list[str]:
    return list(state.get("progress", [])) + [node]


def collect_requirement(state: GraphState) -> GraphState:
    deps = state["deps"]
    today = (lambda: deps.now().date()) if deps.now else None
    collection = collect(
        state["user_text"],
        state.get("collection") or CollectionState(),
        today=today,
        llm=deps.llm,
    )
    return {
        "collection": collection,
        "requirement": collection.requirement,
        "progress": _append(state, "collect_requirement"),
        "notes": list(state.get("notes", [])) + list(collection.notes),
    }


def budget_precheck(state: GraphState) -> GraphState:
    requirement = state["requirement"]
    ranges = budget_service.load_city_ranges()
    extra = list(state.get("extra_items", []))
    feasibility = budget_service.check_feasibility(requirement, ranges, extra)

    notes = list(state.get("notes", []))
    alternatives: list[budget_service.Alternative] = []
    affordable: int | None = None
    if feasibility.feasible is False:
        # 已知分项已经超支：不生成明知超预算的行程单，改为给替代方案与可撑天数
        summary = budget_service.estimate_budget(requirement, ranges, extra)
        alternatives = budget_service.alternatives(requirement, summary, ranges)
        affordable = budget_service.affordable_days(requirement, ranges, extra)
        notes.append(
            f"预算不可行：{feasibility.message}。已停止排行程，不生成明知超支的行程单。"
        )
        if affordable:
            notes.append(
                f"按已知分项（未获取项按 0 计，偏乐观），当前预算最多撑 {affordable} 天。"
            )

    return {
        "feasibility": feasibility,
        "alternatives": alternatives,
        "affordable_days": affordable,
        "notes": notes,
        "progress": _append(state, "budget_precheck"),
    }


def fetch_transport(state: GraphState) -> GraphState:
    """跨城交通只查不改：拿不到就保持 unpriced，绝不编价格。"""
    requirement = state["requirement"]
    deps = state["deps"]
    notes = list(state.get("notes", []))

    try:
        options = deps.transport_source(
            requirement.origin_city, requirement.destination_city, requirement.start_date
        )
    except Exception as exc:  # 工具不可达不能拖垮整条链路
        options = []
        notes.append(f"跨城交通查询失败（{type(exc).__name__}），按未获取处理，不编造价格")

    plan = transport_agent.plan_transport(
        origin=requirement.origin_city,
        destination=requirement.destination_city,
        depart_date=requirement.start_date,
        people=requirement.people,
        options=options,
        preference=requirement.transport_pref,
        now=deps.now() if deps.now else None,
    )
    notes.extend(plan.notes)

    return {
        "transport": plan,
        "extra_items": [plan.item] if plan.item else [],
        "booking_links": list(plan.links),
        "notes": notes,
        "progress": _append(state, "fetch_transport"),
    }


def fetch_hotels(state: GraphState) -> GraphState:
    """酒店只做线索不做价格：预算仍走城市经验区间，线索只供人工筛选。"""
    requirement = state["requirement"]
    deps = state["deps"]
    notes = list(state.get("notes", []))
    area = requirement.lodging_pref

    try:
        leads = deps.hotel_source(
            requirement.destination_city, area, requirement.start_date, requirement.nights
        )
    except Exception as exc:
        leads = []
        notes.append(f"酒店线索搜索失败（{type(exc).__name__}），预算仍按城市经验区间计")

    plan = hotel_agent.plan_hotels(
        city=requirement.destination_city,
        area=area,
        check_in=requirement.start_date,
        nights=requirement.nights,
        people=requirement.people,
        leads=leads,
        ranges=budget_service.load_city_ranges(),
    )
    notes.extend(plan.notes)

    return {
        "hotels": plan,
        "booking_links": list(state.get("booking_links", [])) + list(plan.search_links),
        "notes": notes,
        "progress": _append(state, "fetch_hotels"),
    }


def fetch_pois(state: GraphState) -> GraphState:
    requirement = state["requirement"]
    deps = state["deps"]
    pois = deps.poi_source(requirement.destination_city)
    candidates = select_candidates(pois, requirement.preferences, limit=CANDIDATE_LIMIT)

    notes = list(state.get("notes", []))
    schedulable: list[Poi] = []
    start = requirement.start_date or (deps.now().date() if deps.now else datetime.date.today())
    trip_dates = [start + datetime.timedelta(days=i) for i in range(requirement.days)]
    for poi in candidates:
        if poi.opening_rules:
            if all(resolve_opening_rule(poi.opening_rules, day) for day in trip_dates):
                schedulable.append(poi)
            else:
                notes.append(f"{poi.name} 出行日期未匹配到唯一开放窗口，不参与分区")
            continue
        spec = parse_opening_hours(poi.opening_hours)
        if spec is None:
            notes.append(f"{poi.name} 开放时间未获取，不参与分区")
        elif spec.ambiguous:
            notes.append(f"{poi.name} 开放时间存在多时段或季节性差异，不参与分区")
        else:
            schedulable.append(poi)

    return {
        "pois": pois,
        "candidates": schedulable,
        "notes": notes,
        "progress": _append(state, "fetch_pois"),
    }


def cluster(state: GraphState) -> GraphState:
    requirement = state["requirement"]
    far_ids = load_far_suburb_ids()
    result = cluster_pois(
        state["candidates"],
        requirement.days,
        min_per_day=MIN_POIS_PER_DAY,
        far_suburb_ids=far_ids,
    )
    notes = list(state.get("notes", []))
    for poi in result.no_coord:
        notes.append(f"{poi.name} 无坐标，无法分区")
    for poi in result.closed:
        notes.append(f"{poi.name} 当前闭馆：{poi.closed_note}")
    far_names = [p.name for p in state["candidates"] if p.id in far_ids]
    if far_names:
        notes.append(
            f"{'、'.join(far_names)} 是远郊景点，与主城通勤超过 2 小时，单独安排一天、不强行塞满"
        )
    if len(result.clusters) < requirement.days:
        notes.append(
            f"可排景点只有 {len(state['candidates'])} 个，按每天至少 {MIN_POIS_PER_DAY} 个排，"
            f"只够排满 {len(result.clusters)} 天；其余 {requirement.days - len(result.clusters)} 天没有内容"
        )
    return {
        "clusters": result.clusters,
        "notes": notes,
        "progress": _append(state, "cluster"),
    }


def _planning_pois(pois: list[Poi], notes: list[str]) -> list[Poi]:
    """建议时长未获取或只是经验值时套用显式标注的规划假设，只影响本次排线，不写回景点库。"""
    assumptions = load_assumptions()
    planned: list[Poi] = []
    for poi in pois:
        label, note = planning_duration(poi, assumptions)
        if note is None:
            planned.append(poi)
            continue
        notes.append(note)
        planned.append(poi.model_copy(update={"suggested_duration_hours": label}))
    return planned


def plan(state: GraphState) -> GraphState:
    requirement = state["requirement"]
    deps = state["deps"]
    notes = list(state.get("notes", []))
    clusters = state["clusters"]

    matrix = deps.matrix_source(state["candidates"]) if deps.matrix_source else {}
    if not matrix:
        notes.append("缺少通勤矩阵，未排入任何景点；通勤时间不能用直线距离估算")

    days: list[DayPlan] = []
    for index, cluster_pois in enumerate(clusters, start=1):
        day_date = requirement.start_date + datetime.timedelta(days=index - 1) if requirement.start_date else None
        planned = _planning_pois(cluster_pois, notes)
        route = plan_day(
            planned,
            matrix,
            start_time=DAY_START,
            end_time=DAY_END,
            date=day_date,
        )
        notes.extend(route.assumptions)
        for skipped in route.skipped:
            notes.append(f"第 {index} 天跳过 {skipped.name}：{skipped.reason}")
        days.append(
            DayPlan(
                day_index=index,
                date=day_date,
                stops=[
                    Stop(poi_id=s.poi_id, name=s.name, start=s.start, end=s.end)
                    for s in route.stops
                ],
            )
        )

    for index in range(len(clusters) + 1, requirement.days + 1):
        day_date = requirement.start_date + datetime.timedelta(days=index - 1) if requirement.start_date else None
        days.append(DayPlan(day_index=index, date=day_date, stops=[]))

    return {
        "matrix": matrix,
        "days": days,
        "notes": notes,
        "progress": _append(state, "plan"),
    }


def _ticket_items(state: GraphState, days: list[DayPlan]) -> list[BudgetItem]:
    lookup = {p.id: p for p in state["pois"]}
    total = 0.0
    free: list[str] = []
    missing: list[str] = []
    undecidable: list[str] = []
    for day in days:
        for stop in day.stops:
            poi = lookup.get(stop.poi_id)
            if poi is None:
                continue
            if UNVERIFIED in poi.ticket_price:
                missing.append(poi.name)
                continue
            price = parse_ticket_price(poi.ticket_price)
            if price is None:
                undecidable.append(poi.name)
                continue
            if price == 0.0:
                free.append(poi.name)
            total += price

    note = "门票金额取自景点库已核实票价"
    if free:
        note += f"；{len(free)} 个景点已核实免费（0 元）：{'、'.join(free)}"
    if missing:
        note += f"；{len(missing)} 个景点票价未获取，未计入"
    if undecidable:
        note += f"；{len(undecidable)} 个景点票价原文无法唯一确定成人标准票价，未计入：{'、'.join(undecidable)}"
    return [
        BudgetItem(
            category="ticket",
            label="门票（景点库已核实票价）",
            amount=round(total, 2),
            source="actual",
            verified=not missing and not undecidable,
            note=note,
        )
    ]


def budget_calc(state: GraphState) -> GraphState:
    requirement = state["requirement"]
    ranges = budget_service.load_city_ranges()
    days = state["days"]
    items = _ticket_items(state, days) + list(state.get("extra_items", []))
    summary = budget_service.estimate_budget(requirement, ranges, items)
    itinerary = Itinerary(requirement=requirement, days=days, budget=summary)
    return {
        "itinerary": itinerary,
        "progress": _append(state, "budget_calc"),
    }


def verify_node(state: GraphState) -> GraphState:
    itinerary = state["itinerary"]
    lookup = {p.id: p for p in state["pois"]}
    report = verify(itinerary, lookup)
    return {"report": report, "progress": _append(state, "verify")}


def narrate(state: GraphState) -> GraphState:
    """LLM 只把已算好的行程写成说明，不参与任何计算。失败就留空并写原因。"""
    notes = list(state.get("notes", []))
    text, reason = write_narrative(state["itinerary"], state["deps"].llm)
    if reason:
        notes.append(reason)
    return {"narrative": text, "notes": notes, "progress": _append(state, "narrate")}


def _route_after_collect(state: GraphState) -> str:
    return "fetch_transport" if state["requirement"] is not None else END


def _route_after_precheck(state: GraphState) -> str:
    feasibility = state.get("feasibility")
    if feasibility is not None and feasibility.feasible is False:
        return END
    return "fetch_pois"


def build_graph():
    graph = StateGraph(GraphState)
    graph.add_node("collect_requirement", collect_requirement)
    graph.add_node("fetch_transport", fetch_transport)
    graph.add_node("fetch_hotels", fetch_hotels)
    graph.add_node("budget_precheck", budget_precheck)
    graph.add_node("fetch_pois", fetch_pois)
    graph.add_node("cluster", cluster)
    graph.add_node("plan", plan)
    graph.add_node("budget_calc", budget_calc)
    graph.add_node("verify", verify_node)
    graph.add_node("narrate", narrate)

    graph.add_edge(START, "collect_requirement")
    graph.add_conditional_edges("collect_requirement", _route_after_collect)
    graph.add_edge("fetch_transport", "fetch_hotels")
    graph.add_edge("fetch_hotels", "budget_precheck")
    graph.add_conditional_edges("budget_precheck", _route_after_precheck)
    graph.add_edge("fetch_pois", "cluster")
    graph.add_edge("cluster", "plan")
    graph.add_edge("plan", "budget_calc")
    graph.add_edge("budget_calc", "verify")
    graph.add_edge("verify", "narrate")
    graph.add_edge("narrate", END)
    return graph.compile()


def run_trip(user_text: str, deps: TripDeps | None = None) -> TripResult:
    graph = build_graph()
    final = graph.invoke(
        {
            "user_text": user_text,
            "deps": deps or TripDeps(),
            "collection": CollectionState(),
            "progress": [],
            "notes": [],
        }
    )
    collection = final["collection"]
    return TripResult(
        collection=collection,
        requirement=final.get("requirement"),
        feasibility=final.get("feasibility"),
        alternatives=final.get("alternatives", []),
        affordable_days=final.get("affordable_days"),
        itinerary=final.get("itinerary"),
        report=final.get("report"),
        progress=final.get("progress", []),
        notes=dedupe_notes(final.get("notes", [])),
        assumptions=collection.assumptions,
        transport=final.get("transport"),
        hotels=final.get("hotels"),
        booking_links=final.get("booking_links", []),
        narrative=final.get("narrative"),
    )
