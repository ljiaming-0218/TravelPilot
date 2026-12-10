from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.agents.poi_agent import load_local_pois  # noqa: E402
from app.models.poi import UNVERIFIED, Poi  # noqa: E402
from app.tools.amap import AmapClient, AmapError  # noqa: E402

DATA = BACKEND / "data"
SNAPSHOT = DATA / "snapshot"
POI_SNAPSHOT = SNAPSHOT / "chengdu_poi_amap.json"
MATRIX_SNAPSHOT = SNAPSHOT / "commute_matrix.json"

CITY = "成都"
TODAY = date.today().isoformat()


def supplement_pois(client: AmapClient, pois: list[Poi]) -> tuple[list[Poi], list[str]]:
    """用高德 POI 详情补开放时间。只补未获取字段，带来源，不覆盖已核实值。"""
    report: list[str] = []
    updated: list[Poi] = []

    for poi in pois:
        data = poi.model_dump()
        if UNVERIFIED not in poi.opening_hours or poi.status == "closed":
            updated.append(poi)
            continue

        try:
            hit = client.search_poi(poi.name, CITY)
            if hit is None:
                report.append(f"{poi.name}：高德未检索到 POI")
                updated.append(poi)
                continue
            detail = client.poi_detail(hit["id"])
        except AmapError as exc:
            report.append(f"{poi.name}：高德查询失败（{exc}）")
            updated.append(poi)
            continue

        biz = detail.get("biz_ext") or {}
        open_time = biz.get("opentime2") or biz.get("open_time")
        if not open_time:
            report.append(f"{poi.name}：高德未返回开放时间")
            updated.append(poi)
            continue

        source = f"https://restapi.amap.com/v3/place/detail?id={hit['id']}"
        data["opening_hours"] = open_time
        if source not in data["source_urls"]:
            data["source_urls"] = list(data["source_urls"]) + [source]
        data["notes"] = (
            data["notes"] + f" {TODAY} 高德补缺：开放时间取自高德 POI 详情（{hit['name']}，POI {hit['id']}）。"
        ).strip()
        report.append(f"{poi.name}：开放时间补为「{open_time}」")
        updated.append(Poi.model_validate(data))

    return updated, report


def build_matrix(
    client: AmapClient,
    pois: list[Poi],
    progress_path: Path | None = None,
) -> tuple[dict[str, int], list[str]]:
    """用高德真实公交换乘（地铁优先）重建通勤矩阵。

    2026-12-10 实测结论：驾车(type=1)对市内通勤偏乐观；纯公交 distance type=3
    对远郊给出 16 小时的荒谬值；transit/integrated 的最快捷方案才是真实体验
    （宽窄巷子→锦里地铁 36 分钟，春熙路→都江堰 159 分钟）。
    这是点对点接口，N 个景点需 N×(N-1) 次调用；用 progress_path 断点续传，
    每 25 条落盘一次，防止限流中断后前功尽弃。
    """
    report: list[str] = []
    routable = [p for p in pois if p.lat is not None and p.lng is not None and p.status != "closed"]
    if not routable:
        return {}, ["没有带坐标的景点，无法生成通勤矩阵"]

    points = [(p.id, p.lng, p.lat) for p in routable]
    converted = client.wgs84_to_gcj02([(lng, lat) for _, lng, lat in points])
    gcj = [(pid, lng, lat) for (pid, _, _), (lng, lat) in zip(points, converted)]

    # 断点续传：已查过的边直接复用，避免重复消耗配额
    matrix: dict[tuple[str, str], int] = {}
    if progress_path and progress_path.exists():
        for key, minutes in json.loads(progress_path.read_text(encoding="utf-8")).items():
            a, b = key.split("->")
            matrix[(a, b)] = int(minutes)

    total = len(gcj) * (len(gcj) - 1)
    checked = 0
    missing: list[str] = []
    for a_id, a_lng, a_lat in gcj:
        for b_id, b_lng, b_lat in gcj:
            if a_id == b_id:
                continue
            key = f"{a_id}->{b_id}"
            if (a_id, b_id) in matrix:
                continue
            minutes = client.transit_duration((a_lng, a_lat), (b_lng, b_lat), CITY)
            checked += 1
            if minutes is None:
                missing.append(key)
                continue
            matrix[(a_id, b_id)] = minutes
            report.append(f"  [{checked}/{total}] {key}: {minutes} 分钟")
            if progress_path and checked % 25 == 0:
                progress_path.write_text(
                    json.dumps({f"{a}->{b}": m for (a, b), m in matrix.items()}, ensure_ascii=False),
                    encoding="utf-8",
                )

    if progress_path:
        progress_path.write_text(
            json.dumps({f"{a}->{b}": m for (a, b), m in matrix.items()}, ensure_ascii=False),
            encoding="utf-8",
        )
    report.append(
        f"通勤矩阵：{len(routable)} 个景点，{len(matrix)}/{total} 条边，"
        f"本次新查 {checked} 次公交换乘接口，未获取 {len(missing)} 条"
    )
    if missing:
        report.append(f"未获取的边：{', '.join(missing[:10])}{'...' if len(missing) > 10 else ''}")
    return {f"{a}->{b}": minutes for (a, b), minutes in matrix.items()}, report


def main() -> None:
    SNAPSHOT.mkdir(parents=True, exist_ok=True)
    client = AmapClient()
    pois = load_local_pois()

    updated, poi_report = supplement_pois(client, pois)
    POI_SNAPSHOT.write_text(
        json.dumps(
            {
                "city": CITY,
                "generated_at": TODAY,
                "source": "本地 chengdu_poi.json + 高德 POI 详情补缺",
                "pois": [p.model_dump(mode="json") for p in updated],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    matrix, matrix_report = build_matrix(client, updated, progress_path=SNAPSHOT / "transit_progress.json")
    MATRIX_SNAPSHOT.write_text(
        json.dumps(
            {
                "city": CITY,
                "generated_at": TODAY,
                "coordsys": "WGS84 已转 GCJ-02 后调用高德",
                "route_type": "公交/地铁换乘（高德 transit/integrated，strategy=0 最快捷）",
                "unit": "分钟",
                "source": "https://restapi.amap.com/v3/direction/transit/integrated",
                "probe_note": (
                    "2026-12-10 实测：驾车(distance type=1)熊猫基地→宽窄巷子 38 分钟偏乐观；"
                    "纯公交 distance type=3 都江堰给出 16 小时荒谬值、中位数 88 分钟会排不满；"
                    "transit/integrated 最快捷方案宽度巷子→锦里地铁 36 分钟、"
                    "春熙路→都江堰 159 分钟，是真实换乘时长。取所有换乘方案 duration 最小值，不做估算。"
                ),
                "matrix": matrix,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    for line in poi_report + matrix_report:
        print(line)
    print(f"\n已写入 {POI_SNAPSHOT}")
    print(f"已写入 {MATRIX_SNAPSHOT}")


if __name__ == "__main__":
    main()
