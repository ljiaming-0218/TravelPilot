from __future__ import annotations

import datetime

import pytest
from pydantic import ValidationError

from app.agents.super_agent import (
    MAX_QUESTIONS_PER_ROUND,
    MAX_ROUNDS,
    CollectionState,
    RequirementDraft,
    collect,
    missing_fields,
    parse_requirement,
    strip_dietary_clauses,
)
from app.models.requirement import TripRequirement


FULL_TEXT = "重庆 → 成都 3 天 2 晚，预算 3000，2 人，喜欢美食"


class FakeLlm:
    """记录调用的假客户端。payload 为 None 表示没拿到结果。"""

    def __init__(self, payload: dict | None = None, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system: str, user: str) -> dict | None:
        self.calls.append((system, user))
        if self.error is not None:
            raise self.error
        return self.payload


def draft(**overrides: object) -> RequirementDraft:
    data: dict[str, object] = {
        "origin_city": "重庆",
        "destination_city": "成都",
        "days": 3,
        "nights": 2,
        "people": 2,
        "total_budget": 3000.0,
    }
    data.update(overrides)
    return RequirementDraft.model_validate(data)


# --- 解析 -------------------------------------------------------------------


def test_parse_full_sentence() -> None:
    result = parse_requirement(FULL_TEXT)
    assert result.origin_city == "重庆"
    assert result.destination_city == "成都"
    assert result.days == 3
    assert result.nights == 2
    assert result.people == 2
    assert result.total_budget == 3000.0
    assert "美食" in result.preferences


def test_parse_chinese_numerals() -> None:
    result = parse_requirement("从北京到成都三天两晚，两个人，预算五千")
    assert result.days == 3
    assert result.nights == 2
    assert result.people == 2
    assert result.total_budget == 5000.0


def test_parse_arrow_and_word_forms() -> None:
    assert parse_requirement("上海去杭州 2 天").destination_city == "杭州"
    assert parse_requirement("上海到杭州 2 天").origin_city == "上海"


def test_parse_merges_into_existing_draft() -> None:
    base = parse_requirement("重庆 → 成都 3 天 2 晚")
    merged = parse_requirement("预算 3000，2 人", base)
    assert merged.total_budget == 3000.0
    assert merged.people == 2
    assert merged.days == 3


def test_parse_ignores_unrelated_numbers() -> None:
    result = parse_requirement("重庆 → 成都 3 天，预算 3000，2 人，2026 年 12 月 20 日出发")
    assert result.days == 3
    assert result.total_budget == 3000.0
    assert result.start_date == datetime.date(2026, 12, 20)


def test_parse_preferences_are_tagged_not_free_text() -> None:
    result = parse_requirement("重庆 → 成都 3 天 2 晚，预算 3000，2 人，喜欢美食和历史")
    assert "美食" in result.preferences
    assert "历史" in result.preferences


def test_parse_does_not_invent_missing_fields() -> None:
    result = parse_requirement("想去成都玩")
    assert result.destination_city == "成都"
    assert result.origin_city is None
    assert result.total_budget is None
    assert result.days is None


# --- 缺失字段与反问 ---------------------------------------------------------


def test_missing_fields_lists_blocking_and_optional() -> None:
    missing = missing_fields(draft(total_budget=None, people=None))
    assert "total_budget" in missing
    assert "people" in missing
    assert "days" not in missing


def test_questions_never_exceed_limit() -> None:
    state = collect("想去成都玩", CollectionState())
    assert state.status == "need_input"
    assert 1 <= len(state.questions) <= MAX_QUESTIONS_PER_ROUND


def test_collect_returns_ready_when_complete() -> None:
    state = collect(FULL_TEXT, CollectionState())
    assert state.status == "ready"
    assert state.questions == []
    assert isinstance(state.requirement, TripRequirement)


def test_collect_asks_then_accepts_answer() -> None:
    first = collect("重庆 → 成都 3 天", CollectionState())
    assert first.status == "need_input"
    second = collect("预算 3000，2 人，2 晚", first)
    assert second.status == "ready"
    assert second.requirement is not None
    assert second.requirement.total_budget == 3000.0


def test_rounds_never_exceed_max() -> None:
    state = CollectionState()
    for _ in range(MAX_ROUNDS + 2):
        state = collect("想去成都玩", state)
        assert state.round <= MAX_ROUNDS


def test_blocking_field_never_gets_invented_default() -> None:
    state = CollectionState()
    for _ in range(MAX_ROUNDS + 1):
        state = collect("想去成都玩", state)
    assert state.status == "need_input"
    assert state.requirement is None
    assert "预算" in state.message


def test_optional_fields_get_labelled_assumptions_after_max_rounds() -> None:
    state = CollectionState()
    for _ in range(MAX_ROUNDS + 1):
        state = collect("重庆 → 成都 3 天，预算 3000", state)
    assert state.status == "ready"
    assert state.requirement is not None
    assert state.requirement.people >= 1
    assert state.requirement.nights == 2
    assert any("人数" in a for a in state.assumptions)
    assert any("晚" in a for a in state.assumptions)


