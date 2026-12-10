from __future__ import annotations

from datetime import time
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

UNVERIFIED = "未获取"


class OpeningRule(BaseModel):
    """从官网原文拆出的、可按日期选中的唯一开放窗口。

    这里只记录原文已经给出的月份/星期与时段，不做推断。选不中时视为未获取。
    """

    months: list[int] | None = None
    weekdays: list[int] | None = None
    open: time
    close: time
    last_entry: time | None = None
    note: str = ""

    @field_validator("months")
    @classmethod
    def _months_valid(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        if not value or any(not 1 <= m <= 12 for m in value):
            raise ValueError("months 必须是 1-12 的非空列表")
        return value

    @field_validator("weekdays")
    @classmethod
    def _weekdays_valid(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        if not value or any(not 0 <= w <= 6 for w in value):
            raise ValueError("weekdays 必须是 0-6 的非空列表（0=周一）")
        return value


class Poi(BaseModel):
    """结构化景点记录。

    任何拿不到的事实一律写 UNVERIFIED，不允许留空或凭印象填。
    """

    id: str
    name: str
    aliases: list[str] = Field(default_factory=list)

    lat: float | None = None
    lng: float | None = None
    coord_source: str = UNVERIFIED

    opening_hours: str
    opening_rules: list[OpeningRule] = Field(default_factory=list)
    ticket_price: str
    reservation_required: bool | None = None
    indoor: bool | None = None

    suggested_duration_hours: str
    suitable_for: list[str] = Field(default_factory=list)

    status: Literal["open", "closed"] = "open"
    closed_note: str = ""

    source_urls: list[str] = Field(default_factory=list)
    verified_at: str
    notes: str = ""

    @model_validator(mode="after")
    def _verified_facts_need_sources(self) -> Poi:
        """有已核实事实就必须有来源；全字段未获取的占位记录允许无来源。"""
        if self._has_verified_fact() and not self.source_urls:
            raise ValueError(f"{self.id}: 存在已核实字段但 source_urls 为空")
        return self

    def _has_verified_fact(self) -> bool:
        return (
            self.opening_hours != UNVERIFIED
            or self.ticket_price != UNVERIFIED
            or self.lat is not None
        )

    def has_verified(self, field: str) -> bool:
        return getattr(self, field) != UNVERIFIED
