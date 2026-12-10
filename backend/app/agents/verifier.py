from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, time
from typing import Literal

from pydantic import BaseModel, Field

from app.models.budget import BudgetSummary
from app.models.itinerary import DayPlan, Itinerary
from app.models.poi import UNVERIFIED, OpeningRule, Poi

IssueCode = Literal[
    "time_overlap",
    "budget_exceeded",
    "budget_missing",
    "opening_hours",
    "poi_closed",
    "poi_unknown",
    "unverified_hours",
    "ambiguous_hours",
    "missing_date",
]
Severity = Literal["error", "warning"]

WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
WEEKDAY_NAMES = "一二三四五六日"

_SEGMENT_SPLIT_RE = re.compile(r"[；;。]")
_RANGE_RE = re.compile(r"(\d{1,2}):(\d{2})\s*[-–—~至]\s*(\d{1,2}):(\d{2})")
_LAST_ENTRY_RE = re.compile(r"(\d{1,2}):(\d{2})\s*(?:起)?\s*停止(?:售票|售当日票|入馆|入场|检票|入园)")
_CLOSED_RE = re.compile(r"周([一二三四五六日天])\s*闭(?:馆|园|展)")
_OPEN_RANGE_RE = re.compile(r"周([一二三四五六日天])\s*(?:至|到|[-–—])\s*周([一二三四五六日天])\s*开放")
_WEEKDAY_RANGE_RE = re.compile(r"周([一二三四五六日天])\s*(?:至|到|[-–—])\s*周([一二三四五六日天])")
_WEEKDAY_RE = re.compile(r"周([一二三四五六日天])")


class Issue(BaseModel):
    code: IssueCode
    severity: Severity
    message: str
    day_index: int | None = None
    poi_id: str | None = None


class VerificationReport(BaseModel):
    issues: list[Issue] = Field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def passed(self) -> bool:
        return not self.errors


class OpeningSpec(BaseModel):
    raw: str
    default_window: tuple[time, time] | None = None
    weekday_windows: dict[int, tuple[time, time]] = Field(default_factory=dict)
    default_last_entry: time | None = None
    weekday_last_entry: dict[int, time] = Field(default_factory=dict)
    closed_weekdays: set[int] = Field(default_factory=set)
    ambiguous: bool = False

    def window_for(self, weekday: int | None) -> tuple[time, time] | None:
        if weekday is not None and weekday in self.weekday_windows:
            return self.weekday_windows[weekday]
        if weekday is None and self.default_window is None and self.weekday_windows:
            return self._common_window()
        return self.default_window

    def _common_window(self) -> tuple[time, time] | None:
        """没有日期时取各开放日窗口的交集：这段时间必然开放，不是猜测。"""
        starts = [w[0] for w in self.weekday_windows.values()]
        ends = [w[1] for w in self.weekday_windows.values()]
        latest_start, earliest_end = max(starts), min(ends)
        return (latest_start, earliest_end) if latest_start < earliest_end else None

    def last_entry_for(self, weekday: int | None) -> time | None:
        if weekday is not None and weekday in self.weekday_last_entry:
            return self.weekday_last_entry[weekday]
        if weekday is None and self.default_last_entry is None and self.weekday_last_entry:
            return min(self.weekday_last_entry.values())
        return self.default_last_entry


class ResolvedWindow(BaseModel):
    open: time
    close: time
    last_entry: time | None = None
    note: str = ""


def resolve_opening_rule(
    rules: Sequence[OpeningRule], day: date | None
) -> ResolvedWindow | None:
    """按出行日期从官网原文拆出的规则里选唯一窗口；选不中就不猜。"""
    if not rules or day is None:
        return None
    matched = [
        rule
        for rule in rules
        if (rule.months is None or day.month in rule.months)
        and (rule.weekdays is None or day.weekday() in rule.weekdays)
    ]
    if not matched:
        return None
    if len({(r.open, r.close, r.last_entry) for r in matched}) != 1:
        return None
    rule = matched[0]
    return ResolvedWindow(
        open=rule.open, close=rule.close, last_entry=rule.last_entry, note=rule.note
    )


def _parse_time(hour: str, minute: str) -> time | None:
    h, m = int(hour), int(minute)
    if h == 24 and m == 0:
        return time(23, 59)
    if h > 23 or m > 59:
        return None
    return time(h, m)


def _span_days(start: int, end: int) -> set[int]:
    days: set[int] = set()
    index = start
    while True:
        days.add(index)
        if index == end:
            return days
        index = (index + 1) % 7


