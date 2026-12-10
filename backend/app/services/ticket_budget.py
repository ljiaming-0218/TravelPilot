"""门票预算项：只从景点库已核实票价算，不接受任何外部传入的金额。

主链路（graph.budget_calc）与增量修改（incremental）共用这一份实现，
避免两处各写一遍后漂移——换景点后门票分项必须由同一套规则重算。
"""

from __future__ import annotations

from app.models.budget import BudgetItem
from app.models.itinerary import DayPlan
from app.models.poi import UNVERIFIED, Poi
from app.services.ticket_price import parse_ticket_price


def build_ticket_items(days: list[DayPlan], pois: list[Poi]) -> list[BudgetItem]:
    """按行程里实际排入的景点，汇总门票分项。

    票价解析不出唯一成人标准价时一律不计入，并在 note 里写明，不猜金额。
    """
    lookup = {p.id: p for p in pois}
    total = 0.0
    free: list[str] = []
    missing: list[str] = []
    undecidable: list[str] = []
    for day in days:
        for stop in day.stops:
            if not stop.poi_id:
                continue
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
