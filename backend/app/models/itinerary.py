from __future__ import annotations

import datetime
from datetime import time
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.models.budget import BudgetSummary
from app.models.requirement import TripRequirement

StopKind = Literal["poi", "meal", "hotel", "transit"]


class Stop(BaseModel):
    """行程时间线上的一个节点。

    poi 类节点的价格与开放时间一律从结构化景点库 join，不由排线环节给出，
    因此 poi_id 必填；meal / hotel / transit 没有对应景点，可以为空。
    """

    kind: StopKind = "poi"
    poi_id: str | None = None
    name: str
    start: time
    end: time
    lat: float | None = None
    lng: float | None = None

    @model_validator(mode="after")
    def _poi_stop_needs_poi_id(self) -> Stop:
        if self.kind == "poi" and not self.poi_id:
            raise ValueError("poi 类节点必须带 poi_id，价格与开放时间只能从景点库 join")
        return self


class DayPlan(BaseModel):
    day_index: int = Field(ge=1)
    date: datetime.date | None = None
    stops: list[Stop] = Field(default_factory=list)


class Itinerary(BaseModel):
    requirement: TripRequirement
    days: list[DayPlan]
    budget: BudgetSummary | None = None
