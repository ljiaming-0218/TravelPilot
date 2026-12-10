from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app.models.poi import UNVERIFIED, Poi
from app.services.ticket_price import parse_ticket_price

POI_PATH = Path(__file__).resolve().parents[2] / "data" / "chengdu_poi.json"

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
)


@dataclass(frozen=True)
class AmapPoiResult:
    """高德 POI 详情补缺结果。只用于填本地缺失字段，不覆盖已核实值。"""

    poi_id: str
    opening_hours: str | None = None
    ticket_price: str | None = None
    lat: float | None = None
    lng: float | None = None
    coord_source: str | None = None
    source_url: str = ""


def load_local_pois(path: Path | str = POI_PATH) -> list[Poi]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return [Poi.model_validate(item) for item in raw["pois"]]


CITY_FILES = {"成都": "chengdu_poi.json", "chengdu": "chengdu_poi.json"}


def load_city_pois(city: str) -> list[Poi]:
    """按城市取本地景点库。P2 只做了成都，其他城市直接报错，不拿成都数据顶替。"""
    filename = CITY_FILES.get(city)
    if filename is None:
        raise ValueError(f"本地景点库暂无 {city} 的数据，P2 仅支持成都")
    return load_local_pois(POI_PATH.parent / filename)


def apply_amap_supplement(local: Poi, supplement: AmapPoiResult) -> Poi:
    """高德结果只补空缺。有来源 URL 才采信，坐标必须成对且带坐标系说明。"""
    if not supplement.source_url.strip():
        return local

    data = local.model_dump()
    changed = False

    for field in ("opening_hours", "ticket_price"):
        value = getattr(supplement, field)
        if value and UNVERIFIED in str(data[field]):
            data[field] = value
            changed = True

    if data["lat"] is None and data["lng"] is None:
        if (
            supplement.lat is not None
            and supplement.lng is not None
            and supplement.coord_source
        ):
            data["lat"] = supplement.lat
            data["lng"] = supplement.lng
            data["coord_source"] = supplement.coord_source
            changed = True

    if not changed:
        return local

    if supplement.source_url not in data["source_urls"]:
        data["source_urls"] = list(data["source_urls"]) + [supplement.source_url]

    return Poi.model_validate(data)


def merge_preferences(existing: list[str], incoming: list[str]) -> list[str]:
    merged = list(existing)
    for tag in incoming:
        if tag in PREFERENCE_TAGS and tag not in merged:
            merged.append(tag)
    return merged


def select_candidates(pois: list[Poi], preferences: list[str], limit: int = 10) -> list[Poi]:
    """按偏好标签排序取候选池。排序确定，同分按 id 保证可复现。

    票价是否已核实是次级排序键：解析不出唯一成人价的景点进预算表只能算 0，
    偏好命中数相同时优先选能真正计入预算的。
    """
    wanted = set(preferences)

    def score(poi: Poi) -> tuple[int, bool, str]:
        hits = len(wanted.intersection(poi.suitable_for))
        unpriced = parse_ticket_price(poi.ticket_price) is None
        return (-hits, unpriced, poi.id)

    available = [p for p in pois if p.status != "closed"]
    return sorted(available, key=score)[:limit]
