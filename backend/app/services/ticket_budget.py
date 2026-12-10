"""门票预算项：只从景点库已核实票价算，不接受任何外部传入的金额。

主链路、增量修改与导出共用这一份实现（都经 `budget_rebuild.rebuild_budget`），
避免几处各写一遍后漂移——换景点后门票分项必须由同一套规则重算。

红线：不存在「不计入合计」的项。票价未获取、或原文无法唯一确定成人标准价时，
按占位价计入合计并标未核实，单独成一个分项，与已核实门票分开标注来源。
"""

from __future__ import annotations

import statistics

from app.models.budget import BudgetItem
from app.models.itinerary import DayPlan
from app.models.poi import UNVERIFIED, Poi
from app.services.ticket_price import parse_ticket_price

# 全库没有任何已核实正价时无法从数据推导占位价，退到这个显式经验值（仍标未核实）。
FALLBACK_PLACEHOLDER_PRICE = 60.0


def _verified_price(poi: Poi) -> float | None:
    if UNVERIFIED in (poi.ticket_price or ""):
        return None
    return parse_ticket_price(poi.ticket_price)


def placeholder_unit_price(pois: list[Poi]) -> tuple[float, str]:
    """占位单价规则：景点库已核实成人正价的中位数；无正价样本时退到显式经验值。

    只用正价样本：免费景点（0 元）进中位数会把占位价压低，等于低估预算。
    """
    paid = sorted(price for price in (_verified_price(p) for p in pois) if price and price > 0)
    if paid:
        unit = round(statistics.median(paid), 2)
        return unit, f"景点库已核实成人票价中位数（样本 {len(paid)} 条，{paid[0]}–{paid[-1]} 元）"
    return (
        FALLBACK_PLACEHOLDER_PRICE,
        f"景点库无已核实正价样本，按固定经验占位价 {FALLBACK_PLACEHOLDER_PRICE} 元/人",
    )


def build_ticket_items(days: list[DayPlan], pois: list[Poi], *, people: int) -> list[BudgetItem]:
    """按行程里实际排入的景点汇总门票，最多两个分项：已核实门票、占位门票。

    金额一律乘人数——门票是按人卖的，餐饮与住宿在 budget_service 里已经乘了。
    """
    lookup = {p.id: p for p in pois}
    verified_total = 0.0
    free: list[str] = []
    placeholders: list[tuple[str, str]] = []

    for day in days:
        for stop in day.stops:
            if not stop.poi_id:
                continue
            poi = lookup.get(stop.poi_id)
            if poi is None:
                continue
            if UNVERIFIED in (poi.ticket_price or ""):
                placeholders.append((poi.name, "票价未获取"))
                continue
            price = parse_ticket_price(poi.ticket_price)
            if price is None:
                placeholders.append((poi.name, "票价原文无法唯一确定成人标准票价"))
                continue
            if price == 0.0:
                free.append(poi.name)
            verified_total += price * people

    items: list[BudgetItem] = []
    if verified_total or free:
        note = f"门票金额取自景点库已核实票价，按 {people} 人计"
        if free:
            note += f"；{len(free)} 个景点已核实免费（0 元）：{'、'.join(free)}"
        items.append(
            BudgetItem(
                category="ticket",
                label="门票（景点库已核实票价）",
                amount=round(verified_total, 2),
                source="actual",
                verified=True,
                note=note,
            )
        )

    if placeholders:
        unit, rule = placeholder_unit_price(pois)
        detail = "、".join(f"{name}（{reason}）" for name, reason in placeholders)
        items.append(
            BudgetItem(
                category="ticket",
                label="门票（未获取，按占位价计入）",
                amount=round(unit * people * len(placeholders), 2),
                source="ticket_placeholder",
                verified=False,
                note=(
                    f"{len(placeholders)} 个景点票价无法确定，按占位价 {unit} 元/人 × {people} 人计入，"
                    f"未核实，以实际票价为准；占位规则：{rule}；明细：{detail}"
                ),
            )
        )
    return items
