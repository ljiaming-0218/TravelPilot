from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.models.budget import BudgetItem, BudgetSummary
from app.models.requirement import TripRequirement
from app.services import budget_service as bs

RANGES = {
    "chengdu": {
        "display_name": "成都",
        "lodging": {"min": 200, "max": 350, "median": 275},
        "dining": {"min": 100, "max": 200, "median": 150},
        "source": "经验区间，未核实",
        "verified_at": "2026-12-09",
    }
}
NO_CITY: dict = {}


def make_req(**overrides) -> TripRequirement:
    base = {
        "origin_city": "重庆",
        "destination_city": "chengdu",
        "days": 3,
        "nights": 2,
        "people": 2,
        "total_budget": 3000,
    }
    base.update(overrides)
    return TripRequirement(**base)


def test_lodging_placeholder_uses_city_median_times_nights() -> None:
    item = bs.resolve_placeholder("lodging", make_req(), RANGES)
    assert item.amount == 275 * 2
    assert item.source == "city_median"
    assert item.verified is False


def test_dining_placeholder_uses_city_median_times_people_and_days() -> None:
    item = bs.resolve_placeholder("dining", make_req(), RANGES)
    assert item.amount == 150 * 2 * 3
    assert item.source == "city_median"


def test_user_cap_beats_city_median() -> None:
    req = make_req(category_caps={"lodging": 500})
    item = bs.resolve_placeholder("lodging", req, RANGES)
    assert item.amount == 500
    assert item.source == "user_cap"


def test_ratio_fallback_only_when_city_has_no_range_table() -> None:
    req = make_req(destination_city="beijing")
    item = bs.resolve_placeholder("lodging", req, NO_CITY)
    assert item.source == "ratio_fallback"
    assert item.amount == pytest.approx(3000 * bs.RATIO_FALLBACK["lodging"])


def test_known_city_never_falls_back_to_ratio() -> None:
    item = bs.resolve_placeholder("transport", make_req(), RANGES)
    assert item.source == "unpriced"
    assert item.amount == 0


def test_estimate_budget_covers_all_five_categories() -> None:
    summary = bs.estimate_budget(make_req(), RANGES)
    assert {i.category for i in summary.items} == {
        "transport",
        "lodging",
        "ticket",
        "dining",
        "other",
    }


def test_summary_total_equals_sum_of_items() -> None:
    summary = bs.estimate_budget(make_req(), RANGES)
    assert summary.total == pytest.approx(sum(i.amount for i in summary.items))


def test_summary_rejects_handwritten_total() -> None:
    items = [BudgetItem(category="lodging", label="住宿", amount=550, source="city_median")]
    with pytest.raises(ValidationError):
        BudgetSummary(
            items=items,
            cap=3000,
            total=999,
            unverified_total=550,
            within_budget=True,
        )


def test_unverified_total_excludes_verified_items() -> None:
    req = make_req()
    extra = [
        BudgetItem(
            category="transport",
            label="重庆→成都 高铁",
            amount=800,
            source="actual",
            verified=True,
        )
    ]
    summary = bs.estimate_budget(req, RANGES, extra_items=extra)
    assert summary.unverified_total == pytest.approx(summary.total - 800)


def test_feasibility_is_undecidable_when_categories_unpriced() -> None:
    result = bs.check_feasibility(make_req(), RANGES)
    assert result.feasible is None
    assert "transport" in result.unpriced_categories


def test_undecidable_feasibility_reports_lower_bound_and_remaining() -> None:
    """判不了可行性时要说清「已知的是下限」和「还剩多少额度」，不能只说无法判定。"""
    result = bs.check_feasibility(make_req(), RANGES)
    assert result.feasible is None
    assert "下限" in result.message
    assert "剩余额度" in result.message
    assert str(int(result.cap - result.known_total)) in result.message
    for category in result.unpriced_categories:
        assert category in result.message


def test_feasibility_true_when_all_categories_priced() -> None:
    extra = [
        BudgetItem(category="transport", label="高铁", amount=800, source="actual", verified=True),
        BudgetItem(category="ticket", label="门票", amount=200, source="actual", verified=True),
        BudgetItem(category="other", label="其他", amount=100, source="actual", verified=True),
    ]
    result = bs.check_feasibility(make_req(), RANGES, extra_items=extra)
    assert result.unpriced_categories == []
    assert result.feasible is True


