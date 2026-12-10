"""按行程重建预算：主链路、增量修改、导出三处共用。

导出少算跨城交通的根因就是三处各写一遍「门票 + 冻结项 → estimate_budget」：
主链路的分项是门票 + extra_items（交通项在 extra_items 里），导出只传了门票。
这里收成唯一实现，任何一处漏传冻结项都会在测试里直接暴露。
"""

from __future__ import annotations

from typing import Iterable

from app.models.budget import BudgetItem, BudgetSummary
from app.models.itinerary import DayPlan
from app.models.poi import Poi
from app.models.requirement import TripRequirement
from app.services import budget_service, ticket_budget


def rebuild_budget(
    requirement: TripRequirement,
    days: list[DayPlan],
    pois: list[Poi],
    extra_items: Iterable[BudgetItem] = (),
    ranges: dict[str, dict] | None = None,
) -> BudgetSummary:
    """门票按行程从景点库重算，其余分项沿用调用方给出的冻结项（跨城交通等）。

    调用方不得把前端传来的金额放进 extra_items：冻结项只能来自后端自己的数据源
    或后端行程存档（见 itinerary_store）。
    """
    items = ticket_budget.build_ticket_items(days, pois, people=requirement.people)
    items.extend(extra_items)
    return budget_service.estimate_budget(
        requirement,
        budget_service.load_city_ranges() if ranges is None else ranges,
        items,
    )
