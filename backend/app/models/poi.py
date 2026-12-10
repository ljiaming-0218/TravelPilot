from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

UNVERIFIED = "未获取"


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
