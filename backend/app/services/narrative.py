from __future__ import annotations

import re
from typing import Any

from app.models.itinerary import Itinerary

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")

FALLBACK_REASON = "行程说明生成失败（LLM 不可用或结果不可用），行程单以结构化数据为准"
REJECT_REASON = "行程说明含未在行程数据中出现的数字，已丢弃；行程单以结构化数据为准"


def _numbers(text: str) -> set[float]:
    """数字按数值归一，避免「9:30」与「09:30」、「275」与「275.0」被当成不同数字。"""
    values: set[float] = set()
    for token in _NUMBER_RE.findall(text):
        try:
            values.add(float(token))
        except ValueError:
            continue
    return values


def _facts(itinerary: Itinerary) -> str:
    requirement = itinerary.requirement
    lines = [
        f"出发地 {requirement.origin_city}，目的地 {requirement.destination_city}，"
        f"{requirement.days} 天 {requirement.nights} 晚，{requirement.people} 人"
    ]
    for day in itinerary.days:
        head = f"第 {day.day_index} 天"
        if day.date is not None:
            head += f"（{day.date.isoformat()}）"
        lines.append(head)
        if not day.stops:
            lines.append("  当天没有排入景点")
        for stop in day.stops:
            lines.append(f"  {stop.start.strftime('%H:%M')}-{stop.end.strftime('%H:%M')} {stop.name}")
    if itinerary.budget is not None:
        for item in itinerary.budget.items:
            lines.append(f"预算 {item.label}：{item.amount} 元（来源 {item.source}）")
        lines.append(f"预算合计 {itinerary.budget.total} 元，上限 {itinerary.budget.cap} 元")
    return "\n".join(lines)


def _system_prompt() -> str:
    return (
        '你是行程说明撰写者。只输出一个 JSON 对象：{"narrative": "说明文字"}。\n'
        "只能根据给定事实写，不要出现任何未在事实里出现的数字、价格、时间或地点。\n"
        "不要编造门票价格、开放时间、交通票价。写 2-4 句，说明为什么这么排。"
    )


def write_narrative(
    itinerary: Itinerary, llm: Any | None
) -> tuple[str | None, str | None]:
    """写一段行程说明。返回 (说明, 降级原因)；两者不会同时非空。

    数字校验只能拦住「事实里没有的数值」，拦不住换了说法的编造，
    所以说明文案里仍须写明「以行程单数据为准」。
    """
    if llm is None:
        return None, None

    facts = _facts(itinerary)
    try:
        payload = llm.complete_json(_system_prompt(), f"行程事实：\n{facts}")
    except Exception:
        return None, FALLBACK_REASON

    if not isinstance(payload, dict):
        return None, FALLBACK_REASON
    text = payload.get("narrative")
    if not isinstance(text, str) or not text.strip():
        return None, FALLBACK_REASON

    text = text.strip()
    if not _numbers(text) <= _numbers(facts):
        return None, REJECT_REASON
    return text, None
