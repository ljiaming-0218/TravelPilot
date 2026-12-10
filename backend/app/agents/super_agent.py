from __future__ import annotations

import datetime
import re
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from app.models.requirement import TripRequirement

MAX_ROUNDS = 3
MAX_QUESTIONS_PER_ROUND = 3
DEFAULT_START_OFFSET_DAYS = 7

BLOCKING_FIELDS = ("origin_city", "destination_city", "total_budget")
OPTIONAL_FIELDS = ("days", "nights", "people")

TRAVELER_TYPES = ("solo", "couple", "friends", "family_elder", "family_child")
TRANSPORT_PREFS = ("train", "flight")
MAX_LODGING_PREF_LENGTH = 40

# 过敏/忌口只做本地规则过滤，不进 LLM prompt、不外发：相关分句在送模型前整段剥掉。
DIETARY_KEYWORDS = ("过敏", "忌口", "不能吃", "不吃", "忌食", "戒口", "不耐受")

PREFERENCE_TAGS = (
    "美食",
    "历史",
    "自然",
    "购物",
    "亲子",
    "摄影",
    "夜游",
    "夜生活",
    "艺术",
    "展览",
    "古建筑",
    "道教文化",
    "佛教文化",
    "三国文化",
    "茶馆文化",
    "工业遗址",
    "民谣文化",
    "城市地标",
    "市井烟火",
    "非遗",
    "竹文化",
    "诗歌文化",
)

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

_CITY_RE = re.compile(r"([\u4e00-\u9fa5]{2,5}?)(?:市)?\s*(?:→|->|—>|到|去|至|飞)\s*([\u4e00-\u9fa5]{2,5}?)(?:市)?(?=[，,。\s\d]|$)")
_DEST_ONLY_RE = re.compile(r"(?:想去|去|到|至)\s*([\u4e00-\u9fa5]{2,5}?)(?:市)?(?=玩|逛|旅游|旅行|[，,。\s\d]|$)")
_DAYS_RE = re.compile(r"(\d+|[零一二两三四五六七八九十]+)\s*(?:天|日游|日)")
_NIGHTS_RE = re.compile(r"(\d+|[零一二两三四五六七八九十]+)\s*晚")
_PEOPLE_RE = re.compile(r"(\d+|[零一二两三四五六七八九十]+)\s*(?:个?人|位)")
_BUDGET_RE = re.compile(r"(?:预算|总预算|人均|花)\s*(?:约|大概|左右)?\s*(\d+(?:\.\d+)?|[零一二两三四五六七八九十百千]+)\s*(?:元|块)?")
_DATE_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")


class RequirementDraft(BaseModel):
    origin_city: str | None = None
    destination_city: str | None = None
    days: int | None = Field(default=None, ge=1)
    nights: int | None = Field(default=None, ge=0)
    people: int | None = Field(default=None, ge=1)
    total_budget: float | None = Field(default=None, gt=0)
    start_date: datetime.date | None = None
    preferences: list[str] = Field(default_factory=list)
    dietary_restrictions: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    traveler_type: str = "solo"
    transport_pref: str | None = None
    lodging_pref: str | None = None


class CollectionState(BaseModel):
    draft: RequirementDraft = Field(default_factory=RequirementDraft)
    round: int = Field(default=0, ge=0, le=MAX_ROUNDS)
    status: Literal["need_input", "ready"] = "need_input"
    questions: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    message: str = ""
    requirement: TripRequirement | None = None


def _cn_to_int(text: str) -> int | None:
    if text.isdigit():
        return int(text)
    total = 0
    current = 0
    for char in text:
        if char in _CN_DIGITS:
            current = _CN_DIGITS[char]
        elif char == "十":
            total += (current or 1) * 10
            current = 0
        elif char == "百":
            total += (current or 1) * 100
            current = 0
        elif char == "千":
            total += (current or 1) * 1000
            current = 0
        else:
            return None
    return total + current


def _match_int(pattern: re.Pattern[str], text: str) -> int | None:
    match = pattern.search(text)
    if not match:
        return None
    return _cn_to_int(match.group(1))


