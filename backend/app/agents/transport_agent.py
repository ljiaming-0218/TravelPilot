from __future__ import annotations

import datetime
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import quote

from pydantic import BaseModel, Field, field_validator

from app.models.budget import BudgetItem

TransportMode = Literal["train", "flight"]

SNAPSHOT_PATH = Path(__file__).resolve().parents[2] / "data" / "snapshot" / "transport.json"

# 票价与余票不缓存：超过这个窗口的快照不能当现价用。
PRICE_FRESHNESS = datetime.timedelta(hours=1)

# 默认假设是高铁优先，与 super_agent 的默认假设保持一致。
DEFAULT_PREFERENCE = "train"


class TransportOption(BaseModel):
    """一条跨城交通候选。价格与查询时间必须成对出现，缺一不可。

    没有价格或没有查询时间的候选不能进排序——否则会选出「看起来最便宜」的假选项，
    或者把一小时前的旧价当现价展示。
    """

    model_config = {"extra": "forbid"}

    mode: TransportMode
    code: str
    dep_station: str
    arr_station: str
    depart_time: str
    arrive_time: str
    duration_minutes: int = Field(ge=1)
    seat_class: str
    price: float = Field(gt=0)
    queried_at: datetime.datetime
    source_url: str = Field(min_length=1)
    price_source: Literal["tool", "snapshot"] = "tool"
    quoted_for_date: datetime.date | None = None

    @field_validator("source_url")
    @classmethod
    def _https_only(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("来源必须是 https 链接")
        return value


@dataclass(frozen=True)
class BookingLink:
    label: str
    url: str


@dataclass
class TransportPlan:
    picked: TransportOption | None = None
    item: BudgetItem | None = None
    notes: list[str] = field(default_factory=list)
    links: list[BookingLink] = field(default_factory=list)


class TransportProvider(Protocol):
    def search(
        self, origin: str, destination: str, depart_date: datetime.date
    ) -> list[TransportOption]: ...


class StaticTransportProvider:
    """读本地快照。开发期与断网演示用，不消耗飞常准额度。"""

    def __init__(self, routes: dict[str, list[TransportOption]]) -> None:
        self.routes = routes

    @classmethod
    def from_json(cls, path: Path | str = SNAPSHOT_PATH) -> StaticTransportProvider:
        target = Path(path)
        if not target.exists():
            return cls({})
        raw = json.loads(target.read_text(encoding="utf-8"))
        routes = {
            key: [
                TransportOption.model_validate(item).model_copy(
                    update={"price_source": "snapshot"}
                )
                for item in items
            ]
            for key, items in raw.get("routes", {}).items()
        }
        return cls(routes)

    def search(
        self, origin: str, destination: str, depart_date: datetime.date
    ) -> list[TransportOption]:
        return list(self.routes.get(f"{origin}-{destination}", []))


def _mode_rank(mode: str, preference: str | None) -> int:
    wanted = preference or DEFAULT_PREFERENCE
    if mode == wanted:
        return 0
    return 1


def select_transport(
    options: list[TransportOption], preference: str | None = None
) -> TransportOption | None:
    """纯代码筛选：先按交通方式偏好，再按价格，同价按车次保证可复现。

    不调用 LLM，不估算价格。缺价格的候选在模型层就被拒，进不到这里。
    """
    if not options:
        return None
    return min(
        options,
        key=lambda o: (_mode_rank(o.mode, preference), o.price, o.code),
    )


def drop_stale_prices(
    options: list[TransportOption],
    now: datetime.datetime | None = None,
    with_reasons: bool = False,
) -> list[TransportOption] | tuple[list[TransportOption], list[str]]:
    """票价与余票不缓存：过期的候选直接剔除，并记录原因而不是静默丢弃。

    离线快照价是显式例外：它不参与 1 小时窗口（否则离线演示永远拿不到交通价），
    代价是它进预算表时一律标未核实，不会被当成现价。
    """
    reference = now or datetime.datetime.now(datetime.timezone.utc)
    kept: list[TransportOption] = []
    dropped: list[str] = []
    for option in options:
        if option.price_source == "snapshot":
            kept.append(option)
            continue
        queried = option.queried_at
        if queried.tzinfo is None:
            queried = queried.replace(tzinfo=datetime.timezone.utc)
        if reference - queried > PRICE_FRESHNESS:
            dropped.append(
                f"{option.code} 票价快照已超过 {PRICE_FRESHNESS.seconds // 3600} 小时，不作为现价使用"
            )
            continue
        kept.append(option)
    if with_reasons:
        return kept, dropped
    return kept


def transport_budget_item(
    option: TransportOption, people: int, legs: int = 2
) -> BudgetItem:
    """把选中的交通方案折算成预算分项。往返按 2 程计，单程按 1 程。"""
    amount = round(option.price * people * legs, 2)
    label = f"跨城交通（{option.code} {option.seat_class}，{option.dep_station}→{option.arr_station}）"

    if option.price_source == "snapshot":
        return BudgetItem(
            category="transport",
            label=label,
            amount=amount,
            source="snapshot",
            verified=False,
            note=(
                f"离线快照价 {option.price} 元/人/程，取自 {option.source_url}，抓取时间 "
                f"{option.queried_at.isoformat()}；非现价，票价与余票随时变动，以 12306 预订页为准"
            ),
        )

    return BudgetItem(
        category="transport",
        label=label,
        amount=amount,
        source="actual",
        verified=True,
        note=(
            f"票价 {option.price} 元/人/程，取自工具结果，查询时间 "
            f"{option.queried_at.isoformat()}；余票与票价随时变动，以预订页为准"
        ),
    )


def booking_links(origin: str, destination: str, depart_date: str) -> list[BookingLink]:
    """只给官方查询入口，人工确认后用户自己下单。不碰支付、不自动下单。"""
    return [
        BookingLink(
            label="12306 官网查询（火车票下单入口）",
            url=f"https://kyfw.12306.cn/otn/leftTicket/init?linktypeid=dc&from_station={quote(origin)}&to_station={quote(destination)}&train_date={depart_date}",
        ),
        BookingLink(
            label="飞常准车次查询（票价与余票快照来源）",
            url="https://cmcp.variflight.com/tools",
        ),
    ]


def plan_transport(
    origin: str,
    destination: str,
    depart_date: datetime.date | None,
    people: int,
    options: list[TransportOption],
    preference: str | None = None,
    legs: int = 2,
    now: datetime.datetime | None = None,
) -> TransportPlan:
    """跨城交通规划。没有日期就查不了真实票价，绝不编一个日期去查。"""
    plan = TransportPlan()

    if depart_date is None:
        plan.notes.append("未提供出发日期，无法查询真实车次与票价，跨城交通按未获取处理")
        return plan

    fresh, dropped = drop_stale_prices(options, now=now, with_reasons=True)
    plan.notes.extend(dropped)

    picked = select_transport(fresh, preference)
    if picked is None:
        plan.notes.append("未获取到可用车次或航班，跨城交通按未获取处理，不编造价格")
        plan.links = booking_links(origin, destination, depart_date.isoformat())
        return plan

    plan.picked = picked
    plan.item = transport_budget_item(picked, people=people, legs=legs)
    plan.links = booking_links(origin, destination, depart_date.isoformat())

    if picked.price_source == "snapshot":
        plan.notes.append(
            f"跨城交通用的是离线快照价（{picked.queried_at.isoformat()} 抓取），非现价；"
            "实际票价与余票以 12306 预订页为准"
        )
    if picked.quoted_for_date is not None and picked.quoted_for_date != depart_date:
        plan.notes.append(
            f"快照价对应 {picked.quoted_for_date.isoformat()} 的查询结果，"
            f"与出行日期 {depart_date.isoformat()} 不同，金额仅供估算"
        )
    return plan