def _expand_weekdays(segment: str) -> set[int]:
    days: set[int] = set()
    for match in _WEEKDAY_RANGE_RE.finditer(segment):
        days |= _span_days(WEEKDAYS[match.group(1)], WEEKDAYS[match.group(2)])
    for match in _WEEKDAY_RE.finditer(segment):
        days.add(WEEKDAYS[match.group(1)])
    return days


def parse_opening_hours(text: str) -> OpeningSpec | None:
    """把官网开放时间原文解析成可校验的窗口。

    解析不出唯一窗口时返回 None 或 ambiguous=True，由调用方降级为告警，绝不猜一个时间。
    """
    if not text or UNVERIFIED in text:
        return None

    normalized = text.replace("：", ":").replace("－", "-")
    closed: set[int] = set()
    default_window: tuple[time, time] | None = None
    default_last_entry: time | None = None
    weekday_windows: dict[int, tuple[time, time]] = {}
    weekday_last_entry: dict[int, time] = {}
    ambiguous = False

    for segment in _SEGMENT_SPLIT_RE.split(normalized):
        if not segment.strip():
            continue

        for match in _CLOSED_RE.finditer(segment):
            closed.add(WEEKDAYS[match.group(1)])
        for match in _OPEN_RANGE_RE.finditer(segment):
            open_days = _span_days(WEEKDAYS[match.group(1)], WEEKDAYS[match.group(2)])
            closed |= set(range(7)) - open_days

        range_match = _RANGE_RE.search(segment)
        if not range_match:
            continue
        open_time = _parse_time(range_match.group(1), range_match.group(2))
        close_time = _parse_time(range_match.group(3), range_match.group(4))
        if open_time is None or close_time is None:
            return None
        window = (open_time, close_time)

        last_match = _LAST_ENTRY_RE.search(segment)
        last_entry = _parse_time(last_match.group(1), last_match.group(2)) if last_match else None

        days = _expand_weekdays(segment)
        if days:
            for day in days:
                if day in weekday_windows and weekday_windows[day] != window:
                    ambiguous = True
                weekday_windows[day] = window
                if last_entry is not None:
                    if day in weekday_last_entry and weekday_last_entry[day] != last_entry:
                        ambiguous = True
                    weekday_last_entry[day] = last_entry
        else:
            if default_window is not None and default_window != window:
                ambiguous = True
            default_window = window
            if last_entry is not None:
                if default_last_entry is not None and default_last_entry != last_entry:
                    ambiguous = True
                default_last_entry = last_entry

    if default_window is None and not weekday_windows:
        return None

    return OpeningSpec(
        raw=text,
        default_window=default_window,
        weekday_windows=weekday_windows,
        default_last_entry=default_last_entry,
        weekday_last_entry=weekday_last_entry,
        closed_weekdays=closed,
        ambiguous=ambiguous,
    )


def _fmt(value: time) -> str:
    return value.strftime("%H:%M")


def check_time_overlap(day: DayPlan) -> list[Issue]:
    issues: list[Issue] = []
    for stop in day.stops:
        if stop.end <= stop.start:
            issues.append(
                Issue(
                    code="time_overlap",
                    severity="error",
                    message=f"{stop.name} 时间区间非法：{_fmt(stop.start)}-{_fmt(stop.end)}",
                    day_index=day.day_index,
                    poi_id=stop.poi_id,
                )
            )

    ordered = sorted(day.stops, key=lambda s: s.start)
    for previous, current in zip(ordered, ordered[1:]):
        if previous.end > current.start:
            issues.append(
                Issue(
                    code="time_overlap",
                    severity="error",
                    message=(
                        f"{previous.name}（{_fmt(previous.start)}-{_fmt(previous.end)}）"
                        f"与 {current.name}（{_fmt(current.start)}-{_fmt(current.end)}）时间重叠"
                    ),
                    day_index=day.day_index,
                    poi_id=current.poi_id,
                )
            )
    return issues


def check_budget(summary: BudgetSummary, cap: float) -> list[Issue]:
    if summary.total > cap:
        return [
            Issue(
                code="budget_exceeded",
                severity="error",
                message=f"预算合计 {summary.total} 元超过上限 {cap} 元，超支 {round(summary.total - cap, 2)} 元",
            )
        ]
    return []


