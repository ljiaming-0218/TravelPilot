from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

from app.models.budget import CATEGORIES, BudgetItem, BudgetSummary, Category
from app.models.requirement import TripRequirement

DEFAULT_RANGES_PATH = Path(__file__).resolve().parents[2] / "data" / "city_ranges.json"

RATIO_FALLBACK: dict[Category, float] = {
    "transport": 0.20,
    "lodging": 0.35,
    "ticket": 0.15,
    "dining": 0.25,
    "other": 0.05,
}

RANGE_KINDS = ("lodging", "dining")


class FeasibilityResult(BaseModel):
    known_total: float
    cap: float
    unpriced_categories: list[Category] = Field(default_factory=list)
    feasible: bool | None
    shortfall: float
    message: str


class Alternative(BaseModel):
    name: str
    changes: dict[Category, float]
    saving: float
    new_total: float
    feasible_after: bool | None


def load_city_ranges(path: Path | str = DEFAULT_RANGES_PATH) -> dict[str, dict]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return raw["cities"]


def _scale(kind: str, unit: float, requirement: TripRequirement) -> float:
    if kind == "lodging":
        return unit * requirement.nights
    return unit * requirement.people * requirement.days


def resolve_city_key(name: str, ranges: dict[str, dict]) -> str | None:
    """城市名可能是拼音键或中文显示名，两种都要能命中。

    只做精确匹配（键名或 display_name），不做模糊猜测——猜错城市等于给错价格区间。
    """
    if name in ranges:
        return name
    for key, city in ranges.items():
        if city.get("display_name") == name:
            return key
    return None


def resolve_placeholder(
    category: Category,
    requirement: TripRequirement,
    ranges: dict[str, dict],
) -> BudgetItem:
    """三档占位：① 用户上限 → ② 城市经验区间中位数 → ③ 总预算比例兜底。

    ③ 只在该城市没有区间表时生效。有区间表但该分项无区间数据时写 unpriced：
    金额按 0 计入并显式标记，绝不假装已知，也绝不隐藏这一项。
    """
    if category in requirement.category_caps:
        return BudgetItem(
            category=category,
            label=f"{category}（用户给定上限）",
            amount=requirement.category_caps[category],
            source="user_cap",
            note="用户给定上限，不是真实报价",
        )

    city_key = resolve_city_key(requirement.destination_city, ranges)
    city = ranges.get(city_key) if city_key else None
    if city is None:
        return BudgetItem(
            category=category,
            label=f"{category}（比例兜底）",
            amount=round(requirement.total_budget * RATIO_FALLBACK[category], 2),
            source="ratio_fallback",
            note="该城市无经验区间表，按总预算固定比例兜底",
        )

    if category in RANGE_KINDS and category in city:
        spec = city[category]
        return BudgetItem(
            category=category,
            label=f"{category}（{spec.get('scope', '')}）",
            amount=round(_scale(category, spec["median"], requirement), 2),
            source="city_median",
            note=f"{city.get('source', '经验区间，未核实')}；区间 {spec['min']}-{spec['max']}，取中位数 {spec['median']}",
        )

    return BudgetItem(
        category=category,
        label=f"{category}（未获取）",
        amount=0.0,
        source="unpriced",
        note="该城市有区间表但此分项无区间数据，需工具结果；当前按 0 计入并标记未获取",
    )


def estimate_budget(
    requirement: TripRequirement,
    ranges: dict[str, dict],
    extra_items: list[BudgetItem] | None = None,
) -> BudgetSummary:
    provided = extra_items or []
    items: list[BudgetItem] = []
    for category in CATEGORIES:
        known = [i for i in provided if i.category == category]
        items.extend(known if known else [resolve_placeholder(category, requirement, ranges)])
    return BudgetSummary.from_items(items, cap=requirement.total_budget)


def check_feasibility(
    requirement: TripRequirement,
    ranges: dict[str, dict],
    extra_items: list[BudgetItem] | None = None,
) -> FeasibilityResult:
    summary = estimate_budget(requirement, ranges, extra_items)
    unpriced = [i.category for i in summary.items if i.source == "unpriced"]
    shortfall = round(max(0.0, summary.total - summary.cap), 2)

    if shortfall > 0:
        feasible: bool | None = False
        message = f"已知分项合计 {summary.total} 元已超出预算上限 {summary.cap} 元，超支 {shortfall} 元"
    elif unpriced:
        feasible = None
        remaining = round(summary.cap - summary.total, 2)
        message = (
            f"已知分项合计 {summary.total} 元（未获取项按 0 计，是下限不是实际花费），"
            f"剩余额度 {remaining} 元；{', '.join(unpriced)} 尚无价格，无法判定是否可行"
        )
    else:
        feasible = True
        message = f"已知分项合计 {summary.total} 元，在预算上限 {summary.cap} 元内"

    return FeasibilityResult(
        known_total=summary.total,
        cap=summary.cap,
        unpriced_categories=unpriced,
        feasible=feasible,
        shortfall=shortfall,
        message=message,
    )


def _floor_amount(kind: str, city: dict, requirement: TripRequirement) -> float | None:
    spec = city.get(kind)
    if spec is None:
        return None
    return round(_scale(kind, spec["min"], requirement), 2)


def affordable_days(
    requirement: TripRequirement,
    ranges: dict[str, dict],
    extra_items: list[BudgetItem] | None = None,
) -> int:
    """按已知分项，总预算最多能撑几天。纯代码递减，不猜价格。

    晚数按「天数 - 1」重算，因为缩短行程时住宿晚数随之减少。
    未获取分项按 0 计，所以结果偏乐观；调用方必须说明这一点。
    """
    for days in range(requirement.days, 0, -1):
        candidate = requirement.model_copy(update={"days": days, "nights": max(days - 1, 0)})
        if check_feasibility(candidate, ranges, extra_items).feasible is not False:
            return days
    return 0


def alternatives(
    requirement: TripRequirement,
    summary: BudgetSummary,
    ranges: dict[str, dict],
) -> list[Alternative]:
    """按分项算能省多少：住宿降档、餐饮降档、两者同时降档。全部取自区间下限，不编造价格。"""
    city_key = resolve_city_key(requirement.destination_city, ranges)
    city = ranges.get(city_key) if city_key else None
    if city is None:
        return []

    current = {i.category: i for i in summary.items}
    options: dict[str, float] = {}
    for kind in RANGE_KINDS:
        item = current.get(kind)
        floor = _floor_amount(kind, city, requirement)
        if item is None or floor is None or item.source != "city_median":
            continue
        saving = round(item.amount - floor, 2)
        if saving > 0:
            options[kind] = saving

    unpriced = [i.category for i in summary.items if i.source == "unpriced"]
    tiers: list[tuple[str, dict[Category, float]]] = []
    if "lodging" in options:
        tiers.append(("住宿降到区间下限", {"lodging": options["lodging"]}))
    if "dining" in options:
        tiers.append(("餐饮降到区间下限", {"dining": options["dining"]}))
    if "lodging" in options and "dining" in options:
        tiers.append(
            (
                "住宿与餐饮同时降到区间下限",
                {"lodging": options["lodging"], "dining": options["dining"]},
            )
        )

    result = [
        Alternative(
            name=name,
            changes=changes,
            saving=round(sum(changes.values()), 2),
            new_total=round(summary.total - sum(changes.values()), 2),
            feasible_after=None if unpriced else (summary.total - sum(changes.values())) <= summary.cap,
        )
        for name, changes in tiers
    ]
    return sorted(result, key=lambda a: -a.saving)
