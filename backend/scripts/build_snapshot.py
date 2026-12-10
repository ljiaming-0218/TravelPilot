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


def build_matrix(client: AmapClient, pois: list[Poi]) -> tuple[dict[str, int], list[str]]:
    report: list[str] = []
    routable = [p for p in pois if p.lat is not None and p.lng is not None and p.status != "closed"]
    if not routable:
        return {}, ["没有带坐标的景点，无法生成通勤矩阵"]

    points = [(p.id, p.lng, p.lat) for p in routable]
    matrix = client.distance_matrix(points, coordsys="WGS84")
    report.append(f"通勤矩阵：{len(routable)} 个景点，{len(matrix)} 条边，调用 {len(routable)} 次距离接口")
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

    matrix, matrix_report = build_matrix(client, updated)
    MATRIX_SNAPSHOT.write_text(
        json.dumps(
            {
                "city": CITY,
                "generated_at": TODAY,
                "coordsys": "WGS84 已转 GCJ-02 后调用高德",
                "route_type": "驾车（高德 distance type=1）",
                "unit": "分钟",
                "source": "https://restapi.amap.com/v3/distance",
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
