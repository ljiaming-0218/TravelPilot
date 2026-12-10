from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from app.models.budget import Category

TravelerType = Literal["solo", "couple", "friends", "family_elder", "family_child"]


class TripRequirement(BaseModel):
    """需求收集的产物。dietary_restrictions 只用于本地规则过滤，不进 LLM prompt、不外发。"""

    origin_city: str
    destination_city: str
    days: int = Field(ge=1)
    nights: int = Field(ge=0)
    people: int = Field(ge=1)
    total_budget: float = Field(gt=0)
    start_date: date | None = None
    preferences: list[str] = Field(default_factory=list)
    dietary_restrictions: list[str] = Field(default_factory=list)
    category_caps: dict[Category, float] = Field(default_factory=dict)

    traveler_type: TravelerType = "solo"
    transport_pref: str | None = None
    lodging_pref: str | None = None
    lodging_cap_per_night: float | None = Field(default=None, gt=0)
    dining_cap_per_person_per_day: float | None = Field(default=None, gt=0)