def test_missing_start_date_gets_labelled_default() -> None:
    """没说出发日期时给显式默认假设，而不是让跨城交通永远查不到票价。"""
    state = collect(
        FULL_TEXT, CollectionState(), today=lambda: datetime.date(2026, 12, 10)
    )
    assert state.requirement is not None
    assert state.requirement.start_date == datetime.date(2026, 12, 17)
    assert any("出发日期" in a for a in state.assumptions)


def test_provided_start_date_is_never_overridden() -> None:
    state = collect(
        FULL_TEXT + "，2026 年 12 月 20 日出发",
        CollectionState(),
        today=lambda: datetime.date(2026, 12, 10),
    )
    assert state.requirement is not None
    assert state.requirement.start_date == datetime.date(2026, 12, 20)
    assert not any("出发日期" in a for a in state.assumptions)


def test_parse_does_not_invent_start_date() -> None:
    """默认日期只由 collect 补，解析器本身不编日期。"""
    assert parse_requirement(FULL_TEXT).start_date is None


def test_assumptions_include_transport_and_lodging_defaults() -> None:
    state = collect(FULL_TEXT, CollectionState())
    assert any("高铁" in a for a in state.assumptions)
    assert any("市中心" in a for a in state.assumptions)


def test_chitchat_does_not_produce_requirement() -> None:
    state = collect("你好呀，今天天气不错", CollectionState())
    assert state.status == "need_input"
    assert state.requirement is None


def test_requirement_keeps_dietary_restrictions_out_of_parse() -> None:
    result = parse_requirement("重庆 → 成都 3 天 2 晚，预算 3000，2 人，花生过敏")
    assert result.dietary_restrictions == []


def test_draft_rejects_non_positive_values() -> None:
    with pytest.raises(ValueError):
        RequirementDraft.model_validate({"days": 0, "people": 2})


# --- 需求模型约束 ---


def test_requirement_rejects_zero_budget() -> None:
    with pytest.raises(ValidationError):
        TripRequirement(
            origin_city="重庆",
            destination_city="成都",
            days=3,
            nights=2,
            people=2,
            total_budget=0,
        )


def test_requirement_rejects_zero_travelers() -> None:
    with pytest.raises(ValidationError):
        TripRequirement(
            origin_city="重庆",
            destination_city="成都",
            days=3,
            nights=2,
            people=0,
            total_budget=3000,
        )


def test_requirement_keeps_new_preference_fields_optional() -> None:
    requirement = TripRequirement(
        origin_city="重庆",
        destination_city="成都",
        days=3,
        nights=2,
        people=2,
        total_budget=3000,
    )
    assert requirement.traveler_type == "solo"
    assert requirement.transport_pref is None
    assert requirement.lodging_pref is None
    assert requirement.lodging_cap_per_night is None
    assert requirement.dining_cap_per_person_per_day is None


def test_zero_budget_in_text_is_not_treated_as_provided() -> None:
    """预算 0 不是可用预算，按未提供处理，回到反问而不是生成 0 元行程。"""
    result = parse_requirement("重庆 → 成都 3 天 2 晚，预算 0，2 人")
    assert result.total_budget is None


def test_nights_exceeding_days_is_not_accepted() -> None:
    """9 天 10 晚自相矛盾：不静默接受，晚数回到待确认。"""
    result = parse_requirement("重庆 → 成都 9 天 10 晚，预算 3000，2 人")
    assert result.days == 9
    assert result.nights is None
    assert "nights" in missing_fields(result)


def test_contradictory_nights_is_explained_not_just_asked() -> None:
    """反问必须指出矛盾本身，不能只问「住几晚？」让用户不知道自己错在哪。"""
    state = collect("重庆 → 成都 9 天 10 晚，预算 3000，2 人", CollectionState())
    assert state.status == "need_input"
    text = " ".join(state.questions) + state.message
    assert "10" in text and "9" in text
    assert "晚" in text


def test_contradiction_clears_once_user_answers_nights() -> None:
    """用户补上合法晚数后，矛盾说明不应再出现在反问里。"""
    first = collect("重庆 → 成都 9 天 10 晚，预算 3000，2 人", CollectionState())
    second = collect("住 9 晚", first)
    assert second.status == "ready"
    assert second.requirement is not None
    assert second.requirement.nights == 9


# --- LLM 补非数字受控字段 ---------------------------------------------------


def test_llm_fills_traveler_type() -> None:
    llm = FakeLlm({"traveler_type": "family_elder"})
    state = collect(FULL_TEXT + "，带父母出行", CollectionState(), llm=llm)
    assert state.requirement is not None
    assert state.requirement.traveler_type == "family_elder"


def test_llm_fills_transport_pref() -> None:
    llm = FakeLlm({"transport_pref": "flight"})
    state = collect(FULL_TEXT + "，想坐飞机", CollectionState(), llm=llm)
    assert state.requirement is not None
    assert state.requirement.transport_pref == "flight"


