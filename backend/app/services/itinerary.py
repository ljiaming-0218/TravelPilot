"""行程单导出：Markdown（带高德地图链接）。

原则：所有数字（价格、时间、坐标）都来自 Itinerary 里已经算好的事实，
本模块只做格式化，不重新计算、不猜值。PDF 属于砍 scope 第一项，暂不实现。
"""

from __future__ import annotations

from urllib.parse import quote

from app.models.budget import CATEGORIES
from app.models.itinerary import Itinerary, Stop
from app.models.poi import Poi

CATEGORY_LABELS = {
    "transport": "交通",
    "lodging": "住宿",
    "ticket": "门票",
    "dining": "餐饮",
    "other": "其他",
}


def _stop_with_coords(stop: Stop, poi_lookup: dict[str, Poi]) -> Stop:
    """Stop 本身不存坐标（排线环节只给 poi_id），坐标一律从景点库 join。

    只有当 stop 自带坐标缺失、且景点库里该 poi 有坐标时才补；两边都没有就保持原样，
    由调用方输出「未获取」，绝不猜。
    """
    if stop.lat is not None and stop.lng is not None:
        return stop
    if not stop.poi_id:
        return stop
    poi = poi_lookup.get(stop.poi_id)
    if poi is None or poi.lat is None or poi.lng is None:
        return stop
    return stop.model_copy(update={"lat": poi.lat, "lng": poi.lng})


def amap_marker_url(stop: Stop, poi_lookup: dict[str, Poi] | None = None) -> str | None:
    """单个景点的高德地图链接。坐标来自景点库，缺坐标返回 None（不猜）。"""
    located = _stop_with_coords(stop, poi_lookup or {})
    if located.lat is None or located.lng is None:
        return None
    return (
        f"https://uri.amap.com/marker?position={located.lng},{located.lat}"
        f"&name={quote(located.name)}"
    )


def amap_route_url(
    stops: list[Stop], poi_lookup: dict[str, Poi] | None = None
) -> str | None:
    """当天多点导航链接：第一个点为起点，其余为途经点。缺坐标的点跳过。"""
    lookup = poi_lookup or {}
    located = [_stop_with_coords(s, lookup) for s in stops]
    with_coords = [s for s in located if s.lat is not None and s.lng is not None]
    if not with_coords:
        return None
    origin = f"{with_coords[0].lng},{with_coords[0].lat}"
    waypoints = ";".join(f"{s.lng},{s.lat}" for s in with_coords[1:])
    parts = [f"from={origin}", f"to={origin}", "mode=car", "src=travelpilot"]
    if waypoints:
        parts.insert(2, f"via={waypoints}")
    return "https://uri.amap.com/navigation?" + "&".join(parts)


def _fmt_stop(stop: Stop, poi_lookup: dict[str, Poi]) -> list[str]:
    lines = [f"- **{stop.start.strftime('%H:%M')}–{stop.end.strftime('%H:%M')} {stop.name}**"]
    if stop.kind == "poi" and stop.poi_id:
        poi = poi_lookup.get(stop.poi_id)
        if poi:
            if poi.opening_hours:
                lines.append(f"  - 开放时间：{poi.opening_hours}")
            if poi.ticket_price:
                lines.append(f"  - 门票：{poi.ticket_price}")
            if poi.suitable_for:
                lines.append(f"  - 适合：{'、'.join(poi.suitable_for)}")
            if poi.source_urls:
                lines.append(f"  - 来源：{poi.source_urls[0]}")
    url = amap_marker_url(stop, poi_lookup)
    if url:
        lines.append(f"  - [高德地图]({url})")
    return lines


def export_markdown(
    itinerary: Itinerary,
    pois: list[Poi],
    *,
    narrative: str | None = None,
    notes: list[str] | None = None,
) -> str:
    """把已算好的行程渲染成 Markdown。不做任何计算。"""
    lookup = {p.id: p for p in pois}
    req = itinerary.requirement
    lines: list[str] = [
        f"# {req.destination_city} {req.days} 天 {req.nights} 晚行程单",
        "",
        f"- 出发地：{req.origin_city}",
        f"- 人数：{req.people} 人",
        f"- 预算：¥{req.total_budget:.0f}",
    ]
    if req.start_date:
        lines.append(f"- 出行日期：{req.start_date.isoformat()} 起")
    if req.preferences:
        lines.append(f"- 偏好：{'、'.join(req.preferences)}")
    lines.append("")

    for day in itinerary.days:
        lines.append(f"## 第 {day.day_index} 天" + (f"（{day.date.isoformat()}）" if day.date else ""))
        if not day.stops:
            lines.append("")
            lines.append("_当天无可排景点。_")
            lines.append("")
            continue
        route_url = amap_route_url(day.stops, lookup)
        if route_url:
            lines.append(f"[当天路线导航]({route_url})")
            lines.append("")
        for stop in day.stops:
            lines.extend(_fmt_stop(stop, lookup))
        lines.append("")

    if itinerary.budget is not None:
        b = itinerary.budget
        lines.append("## 预算")
        lines.append("")
        lines.append("| 分项 | 金额 | 说明 |")
        lines.append("| --- | ---: | --- |")
        for category in CATEGORIES:
            items = [i for i in b.items if i.category == category]
            if not items:
                continue
            amount = sum(i.amount for i in items)
            unverified = [i for i in items if not i.verified]
            note = "含未核实占位" if unverified else ""
            lines.append(f"| {CATEGORY_LABELS[category]} | ¥{amount:.0f} | {note} |")
        lines.append(f"| **合计** | **¥{b.total:.0f}** | 上限 ¥{b.cap:.0f} |")
        if b.unverified_total:
            lines.append("")
            lines.append(f"> 其中 ¥{b.unverified_total:.0f} 为未核实占位价，以预订页为准。")
        lines.append("")

    if narrative:
        lines.append("## 行程说明")
        lines.append("")
        lines.append(narrative)
        lines.append("")

    if notes:
        lines.append("## 备注")
        lines.append("")
        for note in notes:
            lines.append(f"- {note}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
