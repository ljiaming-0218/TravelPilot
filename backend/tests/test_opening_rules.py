from __future__ import annotations

import json
from datetime import date, time
from pathlib import Path

from app.agents.verifier import check_opening_hours, resolve_opening_rule
from app.models.itinerary import DayPlan, Stop
from app.models.poi import Poi
from app.services import route_optimizer as ro

DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def load_pois() -> dict[str, Poi]:
    raw = json.loads((DATA_DIR / "chengdu_poi.json").read_text(encoding="utf-8"))
    return {item["id"]: Poi.model_validate(item) for item in raw["pois"]}


POIS = load_pois()


def test_dujiangyan_uses_winter_window() -> None:
    rule = resolve_opening_rule(
        POIS["dujiangyan"].opening_rules, date(2026, 1, 15)
    )
    assert rule is not None
    assert (rule.open, rule.close) == (time(8, 0), time(17, 0))
    assert rule.last_entry == time(17, 0)


def test_dujiangyan_uses_regular_window() -> None:
    rule = resolve_opening_rule(POIS["dujiangyan"].opening_rules, date(2026, 12, 15))
    assert rule is not None
    assert (rule.open, rule.close) == (time(8, 0), time(18, 0))
    assert rule.last_entry == time(17, 30)


def test_panda_base_switches_season_window() -> None:
    summer = resolve_opening_rule(POIS["panda_base"].opening_rules, date(2026, 7, 1))
    winter = resolve_opening_rule(POIS["panda_base"].opening_rules, date(2026, 12, 15))
    assert summer is not None and winter is not None
    assert (summer.open, summer.close, summer.last_entry) == (time(7, 30), time(18, 0), time(17, 0))
    assert (winter.open, winter.close, winter.last_entry) == (time(8, 0), time(17, 30), time(16, 30))


def test_jinli_uses_visiting_window_not_merchant_hours() -> None:
    rule = resolve_opening_rule(POIS["jinli_street"].opening_rules, date(2026, 12, 15))
    assert rule is not None
    assert (rule.open, rule.close) == (time(8, 0), time(22, 30))


def test_unmatched_date_is_unresolved_not_guessed() -> None:
    p = POIS["dujiangyan"].model_copy(
        update={"opening_rules": [r.model_copy(update={"months": [1]}) for r in POIS["dujiangyan"].opening_rules]}
    )
    assert resolve_opening_rule(p.opening_rules, date(2026, 7, 1)) is None


def test_verifier_accepts_late_visit_when_rule_allows_it() -> None:
    day = DayPlan(
        day_index=1,
        date=date(2026, 12, 15),
        stops=[Stop(poi_id="jinli_street", name="锦里古街", start=time(20, 0), end=time(21, 0))],
    )
    assert check_opening_hours(day, POIS) == []


def test_verifier_rejects_visit_after_rule_last_entry() -> None:
    day = DayPlan(
        day_index=1,
        date=date(2026, 12, 15),
        stops=[Stop(poi_id="panda_base", name="熊猫基地", start=time(16, 45), end=time(17, 30))],
    )
    issues = check_opening_hours(day, POIS)
    assert [i.code for i in issues] == ["opening_hours"]
    assert "停止入馆" in issues[0].message


def test_plan_day_uses_date_rule_instead_of_ambiguous_text() -> None:
    p = POIS["jinli_street"].model_copy(update={"suggested_duration_hours": "1.5"})
    route = ro.plan_day(
        [p], {("hotel", p.id): 10}, start_time=time(19, 0), end_time=time(22, 0),
        date=date(2026, 12, 15), anchor_id="hotel",
    )
    assert [s.poi_id for s in route.stops] == [p.id]


def test_cluster_sizes_are_balanced() -> None:
    pois = [
        p for p in POIS.values()
        if p.status != "closed" and p.lat is not None and p.lng is not None and p.opening_rules
    ] + [POIS["wuhou_shrine"]]
    result = ro.cluster_pois(pois, 3, min_per_day=2)
    sizes = sorted(len(c) for c in result.clusters)
    assert sizes[0] >= 2
    assert sizes[-1] - sizes[0] <= 1
