from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

BASE_URL = "https://restapi.amap.com/v3"
DEFAULT_ENV_PATH = Path(__file__).resolve().parents[3] / ".env"


class AmapError(RuntimeError):
    pass


def read_env(path: Path | str = DEFAULT_ENV_PATH) -> dict[str, str]:
    env: dict[str, str] = {}
    target = Path(path)
    if not target.exists():
        return env
    for line in target.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip()
    return env


class AmapClient:
    """高德 Web 服务 Key 的最小封装。只做真实接口调用，不缓存、不猜值。"""

    def __init__(self, key: str | None = None) -> None:
        self.key = key or os.environ.get("AMAP_API_KEY") or read_env().get("AMAP_API_KEY", "")
        if not self.key:
            raise AmapError("缺少 AMAP_API_KEY，请先在 .env 中配置")

    def _get(self, path: str, params: dict[str, str]) -> dict:
        query = urllib.parse.urlencode({**params, "key": self.key})
        url = f"{BASE_URL}{path}?{query}"
        with urllib.request.urlopen(url, timeout=30) as response:
            data = json.loads(response.read().decode("utf-8"))
        if data.get("status") != "1":
            raise AmapError(f"高德接口失败：{data.get('info')}（infocode={data.get('infocode')}）")
        return data

    def wgs84_to_gcj02(self, points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        """景点库存的是 WGS84，高德按 GCJ-02 解析，直接传会定位到几百米外。"""
        if not points:
            return []
        locations = "|".join(f"{lng},{lat}" for lng, lat in points)
        data = self._get("/assistant/coordinate/convert", {"locations": locations, "coordsys": "gps"})
        converted = [tuple(float(v) for v in item.split(",")) for item in data["locations"].split(";")]
        return [(lng, lat) for lng, lat in converted]

    def distance_matrix(
        self,
        pois: list[tuple[str, float, float]],
        coordsys: str = "GCJ-02",
    ) -> dict[tuple[str, str], int]:
        """真实路由时长矩阵（分钟）。

        高德距离接口的 destination 只接受一个坐标，所以是「全部起点 → 单个终点」一次，
        N 个景点共 N 次调用，而不是 N² 次。
        """
        if coordsys == "WGS84":
            converted = self.wgs84_to_gcj02([(lng, lat) for _, lng, lat in pois])
            points = [(pid, lng, lat) for (pid, _, _), (lng, lat) in zip(pois, converted)]
        else:
            points = list(pois)

        origins = "|".join(f"{lng},{lat}" for _, lng, lat in points)
        matrix: dict[tuple[str, str], int] = {}
        for dest_id, dest_lng, dest_lat in points:
            data = self._get(
                "/distance",
                {
                    "origins": origins,
                    "destination": f"{dest_lng},{dest_lat}",
                    "type": "1",
                },
            )
            for item in data.get("results", []):
                origin_id = points[int(item["origin_id"]) - 1][0]
                if origin_id == dest_id:
                    continue
                duration = item.get("duration")
                if duration in (None, ""):
                    continue
                matrix[(origin_id, dest_id)] = -(-int(duration) // 60)
        return matrix

    def search_poi(self, keyword: str, city: str) -> dict | None:
        data = self._get(
            "/place/text",
            {"keywords": keyword, "city": city, "citylimit": "true", "offset": "1"},
        )
        pois = data.get("pois") or []
        return pois[0] if pois else None

    def poi_detail(self, poi_id: str) -> dict:
        data = self._get("/place/detail", {"id": poi_id})
        pois = data.get("pois") or []
        if not pois:
            raise AmapError(f"高德 POI 详情为空：{poi_id}")
        return pois[0]
