from __future__ import annotations

import json
import re
from collections.abc import Mapping
import datetime
from datetime import time
from pathlib import Path

from pydantic import BaseModel, Field

from app.agents.verifier import parse_opening_hours, resolve_opening_rule
from app.models.poi import UNVERIFIED, Poi

FAR_SUBURBS_PATH = Path(__file__).resolve().parents[2] / "data" / "far_suburbs.json"


def load_far_suburb_ids(path: Path | str = FAR_SUBURBS_PATH) -> set[str]:
    """读取显式维护的远郊景点清单；文件缺失时返回空集，不影响主链路。"""
    target = Path(path)
    if not target.exists():
        return set()
    return set(json.loads(target.read_text(encoding="utf-8")).get("poi_ids", []))

_DURATION_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)")
_DURATION_SINGLE_RE = re.compile(r"(\d+(?:\.\d+)?)")


class ClusterResult(BaseModel):
    clusters: list[list[Poi]]
    no_coord: list[Poi] = Field(default_factory=list)
    closed: list[Poi] = Field(default_factory=list)


class PlannedStop(BaseModel):
    poi_id: str
    name: str
    start: time
    end: time
    commute_minutes: int


class SkippedStop(BaseModel):
    poi_id: str
    name: str
    reason: str


class DayRoute(BaseModel):
    date: datetime.date | None = None
    stops: list[PlannedStop] = Field(default_factory=list)
    skipped: list[SkippedStop] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


def parse_duration_hours(text: str) -> float | None:
    """建议时长取区间上界：宁可排松一点，也不要把一天塞到走不完。"""
    if not text or UNVERIFIED in text:
        return None
    range_match = _DURATION_RANGE_RE.search(text)
    if range_match:
        return float(range_match.group(2))
    single_match = _DURATION_SINGLE_RE.search(text)
    if single_match:
        return float(single_match.group(1))
    return None


def _to_minutes(value: time) -> int:
    return value.hour * 60 + value.minute


