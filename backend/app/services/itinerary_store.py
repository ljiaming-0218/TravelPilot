"""后端行程存档：冻结项的唯一可信来源。

「冻结跨城交通」的意思是沿用原行程里那份交通项。前端传来的金额不可信，
实时票价又不缓存（AGENTS.md：票价/余票不缓存），重新查询可能拿到另一个价，
所以后端按行程 id 存一份自己算出来的交通项，change / export 凭 id 取。

找不到存档（服务重启、页面是旧版本）时调用方回落到重新查询，
并且必须在响应里写明这次交通不是原行程那份。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Iterable

from app.models.budget import BudgetItem

MAX_RECORDS = 200


@dataclass(frozen=True)
class FrozenTransport:
    items: tuple[BudgetItem, ...]
    notes: tuple[str, ...]


_STORE: dict[str, FrozenTransport] = {}


def register(items: Iterable[BudgetItem], notes: Iterable[str] = ()) -> str:
    """存一份冻结交通项，返回行程 id。存的是副本，避免调用方后续改动影响存档。"""
    itinerary_id = uuid.uuid4().hex
    _STORE[itinerary_id] = FrozenTransport(
        tuple(item.model_copy(deep=True) for item in items), tuple(notes)
    )
    while len(_STORE) > MAX_RECORDS:
        _STORE.pop(next(iter(_STORE)))
    return itinerary_id


def get(itinerary_id: str | None) -> FrozenTransport | None:
    if not itinerary_id:
        return None
    return _STORE.get(itinerary_id)


def clear() -> None:
    _STORE.clear()
