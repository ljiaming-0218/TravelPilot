"""增量修改：三类修改的重算范围写死，不重跑全链路。

- swap_poi（换景点）：局部 —— 只重排受影响那一天，冻结跨城交通与酒店。
- change_days（改天数）：分区与住宿区域重算，跨城交通按新日期重查。
- change_budget / change_destination（改预算/换目的地）：全量 —— 必须重跑。

本模块只决定「哪些部分要重算」，不自己算价格和时间。
重排一天时复用 route_optimizer.plan_day，通勤时间仍只来自真实矩阵。
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from app.models.budget import BudgetItem
from app.models.itinerary import DayPlan, Itinerary, Stop
from app.models.poi import Poi
from app.services import budget_service, ticket_budget

ChangeKind = Literal["swap_poi", "change_days", "change_budget", "change_destination"]


class ChangeRequest(BaseModel):
    kind: ChangeKind
    day_index: int | None = None
    old_poi_id: str | None = None
    new_poi_id: str | None = None


class ChangeResult(BaseModel):
    scope: RecalcScope
    itinerary: Itinerary | None
    needs_full_rerun: bool
    notes: list[str]


@dataclass(frozen=True)
class RecalcScope:
    """重算范围。字段为 False 的部分一律冻结，调用方不得重查。"""

    replan_days: tuple[int, ...]
    recluster: bool = False
    rebook_lodging: bool = False
    requery_transport: bool = False
    recalc_budget: bool = True
    full_rerun: bool = False

    def describe(self) -> str:
        if self.full_rerun:
            return "全量重跑"
        parts = []
        if self.replan_days:
            parts.append(f"重排第 {', '.join(map(str, self.replan_days))} 天")
        if self.recluster:
            parts.append("重做分区")
        if self.rebook_lodging:
            parts.append("重算住宿区域")
        if self.requery_transport:
            parts.append("按新日期重查跨城交通")
        if self.recalc_budget:
            parts.append("重算预算")
        return "；".join(parts)


def plan_scope(kind: ChangeKind, *, day_index: int | None = None) -> RecalcScope:
    """按修改类型返回固定重算范围。这是写死的规则，不由模型判断。"""
    if kind == "swap_poi":
        if day_index is None:
            raise ValueError("换景点必须指定 day_index")
        return RecalcScope(
            replan_days=(day_index,),
            rebook_lodging=False,
            requery_transport=False,
            recalc_budget=True,  # 门票变了，预算要重算；交通与酒店冻结
        )
    if kind == "change_days":
        return RecalcScope(
            replan_days=(),
            recluster=True,
            rebook_lodging=True,
            requery_transport=True,  # 新日期 → 跨城交通重查
            recalc_budget=True,
        )
    if kind in ("change_budget", "change_destination"):
        return RecalcScope(
            replan_days=(),
            recluster=True,
            rebook_lodging=True,
            requery_transport=True,
            recalc_budget=True,
            full_rerun=True,
        )
    raise ValueError(f"未知修改类型：{kind}")


def freeze_unchanged_days(itinerary: Itinerary, scope: RecalcScope) -> dict[int, DayPlan]:
    """返回不需要重排的日子（对象原样保留，证明冻结生效）。"""
    if scope.full_rerun:
        return {}
    return {
        day.day_index: day
        for day in itinerary.days
        if day.day_index not in scope.replan_days
    }


def poi_in_day(itinerary: Itinerary, day_index: int, poi_id: str) -> bool:
    return any(
        stop.poi_id == poi_id
        for day in itinerary.days
        if day.day_index == day_index
        for stop in day.stops
    )


def replace_poi_in_day(
    itinerary: Itinerary,
    day_index: int,
    old_poi_id: str,
    new_poi: Poi,
    pois: list[Poi],
) -> Itinerary:
    """在指定一天用一个景点替换另一个，保留当天其他节点的时间线。

    只改 poi 节点，不碰其他日子、不碰预算合计——预算由调用方按 scope 重算。
    """
    new_days: list[DayPlan] = []
    for day in itinerary.days:
        if day.day_index != day_index:
            new_days.append(day)
            continue
        stops = [
            stop.model_copy(
                update={
                    "poi_id": new_poi.id,
                    "name": new_poi.name,
                    "lat": new_poi.lat,
                    "lng": new_poi.lng,
                }
            )
            if stop.poi_id == old_poi_id
            else stop
            for stop in day.stops
        ]
        new_days.append(day.model_copy(update={"stops": stops}))
    return itinerary.model_copy(update={"days": new_days})


def apply_change(
    itinerary: Itinerary,
    change: ChangeRequest,
    pois: list[Poi],
    matrix: dict[tuple[str, str], int] | None = None,
    frozen_extra_items: list[BudgetItem] | None = None,
) -> ChangeResult:
    """按写死的重算范围执行修改。

    只有「换景点」能局部执行：用真实通勤矩阵重排受影响那一天，
    其他天原样保留（冻结跨城交通与酒店）。其余三类改动会改变分区/日期/目的地，
    局部修补只会得到看似合理实则失真的行程，因此只返回重算范围，
    由调用方重新走一遍完整链路（graph），不在这里偷偷算。

    预算一律重算：门票按新行程从景点库已核实票价算，其余分项沿用调用方给出的
    冻结项（跨城交通与住宿）。调用方不得把前端传来的金额传进来。
    """
    scope = plan_scope(change.kind, day_index=change.day_index)
    notes: list[str] = []

    if not scope.full_rerun and change.kind == "swap_poi":
        if change.day_index is None:
            raise ValueError("换景点必须指定 day_index")
        if change.new_poi_id is None:
            raise ValueError("换景点必须指定 new_poi_id")
        lookup = {p.id: p for p in pois}
        new_poi = lookup.get(change.new_poi_id)
        if new_poi is None:
            raise ValueError(f"景点库中无 {change.new_poi_id}")
        target = next(
            (d for d in itinerary.days if d.day_index == change.day_index), None
        )
        if target is None:
            raise ValueError(f"行程中没有第 {change.day_index} 天")

        # 换景点必须真的换掉一个：old_poi_id 不在当天就报错，不静默变成追加。
        old_ids = [s.poi_id for s in target.stops if s.poi_id]
        if change.old_poi_id is None:
            raise ValueError("换景点必须指定 old_poi_id；新增景点请走完整链路重新生成")
        if change.old_poi_id not in old_ids:
            raise ValueError(
                f"第 {change.day_index} 天没有 {change.old_poi_id}，无法替换"
            )
        ids = [change.new_poi_id if i == change.old_poi_id else i for i in old_ids]
        # 去掉重复但保留顺序
        ids = list(dict.fromkeys(ids))
        day_pois = [lookup[i] for i in ids if i in lookup]

        from app.services.duration_assumptions import load_assumptions, planning_duration
        from app.services.route_optimizer import plan_day

        assumptions = load_assumptions()
        # 开放时间一律交给 plan_day 判定：它对 opening_rules 用 resolve_opening_rule，
        # 对文本用 parse_opening_hours + window_for(weekday)。没有出行日期时
        # weekday 为 None，window_for 会取各开放日窗口的交集（必然开放的时段），
        # 这里不再自己兜底成「今天」，避免同一份行程在不同日子重排出不同结果。
        day_date = target.date
        if day_date is None and itinerary.requirement.start_date:
            day_date = itinerary.requirement.start_date + datetime.timedelta(
                days=change.day_index - 1
            )

        planned: list[Poi] = []
        for p in day_pois:
            # 与主链路一致：建议时长未获取/经验值时套用显式标注的规划假设，
            # 只影响本次重排，不写回景点库。
            label, duration_note = planning_duration(p, assumptions)
            if duration_note:
                notes.append(duration_note)
            planned.append(
                p if label == p.suggested_duration_hours
                else p.model_copy(update={"suggested_duration_hours": label})
            )

        route = plan_day(
            planned,
            matrix or {},
            start_time=datetime.time(9, 30),
            end_time=datetime.time(20, 0),
            date=day_date,
        )
        notes.extend(route.assumptions)
        for skipped in route.skipped:
            notes.append(f"第 {change.day_index} 天跳过 {skipped.name}：{skipped.reason}")

        # 保留当天非 poi 节点（用餐 / 住宿 / 交通），重排只动景点。
        kept_stops = [s for s in target.stops if s.kind != "poi"]
        replanned_stops = [
            Stop(
                kind="poi",
                poi_id=s.poi_id,
                name=s.name,
                start=s.start,
                end=s.end,
                lat=lookup[s.poi_id].lat if s.poi_id in lookup else None,
                lng=lookup[s.poi_id].lng if s.poi_id in lookup else None,
            )
            for s in route.stops
        ]
        merged = sorted(replanned_stops + kept_stops, key=lambda s: s.start)

        frozen = freeze_unchanged_days(itinerary, scope)
        new_days = [
            frozen[i] if i in frozen else DayPlan(
                day_index=change.day_index,
                date=target.date,
                stops=merged,
            )
            for i in sorted({*(d.day_index for d in itinerary.days), change.day_index})
        ]

        # 预算按新行程重算：门票从景点库算，其余分项沿用冻结项。
        requirement = itinerary.requirement
        ranges = budget_service.load_city_ranges()
        ticket_items = ticket_budget.build_ticket_items(new_days, pois)
        summary = budget_service.estimate_budget(
            requirement, ranges, ticket_items + list(frozen_extra_items or [])
        )
        notes.append(
            f"仅重排第 {change.day_index} 天；跨城交通与住宿冻结，"
            f"门票与预算合计已按新行程重算"
        )
        return ChangeResult(
            scope=scope,
            itinerary=Itinerary(
                requirement=requirement, days=new_days, budget=summary
            ),
            needs_full_rerun=False,
            notes=notes,
        )

    notes.append(
        "本次修改会改变分区、日期或目的地，不能用局部补丁修正；"
        "请用新的需求重新走完整链路，避免得到时间线与预算失真的行程"
    )
    return ChangeResult(
        scope=scope,
        itinerary=None,
        needs_full_rerun=True,
        notes=notes,
    )