def test_feasibility_false_when_known_total_exceeds_cap() -> None:
    extra = [
        BudgetItem(category="transport", label="高铁", amount=800, source="actual", verified=True),
        BudgetItem(category="ticket", label="门票", amount=200, source="actual", verified=True),
        BudgetItem(category="other", label="其他", amount=100, source="actual", verified=True),
    ]
    result = bs.check_feasibility(make_req(total_budget=2000), RANGES, extra_items=extra)
    assert result.feasible is False
    assert result.shortfall == pytest.approx(550)


def test_alternatives_report_per_category_savings() -> None:
    summary = bs.estimate_budget(make_req(), RANGES)
    alts = bs.alternatives(make_req(), summary, RANGES)
    savings = {a.name: a.saving for a in alts}
    assert savings["住宿降到区间下限"] == pytest.approx((275 - 200) * 2)
    assert savings["餐饮降到区间下限"] == pytest.approx((150 - 100) * 2 * 3)
    assert savings["住宿与餐饮同时降到区间下限"] == pytest.approx(450)


def test_alternatives_are_sorted_by_saving_desc() -> None:
    summary = bs.estimate_budget(make_req(), RANGES)
    alts = bs.alternatives(make_req(), summary, RANGES)
    assert [a.saving for a in alts] == sorted((a.saving for a in alts), reverse=True)


def test_alternative_new_total_matches_summary_minus_saving() -> None:
    summary = bs.estimate_budget(make_req(), RANGES)
    for alt in bs.alternatives(make_req(), summary, RANGES):
        assert alt.new_total == pytest.approx(summary.total - alt.saving)


def test_alternatives_empty_when_city_has_no_range_table() -> None:
    req = make_req(destination_city="beijing")
    summary = bs.estimate_budget(req, NO_CITY)
    assert bs.alternatives(req, summary, NO_CITY) == []


def test_load_city_ranges_reads_repo_file() -> None:
    ranges = bs.load_city_ranges()
    assert ranges["chengdu"]["lodging"]["median"] == 275
    assert ranges["chengdu"]["dining"]["median"] == 150


# --- 合计闭合与分项汇总 ---


def _lines(*pairs: tuple[str, float, str, bool]) -> list[BudgetItem]:
    return [
        BudgetItem(category=category, label=category, amount=amount, source=source, verified=verified)
        for category, amount, source, verified in pairs
    ]


def test_total_and_remaining_are_derived_from_items() -> None:
    summary = BudgetSummary.from_items(
        _lines(
            ("transport", 616, "actual", True),
            ("lodging", 600, "city_median", False),
            ("ticket", 310, "actual", True),
            ("dining", 900, "city_median", False),
        ),
        cap=3000,
    )
    assert summary.total == 2426.0
    assert summary.remaining == 574.0
    assert summary.within_budget is True


def test_over_budget_is_flagged() -> None:
    summary = BudgetSummary.from_items(
        _lines(("lodging", 1500, "city_median", False), ("dining", 1600, "city_median", False)),
        cap=3000,
    )
    assert summary.total == 3100.0
    assert summary.remaining == -100.0
    assert summary.within_budget is False


def test_unverified_lines_still_count_toward_total() -> None:
    """未获取项按占位价计入合计，不存在「不计入合计」的项。"""
    summary = BudgetSummary.from_items(
        _lines(("transport", 616, "actual", True), ("lodging", 600, "user_cap", False)),
        cap=3000,
    )
    assert summary.total == 1216.0
    assert summary.by_category("lodging") == 600.0


def test_by_category_ignores_other_categories() -> None:
    summary = BudgetSummary.from_items(
        _lines(
            ("ticket", 55, "actual", True),
            ("ticket", 50, "actual", True),
            ("dining", 150, "city_median", False),
        ),
        cap=3000,
    )
    assert summary.by_category("ticket") == 105.0
    assert summary.by_category("dining") == 150.0
    assert summary.by_category("transport") == 0.0


def test_negative_amount_rejected() -> None:
    with pytest.raises(ValidationError):
        BudgetItem(category="other", label="x", amount=-1, source="actual")


# --- 超预算时能撑几天 ---


def test_affordable_days_shortens_trip_until_within_cap() -> None:
    req = make_req(days=9, nights=8, total_budget=3000)
    assert bs.affordable_days(req, RANGES) == 5


def test_affordable_days_is_zero_when_one_day_still_exceeds() -> None:
    req = make_req(days=3, nights=2, total_budget=100)
    assert bs.affordable_days(req, RANGES) == 0


def test_affordable_days_never_exceeds_requested_days() -> None:
    req = make_req(days=3, nights=2, total_budget=100000)
    assert bs.affordable_days(req, RANGES) == 3