def test_llm_fills_lodging_pref() -> None:
    llm = FakeLlm({"lodging_pref": "春熙路附近"})
    state = collect(FULL_TEXT, CollectionState(), llm=llm)
    assert state.requirement is not None
    assert state.requirement.lodging_pref == "春熙路附近"


def test_llm_adds_semantic_preference_tag() -> None:
    """子串匹配命中不了的语义（拍照好看 → 摄影）由 LLM 补。"""
    llm = FakeLlm({"preferences": ["摄影"]})
    state = collect(FULL_TEXT + "，想去拍照好看的地方", CollectionState(), llm=llm)
    assert state.requirement is not None
    assert "摄影" in state.requirement.preferences
    assert "美食" in state.requirement.preferences


def test_llm_never_overrides_numbers() -> None:
    """红线：数字只来自用户原话，LLM 给的数字一律丢弃。"""
    llm = FakeLlm({"days": 99, "nights": 99, "people": 99, "total_budget": 1.0})
    state = collect(FULL_TEXT, CollectionState(), llm=llm)
    assert state.requirement is not None
    assert state.requirement.days == 3
    assert state.requirement.nights == 2
    assert state.requirement.people == 2
    assert state.requirement.total_budget == 3000.0


def test_llm_unknown_enum_value_is_rejected() -> None:
    llm = FakeLlm({"traveler_type": "alien", "transport_pref": "teleport"})
    state = collect(FULL_TEXT, CollectionState(), llm=llm)
    assert state.requirement is not None
    assert state.requirement.traveler_type == "solo"
    assert state.requirement.transport_pref is None


def test_llm_unknown_preference_tag_is_dropped() -> None:
    llm = FakeLlm({"preferences": ["带父母", "短途", "预算有限"]})
    state = collect(FULL_TEXT, CollectionState(), llm=llm)
    assert state.requirement is not None
    assert state.requirement.preferences == ["美食"]


def test_llm_overlong_lodging_pref_is_rejected() -> None:
    llm = FakeLlm({"lodging_pref": "春" * 200})
    state = collect(FULL_TEXT, CollectionState(), llm=llm)
    assert state.requirement is not None
    assert state.requirement.lodging_pref is None


def test_llm_failure_falls_back_to_rules() -> None:
    llm = FakeLlm(error=RuntimeError("网络不可达"))
    state = collect(FULL_TEXT, CollectionState(), llm=llm)
    assert state.status == "ready"
    assert state.requirement is not None
    assert state.requirement.traveler_type == "solo"
    assert any("LLM" in n for n in state.notes)


def test_llm_empty_result_falls_back_to_rules() -> None:
    state = collect(FULL_TEXT, CollectionState(), llm=FakeLlm(payload=None))
    assert state.requirement is not None
    assert state.requirement.traveler_type == "solo"
    assert any("LLM" in n for n in state.notes)


def test_without_llm_nothing_changes() -> None:
    state = collect(FULL_TEXT, CollectionState())
    assert state.requirement is not None
    assert state.requirement.traveler_type == "solo"
    assert state.requirement.transport_pref is None
    assert state.notes == []


def test_llm_is_not_called_while_still_asking() -> None:
    """反问阶段不调 LLM：信息没齐时调了也用不上，白烧配额。"""
    llm = FakeLlm({"traveler_type": "family_elder"})
    state = collect("想去成都玩", CollectionState(), llm=llm)
    assert state.status == "need_input"
    assert llm.calls == []


def test_llm_is_called_once_when_ready() -> None:
    llm = FakeLlm({})
    collect(FULL_TEXT, CollectionState(), llm=llm)
    assert len(llm.calls) == 1


# --- 过敏/忌口不外发 ---------------------------------------------------------


def test_strip_dietary_clauses_removes_allergy_clause() -> None:
    assert strip_dietary_clauses("重庆到成都3天2晚，预算3000，2人，花生过敏") == (
        "重庆到成都3天2晚，预算3000，2人"
    )


def test_strip_dietary_clauses_keeps_text_without_dietary_words() -> None:
    assert strip_dietary_clauses("重庆到成都3天2晚") == "重庆到成都3天2晚"


def test_prompt_never_contains_dietary_restrictions() -> None:
    """红线：过敏/忌口只做本地规则过滤，不进 LLM prompt。"""
    llm = FakeLlm({})
    base = CollectionState(draft=RequirementDraft(dietary_restrictions=["花生"]))
    collect(FULL_TEXT + "，花生过敏", base, llm=llm)
    system, user = llm.calls[0]
    assert "花生" not in system
    assert "花生" not in user
    assert "过敏" not in user


def test_prompt_lists_allowed_preference_tags() -> None:
    """模型必须知道受控标签表，否则只会自由发挥出一堆无效标签。"""
    llm = FakeLlm({})
    collect(FULL_TEXT, CollectionState(), llm=llm)
    system, _ = llm.calls[0]
    assert "摄影" in system
    assert "美食" in system
