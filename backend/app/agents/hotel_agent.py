from __future__ import annotations

import datetime
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

from pydantic import BaseModel, Field, field_validator

from app.models.budget import BudgetItem

SNAPSHOT_PATH = Path(__file__).resolve().parents[2] / "data" / "snapshot" / "hotel_leads.json"

MAX_LEADS = 5


class HotelLead(BaseModel):
    """酒店线索。只有名字、区域、来源、摘要——**没有价格字段**。

    Tavily 只做线索不做价格：模型里根本不存在价格字段，所以不可能把搜索摘要里的
    数字当报价展示。价格一律走城市经验区间，并在预算表里标注不是报价。
    """

    model_config = {"extra": "forbid"}

    name: str = Field(min_length=1)
    area: str
    source_url: str = Field(min_length=1)
    snippet: str = ""

    @field_validator("name")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("酒店名不能为空白")
        return value.strip()

    @field_validator("source_url")
    @classmethod
    def _https_only(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("来源必须是 https 链接")
        return value


@dataclass(frozen=True)
class SearchLink:
    label: str
    url: str


@dataclass
class HotelPlan:
    item: BudgetItem | None = None
    leads: list[HotelLead] = field(default_factory=list)
    search_links: list[SearchLink] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class HotelProvider(Protocol):
    def search(self, query: str) -> list[HotelLead]: ...


class StaticHotelProvider:
    """读本地快照。开发期与断网演示用，不消耗 Tavily 额度。"""

    def __init__(self, leads: dict[str, list[HotelLead]]) -> None:
        self.leads = leads

    @classmethod
    def from_json(cls, path: Path | str = SNAPSHOT_PATH) -> StaticHotelProvider:
        target = Path(path)
        if not target.exists():
            return cls({})
        raw = json.loads(target.read_text(encoding="utf-8"))
        leads = {
            key: [HotelLead.model_validate(item) for item in items]
            for key, items in raw.get("cities", {}).items()
        }
        return cls(leads)

    def search(self, query: str) -> list[HotelLead]:
        for key, items in self.leads.items():
            if key in query:
                return list(items)
        return []


def build_query(
    city: str,
    area: str | None,
    lodging_pref: str | None,
    budget: float | None,
    dietary_restrictions: list[str],
    preferences: list[str],
) -> str:
    """拼搜索关键词。预算、偏好、过敏/忌口一律不外发给 Tavily。

    只有城市、区域、住宿类型会离开本机——外发字段清单见 AGENTS.md 第 7 节。
    """
    parts = [city]
    if area:
        parts.append(area)
    parts.append("酒店")
    if lodging_pref:
        parts.append(lodging_pref)
    return " ".join(parts)


def search_links(
    city: str, area: str | None, check_in: datetime.date, nights: int
) -> list[SearchLink]:
    """只给真实预订搜索页链接，人工确认后用户自己下单。

    链接是入口，不是报价——label 里不出现任何数字，避免被当成页面上显示的价格。
    """
    keyword = f"{city} {area} 酒店" if area else f"{city} 酒店"
    check_out = check_in + datetime.timedelta(days=nights)
    encoded = quote(keyword)
    date_range = f"checkin={check_in.isoformat()}&checkout={check_out.isoformat()}"
    return [
        SearchLink(
            label="携程酒店搜索页（下单入口）",
            url=f"https://hotels.ctrip.com/hotels/list?countryId=1&keyword={encoded}&{date_range}",
        ),
        SearchLink(
            label="飞猪酒店搜索页（下单入口）",
            url=f"https://www.fliggy.com/hotel/search?keyword={encoded}&{date_range}",
        ),
    ]


def lodging_item(
    city: str,
    nights: int,
    people: int,
    ranges: dict[str, dict],
    leads: list[HotelLead],
) -> BudgetItem:
    """住宿分项。没有真实报价时走城市经验区间中位数，并明确标注不是报价。"""
    city_key = next(
        (key for key, value in ranges.items() if value.get("display_name") == city or key == city),
        None,
    )
    spec = ranges.get(city_key, {}).get("lodging") if city_key else None
    if spec is None:
        return BudgetItem(
            category="lodging",
            label="住宿（未获取）",
            amount=0.0,
            source="unpriced",
            note="该城市无住宿经验区间，需工具结果；当前按 0 计入并标记未获取",
        )

    amount = round(spec["median"] * nights, 2)
    source_note = ranges[city_key].get("source", "经验区间，未核实")
    note = (
        f"{source_note}；区间 {spec['min']}-{spec['max']}，取中位数 {spec['median']} 元/晚。"
        "这不是酒店报价，实际价格以预订页为准"
    )
    if leads:
        note += f"；已找到 {len(leads)} 条酒店线索供筛选"
    return BudgetItem(
        category="lodging",
        label=f"住宿（{spec.get('scope', '默认')}）",
        amount=amount,
        source="city_median",
        note=note,
    )


def plan_hotels(
    city: str,
    area: str | None,
    check_in: datetime.date | None,
    nights: int,
    people: int,
    leads: list[HotelLead],
    ranges: dict[str, dict],
) -> HotelPlan:
    plan = HotelPlan()
    plan.leads = list(leads)[:MAX_LEADS]
    plan.item = lodging_item(city=city, nights=nights, people=people, ranges=ranges, leads=plan.leads)
    if check_in is not None:
        plan.search_links = search_links(city, area, check_in, nights)
    else:
        plan.notes.append("未提供入住日期，预订搜索链接无法带日期；请自行在搜索页选择日期")
    if not plan.leads:
        plan.notes.append("未搜到酒店线索；预算表仍按城市经验区间中位数计，不是报价")
    return plan
