from __future__ import annotations

import json
from datetime import date, time
from pathlib import Path

import pytest

from app.models.budget import BudgetItem, BudgetSummary
from app.models.itinerary import DayPlan, Itinerary, Stop
from app.models.poi import Poi
from app.models.requirement import TripRequirement
from app.agents import verifier as vf

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
CASES_FILE = Path(__file__).resolve().parent / "test_injected_errors_10.json"


@pytest.fixture(scope="module")
def poi_lookup() -> dict[str, Poi]:
    raw = json.loads((DATA_DIR / "chengdu_poi.json").read_text(encoding="utf-8"))
    return {item["id"]: Poi.model_validate(item) for item in raw["pois"]}


@pytest.fixture(scope="module")
def cases() -> list[dict]:
    return json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]


def build_itinerary(case: dict) -> Itinerary:
    days = [
        DayPlan(
            day_index=day["day_index"],
            date=date.fromisoformat(day["date"]) if day.get("date") else None,
            stops=[
                Stop(
                    poi_id=s["poi_id"],
                    name=s["name"],
                    start=time.fromisoformat(s["start"]),
                    end=time.fromisoformat(s["end"]),
                )
                for s in day["stops"]
            ],
        )
        for day in case["days"]
    ]
    budget = BudgetSummary.from_items(
        [BudgetItem(**item) for item in case["budget"]["items"]],
        cap=case["budget"]["cap"],
    )
    return Itinerary(
        requirement=TripRequirement(**case["requirement"]),
        days=days,
        budget=budget,
    )


def test_injected_error_case_count(cases: list[dict]) -> None:
    assert len(cases) == 10


def test_all_injected_errors_are_detected(cases: list[dict], poi_lookup: dict[str, Poi]) -> None:
    missed: list[str] = []
    for case in cases:
        report = vf.verify(build_itinerary(case), poi_lookup)
        matched = [i for i in report.issues if i.code == case["expected_code"]]
        if not matched or any(i.severity != case["expected_severity"] for i in matched):
            missed.append(case["id"])
    assert missed == [], f"未检出：{missed}"