def parse_requirement(text: str, base: RequirementDraft | None = None) -> RequirementDraft:
    """规则解析用户原话。只提取用户自己说的数字，不推断、不补默认值。"""
    draft = base.model_copy(deep=True) if base else RequirementDraft()
    draft.conflicts = [c for c in draft.conflicts if not c.startswith("晚数")]

    city_match = _CITY_RE.search(text)
    if city_match:
        draft.origin_city = city_match.group(1)
        draft.destination_city = city_match.group(2)
    else:
        dest_match = _DEST_ONLY_RE.search(text)
        if dest_match:
            draft.destination_city = dest_match.group(1)

    days = _match_int(_DAYS_RE, text)
    if days is not None and days >= 1:
        draft.days = days

    nights = _match_int(_NIGHTS_RE, text)
    if nights is not None and nights >= 0:
        # 晚数不能多于天数：「9 天 10 晚」自相矛盾，按待确认处理并记录矛盾，
        # 不静默接受，也不只问「住几晚？」而不说哪里错了
        if draft.days is None or nights <= draft.days:
            draft.nights = nights
        else:
            draft.conflicts.append(
                f"晚数不能多于天数：你说的是 {draft.days} 天 {nights} 晚，请确认住几晚"
            )

    people = _match_int(_PEOPLE_RE, text)
    if people is not None and people >= 1:
        draft.people = people

    budget_match = _BUDGET_RE.search(text)
    if budget_match:
        amount = _cn_to_int(budget_match.group(1))
        if amount is None:
            try:
                amount = float(budget_match.group(1))
            except ValueError:
                amount = None
        if amount is not None and amount > 0:
            draft.total_budget = float(amount)

    date_match = _DATE_RE.search(text)
    if date_match:
        try:
            draft.start_date = datetime.date(
                int(date_match.group(1)), int(date_match.group(2)), int(date_match.group(3))
            )
        except ValueError:
            pass

    found = [tag for tag in PREFERENCE_TAGS if tag in text]
    for tag in found:
        if tag not in draft.preferences:
            draft.preferences.append(tag)

    return draft


def missing_fields(draft: RequirementDraft) -> list[str]:
    missing: list[str] = []
    for name in BLOCKING_FIELDS + OPTIONAL_FIELDS:
        if getattr(draft, name) is None:
            missing.append(name)
    return missing


_QUESTION_TEXT = {
    "origin_city": "从哪座城市出发？",
    "destination_city": "想去哪个城市？",
    "total_budget": "总预算是多少元？",
    "days": "玩几天？",
    "nights": "住几晚？",
    "people": "几个人出行？",
}


def _questions_for(missing: list[str], conflicts: list[str]) -> list[str]:
    ordered = [name for name in BLOCKING_FIELDS if name in missing]
    ordered += [name for name in OPTIONAL_FIELDS if name in missing]
    questions = [_QUESTION_TEXT[name] for name in ordered[:MAX_QUESTIONS_PER_ROUND]]
    return (list(conflicts) + questions)[:MAX_QUESTIONS_PER_ROUND]


def _default_assumptions() -> list[str]:
    return [
        "跨城交通默认高铁优先",
        "住宿默认住市中心连锁酒店",
    ]


def _resolve_start_date(
    draft: RequirementDraft, assumptions: list[str], today: Callable[[], datetime.date]
) -> tuple[datetime.date, list[str]]:
    """日期缺失时给显式标注的默认出发日，否则跨城交通永远查不到票价。"""
    if draft.start_date is not None:
        return draft.start_date, assumptions
    default = today() + datetime.timedelta(days=DEFAULT_START_OFFSET_DAYS)
    return default, assumptions + [
        f"出发日期未指定，按 {default.isoformat()} 计算（默认今天起 {DEFAULT_START_OFFSET_DAYS} 天后出发）"
    ]


def strip_dietary_clauses(text: str) -> str:
    """把含过敏/忌口关键词的分句整段剥掉，剩下的才允许进 LLM prompt。"""
    clauses = re.split(r"[，,。；;\n]", text)
    return "，".join(c for c in clauses if not any(k in c for k in DIETARY_KEYWORDS))


def _llm_system_prompt() -> str:
    return (
        "你是旅行需求解析器。只输出一个 JSON 对象，不要解释。\n"
        f"traveler_type 只能取：{'、'.join(TRAVELER_TYPES)}\n"
        f"transport_pref 只能取：{'、'.join(TRANSPORT_PREFS)}，判断不了给 null\n"
        "lodging_pref 是住宿区域名（如「春熙路附近」），判断不了给 null\n"
        f"preferences 是数组，元素只能从这些标签里选：{'、'.join(PREFERENCE_TAGS)}\n"
        "不要输出天数、人数、预算、日期等任何数字字段。"
    )


def _apply_llm(draft: RequirementDraft, payload: dict) -> None:
    """只接受受控枚举与受控标签，其余一律丢弃。数字字段完全不碰。"""
    if payload.get("traveler_type") in TRAVELER_TYPES:
        draft.traveler_type = payload["traveler_type"]
    if payload.get("transport_pref") in TRANSPORT_PREFS:
        draft.transport_pref = payload["transport_pref"]
    lodging = payload.get("lodging_pref")
    if isinstance(lodging, str) and 0 < len(lodging.strip()) <= MAX_LODGING_PREF_LENGTH:
        draft.lodging_pref = lodging.strip()
    tags = payload.get("preferences")
    if isinstance(tags, list):
        for tag in tags:
            if isinstance(tag, str) and tag in PREFERENCE_TAGS and tag not in draft.preferences:
                draft.preferences.append(tag)