def _from_minutes(minutes: int) -> time:
    if not 0 <= minutes < 24 * 60:
        raise ValueError(f"时间超出当天范围：{minutes} 分钟")
    return time(minutes // 60, minutes % 60)


def _fmt(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2


def _farthest_point_seeds(points: list[tuple[float, float]], k: int) -> list[tuple[float, float]]:
    seeds = [points[0]]
    while len(seeds) < k:
        best_point = points[0]
        best_distance = -1.0
        for point in points:
            nearest = min(_distance(point, seed) for seed in seeds)
            if nearest > best_distance:
                best_distance = nearest
                best_point = point
        seeds.append(best_point)
    return seeds


def _assign(points: list[tuple[float, float]], centroids: list[tuple[float, float]]) -> list[int]:
    assignment: list[int] = []
    for point in points:
        distances = [_distance(point, centroid) for centroid in centroids]
        assignment.append(distances.index(min(distances)))
    return assignment


def _recompute(
    points: list[tuple[float, float]],
    assignment: list[int],
    centroids: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    updated: list[tuple[float, float]] = []
    for index, centroid in enumerate(centroids):
        members = [p for p, a in zip(points, assignment) if a == index]
        if not members:
            updated.append(centroid)
            continue
        updated.append(
            (
                sum(p[0] for p in members) / len(members),
                sum(p[1] for p in members) / len(members),
            )
        )
    return updated


def _rebalance(
    clusters: list[list[Poi]],
    centroids: list[tuple[float, float]],
    min_per_day: int,
    max_per_day: int,
) -> list[list[Poi]]:
    """把过满的分区按地理邻近挪到欠载分区，避免 8/1/1 这种排不满的分区。"""
    balanced = [list(cluster) for cluster in clusters]
    if len(balanced) < 2:
        return balanced

    for _ in range(100):
        sizes = [len(cluster) for cluster in balanced]
        large = max(range(len(balanced)), key=lambda i: (sizes[i], -i))
        if sizes[large] <= max_per_day or sizes[large] <= min_per_day:
            break
        small = min(range(len(balanced)), key=lambda i: (sizes[i], i))
        if sizes[small] >= max_per_day:
            break

        def move_cost(poi: Poi) -> tuple[float, str]:
            point = (poi.lat, poi.lng)
            return (_distance(point, centroids[small]) - _distance(point, centroids[large]), poi.id)

        chosen = min(balanced[large], key=move_cost)
        balanced[large].remove(chosen)
        balanced[small].append(chosen)
    return balanced


def cluster_pois(
    pois: list[Poi],
    k: int,
    min_per_day: int = 2,
    far_suburb_ids: set[str] | None = None,
) -> ClusterResult:
    """地理聚类分区：一区一天。

    聚类只用坐标做分区，不用来估算通勤时间；排线必须走真实通勤矩阵。
    初始化用最远点播种 + 固定排序，保证同样输入得到同样分区。

    远郊景点（far_suburb_ids）单独成一天，不参与主城聚类——它们与主城通勤
    超过 2 小时，混排会挤占当天其他景点。远郊数超过天数时只取前 k 个，
    其余留给调用方说明。

    景点比天数少时按 min_per_day 压缩分区数：宁可少排几天，也不要退化成
    一天一个景点再空几天。返回的簇数可能小于 k，由调用方负责说明。
    """
    if k <= 0:
        raise ValueError("天数必须为正整数")
    if min_per_day < 1:
        raise ValueError("每天最少景点数必须为正整数")

    closed = [p for p in pois if p.status == "closed"]
    no_coord = [p for p in pois if p.status != "closed" and (p.lat is None or p.lng is None)]
    routable = sorted(
        (p for p in pois if p.status != "closed" and p.lat is not None and p.lng is not None),
        key=lambda p: (p.lat, p.lng, p.id),
    )

    if not routable:
        return ClusterResult(clusters=[], no_coord=no_coord, closed=closed)

    far_ids = far_suburb_ids or set()
    far = [p for p in routable if p.id in far_ids]
    main = [p for p in routable if p.id not in far_ids]

    # 远郊每个单独成一天；天数不够时优先保证天数不超，多的远郊留给调用方说明
    far_clusters = [[p] for p in far[:k]]
    remaining_k = k - len(far_clusters)

    if not main or remaining_k <= 0:
        return ClusterResult(clusters=far_clusters, no_coord=no_coord, closed=closed)

    routable = main
    effective_k = min(remaining_k, max(1, len(routable) // min_per_day))

    if len(routable) <= effective_k:
        main_clusters = [[p] for p in routable]
        return ClusterResult(
            clusters=far_clusters + main_clusters, no_coord=no_coord, closed=closed
        )

    points = [(p.lat, p.lng) for p in routable]
    centroids = _farthest_point_seeds(points, effective_k)
    for _ in range(100):
        assignment = _assign(points, centroids)
        updated = _recompute(points, assignment, centroids)
        if updated == centroids:
            break
        centroids = updated
    assignment = _assign(points, centroids)

    clusters: list[list[Poi]] = [[] for _ in range(effective_k)]
    for poi, index in zip(routable, assignment):
        clusters[index].append(poi)
    max_per_day = -(-len(routable) // effective_k)
    clusters = _rebalance(clusters, centroids, min_per_day, max_per_day)
    return ClusterResult(
        clusters=far_clusters + clusters, no_coord=no_coord, closed=closed
    )


def _evaluate(
    poi: Poi,
    current_id: str | None,
    current_minutes: int,
    end_minutes: int,
    weekday: int | None,
    matrix: Mapping[tuple[str, str], int],
    date: datetime.date | None = None,
) -> tuple[tuple[int, int] | None, str | None]:
    if poi.status == "closed":
        return None, f"{poi.name} 当前闭馆"

    if poi.opening_rules:
        resolved = resolve_opening_rule(poi.opening_rules, date)
        if resolved is None:
            return None, f"{poi.name} 出行日期未匹配到唯一开放窗口，无法排线"
        open_time, close_time = resolved.open, resolved.close
        last_entry = resolved.last_entry
    else:
        spec = parse_opening_hours(poi.opening_hours)
        if spec is None:
            return None, f"{poi.name} 开放时间未获取，无法排线"
        if spec.ambiguous:
            return None, f"{poi.name} 开放时间存在多时段，无法判定唯一窗口"
        if weekday is not None and weekday in spec.closed_weekdays:
            return None, f"{poi.name} 当日闭馆"
        window = spec.window_for(weekday)
        if window is None:
            return None, f"{poi.name} 当日开放时间未获取，无法排线"
        open_time, close_time = window
        last_entry = spec.last_entry_for(weekday)

    duration_hours = parse_duration_hours(poi.suggested_duration_hours)
    if duration_hours is None:
        return None, f"{poi.name} 建议时长未获取，无法排线"

    if current_id is None:
        commute = 0
    else:
        commute = matrix.get((current_id, poi.id))
        if commute is None:
            return None, f"缺少 {current_id} → {poi.id} 的通勤矩阵数据"

    start = max(current_minutes + commute, _to_minutes(open_time))

    if last_entry is not None and start > _to_minutes(last_entry):
        return None, f"{poi.name} 预计 {_fmt(start)} 抵达，晚于停止入馆 {_fmt(_to_minutes(last_entry))}"

    end = start + int(round(duration_hours * 60))
    if end > _to_minutes(close_time):
        return None, f"{poi.name} 游览到 {_fmt(end)}，超出闭馆 {_fmt(_to_minutes(close_time))}"
    if end > end_minutes:
        return None, f"{poi.name} 游览到 {_fmt(end)}，超出当日结束时间 {_fmt(end_minutes)}"

    return (start, commute), None


def plan_day(
    pois: list[Poi],
    matrix: Mapping[tuple[str, str], int],
    *,
    start_time: time,
    end_time: time,
    date: datetime.date | None = None,
    anchor_id: str | None = None,
) -> DayRoute:
    """贪心插入：每步选「最早能开始」的可行景点，通勤时间只来自 matrix。

    缺通勤矩阵、开放时间未获取或无法判定唯一窗口的景点一律跳过并写明原因，不猜时间。
    """
    assumptions: list[str] = []
    if anchor_id is None:
        assumptions.append("未提供住宿锚点，首站通勤时间按 0 计，出发时间需按真实通勤矩阵修正")

    route = DayRoute(date=date, assumptions=assumptions)
    remaining = list(pois)
    reasons: dict[str, str] = {}
    current_id = anchor_id
    current_minutes = _to_minutes(start_time)
    end_minutes = _to_minutes(end_time)
    weekday = date.weekday() if date else None

    while remaining:
        best: tuple[tuple[int, int, str], int, int, Poi] | None = None
        for poi in remaining:
            feasible, reason = _evaluate(
                poi, current_id, current_minutes, end_minutes, weekday, matrix, date
            )
            if feasible is None:
                reasons[poi.id] = reason or "未排入"
                continue
            start, commute = feasible
            key = (start, commute, poi.id)
            if best is None or key < best[0]:
                best = (key, start, commute, poi)

        if best is None:
            break

        _, start, commute, chosen = best
        duration_minutes = int(round(parse_duration_hours(chosen.suggested_duration_hours) * 60))
        route.stops.append(
            PlannedStop(
                poi_id=chosen.id,
                name=chosen.name,
                start=_from_minutes(start),
                end=_from_minutes(start + duration_minutes),
                commute_minutes=commute,
            )
        )
        current_minutes = start + duration_minutes
        current_id = chosen.id
        remaining = [p for p in remaining if p.id != chosen.id]

    route.skipped = [
        SkippedStop(poi_id=p.id, name=p.name, reason=reasons.get(p.id, "未排入")) for p in remaining
    ]
    return route