def check_opening_hours(day: DayPlan, poi_lookup: dict[str, Poi]) -> list[Issue]:
    issues: list[Issue] = []
    if day.date is None and day.stops:
        issues.append(
            Issue(
                code="missing_date",
                severity="warning",
                message=f"第 {day.day_index} 天没有日期，无法校验闭馆日",
                day_index=day.day_index,
            )
        )

    weekday = day.date.weekday() if day.date else None

    for stop in day.stops:
        if stop.kind != "poi":
            continue
        poi = poi_lookup.get(stop.poi_id)
        if poi is None:
            issues.append(
                Issue(
                    code="poi_unknown",
                    severity="warning",
                    message=f"{stop.name} 不在景点库中，无法校验开放时间",
                    day_index=day.day_index,
                    poi_id=stop.poi_id,
                )
            )
            continue

        if poi.status == "closed":
            issues.append(
                Issue(
                    code="poi_closed",
                    severity="error",
                    message=f"{poi.name} 当前闭馆：{poi.closed_note}",
                    day_index=day.day_index,
                    poi_id=stop.poi_id,
                )
            )
            continue

        if poi.opening_rules:
            resolved = resolve_opening_rule(poi.opening_rules, day.date)
            if resolved is None:
                issues.append(
                    Issue(
                        code="ambiguous_hours",
                        severity="warning",
                        message=f"{poi.name} 出行日期未匹配到唯一开放窗口，无法校验",
                        day_index=day.day_index,
                        poi_id=stop.poi_id,
                    )
                )
                continue
            open_time, close_time = resolved.open, resolved.close
            last_entry = resolved.last_entry
        else:
            spec = parse_opening_hours(poi.opening_hours)
            if spec is None:
                issues.append(
                    Issue(
                        code="unverified_hours",
                        severity="warning",
                        message=f"{poi.name} 开放时间未获取，无法校验",
                        day_index=day.day_index,
                        poi_id=stop.poi_id,
                    )
                )
                continue

            if spec.ambiguous:
                issues.append(
                    Issue(
                        code="ambiguous_hours",
                        severity="warning",
                        message=f"{poi.name} 开放时间存在多时段或季节性差异，无法判定唯一窗口",
                        day_index=day.day_index,
                        poi_id=stop.poi_id,
                    )
                )
                continue

            if weekday is not None and weekday in spec.closed_weekdays:
                issues.append(
                    Issue(
                        code="opening_hours",
                        severity="error",
                        message=f"{poi.name} 当日闭馆（周{WEEKDAY_NAMES[weekday]}）",
                        day_index=day.day_index,
                        poi_id=stop.poi_id,
                    )
                )
                continue

            window = spec.window_for(weekday)
            if window is None:
                issues.append(
                    Issue(
                        code="unverified_hours",
                        severity="warning",
                        message=f"{poi.name} 当日开放时间未获取，无法校验",
                        day_index=day.day_index,
                        poi_id=stop.poi_id,
                    )
                )
                continue

            open_time, close_time = window
            last_entry = spec.last_entry_for(weekday)
        if stop.start < open_time:
            issues.append(
                Issue(
                    code="opening_hours",
                    severity="error",
                    message=f"{poi.name} 早于开放时间 {_fmt(open_time)}（排 {_fmt(stop.start)} 入馆）",
                    day_index=day.day_index,
                    poi_id=stop.poi_id,
                )
            )

        if last_entry is not None and stop.start > last_entry:
            issues.append(
                Issue(
                    code="opening_hours",
                    severity="error",
                    message=f"{poi.name} 晚于停止入馆时间 {_fmt(last_entry)}（排 {_fmt(stop.start)} 入馆）",
                    day_index=day.day_index,
                    poi_id=stop.poi_id,
                )
            )

        if stop.end > close_time:
            issues.append(
                Issue(
                    code="opening_hours",
                    severity="error",
                    message=f"{poi.name} 超出闭馆时间 {_fmt(close_time)}（排到 {_fmt(stop.end)}）",
                    day_index=day.day_index,
                    poi_id=stop.poi_id,
                )
            )

    return issues


def verify(itinerary: Itinerary, poi_lookup: dict[str, Poi]) -> VerificationReport:
    issues: list[Issue] = []
    for day in itinerary.days:
        issues.extend(check_time_overlap(day))
        issues.extend(check_opening_hours(day, poi_lookup))

    if itinerary.budget is None:
        issues.append(
            Issue(
                code="budget_missing",
                severity="warning",
                message="行程没有预算表，无法校验预算",
            )
        )
    else:
        issues.extend(check_budget(itinerary.budget, itinerary.requirement.total_budget))

    return VerificationReport(issues=issues)