def _enrich(
    draft: RequirementDraft, text: str, llm: Any | None, notes: list[str]
) -> list[str]:
    """LLM 只补规则吃不准的非数字字段。拿不到就回落规则，不编造。"""
    if llm is None:
        return notes
    try:
        payload = llm.complete_json(_llm_system_prompt(), f"用户原话：{strip_dietary_clauses(text)}")
    except Exception:
        payload = None
    if not isinstance(payload, dict):
        return notes + ["LLM 不可用，按规则解析；出行人群、交通与住宿偏好未识别"]
    _apply_llm(draft, payload)
    return notes


def _build_requirement(
    resolved: RequirementDraft, start_date: datetime.date
) -> TripRequirement:
    return TripRequirement(
        origin_city=resolved.origin_city,
        destination_city=resolved.destination_city,
        days=resolved.days,
        nights=resolved.nights,
        people=resolved.people,
        total_budget=resolved.total_budget,
        start_date=start_date,
        preferences=resolved.preferences,
        dietary_restrictions=resolved.dietary_restrictions,
        traveler_type=resolved.traveler_type,
        transport_pref=resolved.transport_pref,
        lodging_pref=resolved.lodging_pref,
    )


def _finalize(
    draft: RequirementDraft,
    assumptions: list[str],
    today: Callable[[], datetime.date],
    text: str = "",
    llm: Any | None = None,
    notes: list[str] | None = None,
) -> CollectionState:
    blocking_missing = [name for name in BLOCKING_FIELDS if getattr(draft, name) is None]
    if blocking_missing:
        labels = "、".join(_QUESTION_TEXT[name].rstrip("？") for name in blocking_missing)
        conflict_note = f"另有矛盾待确认：{'；'.join(draft.conflicts)}。" if draft.conflicts else ""
        return CollectionState(
            draft=draft,
            round=MAX_ROUNDS,
            status="need_input",
            questions=list(draft.conflicts),
            assumptions=assumptions,
            notes=list(notes or []),
            message=(
                f"{conflict_note}已反问 {MAX_ROUNDS} 轮，仍缺少必要信息（{labels}），"
                "无法生成行程；这些字段没有默认值，不做猜测。"
            ),
        )

    resolved = draft.model_copy(deep=True)
    if resolved.days is None:
        resolved.days = 3
        assumptions = assumptions + ["天数未指定，按 3 天计算"]
    if resolved.nights is None:
        resolved.nights = max(resolved.days - 1, 0)
        assumptions = assumptions + [f"晚数未指定，按 {resolved.nights} 晚计算"]
    if resolved.people is None:
        resolved.people = 2
        assumptions = assumptions + ["人数未指定，按 2 人计算"]
    start_date, assumptions = _resolve_start_date(resolved, assumptions, today)
    notes = _enrich(resolved, text, llm, list(notes or []))

    return CollectionState(
        draft=resolved,
        round=MAX_ROUNDS,
        status="ready",
        assumptions=assumptions,
        notes=notes,
        requirement=_build_requirement(resolved, start_date),
    )


def collect(
    text: str,
    state: CollectionState,
    today: Callable[[], datetime.date] | None = None,
    llm: Any | None = None,
) -> CollectionState:
    """需求收集状态机：反问不超过 MAX_ROUNDS 轮，不做闲聊。"""
    reference = today or datetime.date.today
    draft = parse_requirement(text, state.draft)
    assumptions = list(state.assumptions) or _default_assumptions()

    missing = missing_fields(draft)
    if not missing:
        resolved = draft.model_copy(deep=True)
        if resolved.nights is None:
            resolved.nights = max(resolved.days - 1, 0)
        start_date, assumptions = _resolve_start_date(resolved, assumptions, reference)
        notes = _enrich(resolved, text, llm, list(state.notes))
        return CollectionState(
            draft=resolved,
            round=state.round,
            status="ready",
            assumptions=assumptions,
            notes=notes,
            requirement=_build_requirement(resolved, start_date),
        )

    next_round = state.round + 1
    if next_round >= MAX_ROUNDS:
        return _finalize(draft, assumptions, reference, text=text, llm=llm, notes=state.notes)

    return CollectionState(
        draft=draft,
        round=next_round,
        status="need_input",
        questions=_questions_for(missing, draft.conflicts),
        assumptions=assumptions,
        message=f"还差 {len(missing)} 项信息",
    )
