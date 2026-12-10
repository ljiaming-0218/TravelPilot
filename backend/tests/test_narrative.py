from __future__ import annotations

import datetime
from datetime import time

from app.models.budget import BudgetItem, BudgetSummary
from app.models.itinerary import DayPlan, Itinerary, Stop
from app.models.requirement import TripRequirement
from app.services.narrative import write_narrative


class FakeLlm:
    def __init__(self, payload: dict | None = None, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system: str, user: str) -> dict | None:
        self.calls.append((system, user))
        if self.error is not None:
            raise self.error
        return self.payload


def make_itinerary(**requirement_overrides: object) -> Itinerary:
    data: dict[str, object] = {
        "origin_city": "重庆",
        "destination_city": "成都",
        "days": 2,
        "nights": 1,
        "people": 2,
        "total_budget": 3000,
    }
    data.update(requirement_overrides)
    requirement = TripRequirement(**data)
    days = [
        DayPlan(
            day_index=1,
            date=datetime.date(2026, 12, 17),
            stops=[Stop(poi_id="a", name="甲景点", start=time(9, 30), end=time(11, 30))],
        ),
        DayPlan(day_index=2, date=datetime.date(2026, 12, 18), stops=[]),
    ]
    budget = BudgetSummary.from_items(
        [BudgetItem(category="lodging", label="住宿", amount=275, source="city_median")],
        cap=3000,
    )
    return Itinerary(requirement=requirement, days=days, budget=budget)


# --- 正常路径 ---------------------------------------------------------------


def test_returns_narrative_from_llm() -> None:
    llm = FakeLlm({"narrative": "第一天上午去甲景点，第二天留白。"})
    text, reason = write_narrative(make_itinerary(), llm)
    assert text == "第一天上午去甲景点，第二天留白。"
    assert reason is None


def test_numbers_already_in_facts_are_allowed() -> None:
    llm = FakeLlm({"narrative": "第 1 天 09:30 去甲景点，住宿 275 元，总预算 3000 元。"})
    text, reason = write_narrative(make_itinerary(), llm)
    assert text is not None
    assert reason is None


def test_prompt_carries_the_facts() -> None:
    llm = FakeLlm({"narrative": "说明"})
    write_narrative(make_itinerary(), llm)
    system, user = llm.calls[0]
    assert "甲景点" in user
    assert "275" in user
    assert "3000" in user
    assert "不要" in system


# --- 红线：不引入新数字 -----------------------------------------------------


def test_number_absent_from_facts_is_rejected() -> None:
    llm = FakeLlm({"narrative": "全程只需 9999 元。"})
    text, reason = write_narrative(make_itinerary(), llm)
    assert text is None
    assert reason is not None


def test_invented_price_is_rejected() -> None:
    llm = FakeLlm({"narrative": "门票 88 元。"})
    text, reason = write_narrative(make_itinerary(), llm)
    assert text is None
    assert reason is not None


# --- 降级 -------------------------------------------------------------------


def test_returns_none_without_llm() -> None:
    text, reason = write_narrative(make_itinerary(), None)
    assert text is None
    assert reason is None


def test_falls_back_on_llm_error() -> None:
    text, reason = write_narrative(make_itinerary(), FakeLlm(error=RuntimeError("网络不可达")))
    assert text is None
    assert reason is not None


def test_falls_back_on_non_dict_payload() -> None:
    text, reason = write_narrative(make_itinerary(), FakeLlm(payload=None))
    assert text is None
    assert reason is not None


def test_falls_back_on_non_string_narrative() -> None:
    text, reason = write_narrative(make_itinerary(), FakeLlm({"narrative": ["甲", "乙"]}))
    assert text is None
    assert reason is not None


def test_falls_back_on_empty_narrative() -> None:
    text, reason = write_narrative(make_itinerary(), FakeLlm({"narrative": "   "}))
    assert text is None
    assert reason is not None


# --- 红线：过敏/忌口不外发 ---------------------------------------------------


def test_prompt_never_contains_dietary_restrictions() -> None:
    llm = FakeLlm({"narrative": "说明"})
    write_narrative(make_itinerary(dietary_restrictions=["花生"]), llm)
    system, user = llm.calls[0]
    assert "花生" not in system
    assert "花生" not in user
