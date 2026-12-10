from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

Category = Literal["transport", "lodging", "ticket", "dining", "other"]
PlaceholderSource = Literal[
    "actual",
    "user_cap",
    "city_median",
    "ratio_fallback",
    "snapshot",
    "ticket_placeholder",
    "unpriced",
]
CATEGORIES: tuple[Category, ...] = ("transport", "lodging", "ticket", "dining", "other")


class BudgetItem(BaseModel):
    category: Category
    label: str
    amount: float = Field(ge=0)
    source: PlaceholderSource
    verified: bool = False
    note: str = ""


class BudgetSummary(BaseModel):
    """预算合计表。合计与是否超支一律由分项算出，不接受手写。

    extra="forbid" 让手写 total / unverified_total / within_budget 直接报错，
    从结构上排除「不计入合计」的项；未获取项按占位价计入并标 verified=False。
    """

    model_config = ConfigDict(extra="forbid")

    items: list[BudgetItem]
    cap: float = Field(ge=0)

    @computed_field
    @property
    def total(self) -> float:
        return round(sum(i.amount for i in self.items), 2)

    @computed_field
    @property
    def unverified_total(self) -> float:
        return round(sum(i.amount for i in self.items if not i.verified), 2)

    @computed_field
    @property
    def remaining(self) -> float:
        return round(self.cap - self.total, 2)

    @computed_field
    @property
    def within_budget(self) -> bool:
        return self.total <= self.cap

    def by_category(self, category: Category) -> float:
        return round(sum(i.amount for i in self.items if i.category == category), 2)

    @classmethod
    def from_items(cls, items: list[BudgetItem], cap: float) -> BudgetSummary:
        return cls(items=items, cap=cap)
