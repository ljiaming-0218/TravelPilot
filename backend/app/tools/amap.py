from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE_URL = "https://restapi.amap.com/v3"
DEFAULT_ENV_PATH = Path(__file__).resolve().parents[3] / ".env"


def _build_opener() -> urllib.request.OpenerDirector:
    """urllib 默认 opener 在本机代理环境下会 SSL EOF，显式读环境变量里的代理。

    没有代理环境变量时退化为普通 opener，不写死任何地址。
    """
    proxies: dict[str, str] = {}
    for scheme in ("http", "https"):
        url = os.environ.get(f"{scheme}_proxy") or os.environ.get(f"{scheme.upper()}_PROXY")
        if url and url not in proxies.values():
            proxies[scheme] = url
    if proxies:
        return urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    return urllib.request.build_opener()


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

    def _get(self, path: str, params: dict[str, str], retries: int = 3) -> dict:
        query = urllib.parse.urlencode({**params, "key": self.key})
        url = f"{BASE_URL}{path}?{query}"
        last: dict = {}
        for attempt in range(retries):
            with _build_opener().open(url, timeout=30) as response:
                data = json.loads(response.read().decode("utf-8"))
            last = data
            if data.get("status") == "1":
                return data
            # 高德 QPS 限流（10021 CUQPS_HAS_EXCEEDED_THE_LIMIT / 10003 访问量过大）退避重试；
            # 其余错误（如 INVALID_PARAMS、INVALID_USER_KEY）重试无意义，立即抛错。
            if data.get("infocode") not in {"10021", "10003"}:
                break
            if attempt + 1 < retries:
                time.sleep(1.5 * (attempt + 1))
        raise AmapError(f"高德接口失败：{last.get('info')}（infocode={last.get('infocode')}）")

    def wgs84_to_gcj02(self, points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        """景点库存的是 WGS84，高德按 GCJ-02 解析，直接传会定位到几百米外。"""
        if not points:
            return []
        locations = "|".join(f"{lng},{lat}" for lng, lat in points)
        data = self._get("/assistant/coordinate/convert", {"locations": locations, "coordsys": "gps"})
        converted = [tuple(float(v) for v in item.split(",")) for item in data["locations"].split(";")]
        return [(lng, lat) for lng, lat in converted]

    # 2026-12-10 实测高德 /v3/distance 的 type 参数（同一 Key、同一组坐标）：
    #   type=0 直线距离，duration=0，不能用于排线；
    #   type=1 驾车：熊猫基地→宽窄巷子 38 分钟；
    #   type=2 步行：竟返回与 type=1 完全相同的值（该 Key 步行模式降级），不可用；
    #   type=3 公交：同样两点 234 分钟，是真实公交换乘时长。
    # 默认用 type=3：市内游客以地铁/公交为主，驾车时长会让排线偏乐观。
    DEFAULT_ROUTE_TYPE = "3"

    def distance_matrix(
        self,
        pois: list[tuple[str, float, float]],
        coordsys: str = "GCJ-02",
        route_type: str = DEFAULT_ROUTE_TYPE,
    ) -> dict[tuple[str, str], int]:
        """真实路由时长矩阵（分钟）。

        高德距离接口的 destination 只接受一个坐标，所以是「全部起点 → 单个终点」一次，
        N 个景点共 N 次调用，而不是 N² 次。origins 必须用竖线分隔，坐标转换接口返回的
        是分号分隔，直接透传会 INVALID_PARAMS。默认公交口径（type=3）。
        """
        if route_type not in {"0", "1", "2", "3", "4", "5"}:
            raise AmapError(f"未知的高德距离 type={route_type!r}")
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
                    "type": route_type,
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

    def transit_duration(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        city: str,
    ) -> int | None:
        """真实公交/地铁路换乘时长（分钟，向上取整）。

        用 /v3/direction/transit/integrated 的 strategy=0（最快捷），取换乘方案里的
        最短 duration。数据来自高德返回的真实线路，不做任何距离/速度估算。
        duration 单位是秒；自驾/步行接口在本 Key 上要么偏乐观要么降级，故不用。
        查不到换乘方案返回 None，由调用方标注"未获取"，不猜值。
        """
        data = self._get(
            "/direction/transit/integrated",
            {
                "origin": f"{origin[0]},{origin[1]}",
                "destination": f"{destination[0]},{destination[1]}",
                "city": city,
                "strategy": "0",
            },
        )
        transits = (data.get("route") or {}).get("transits") or []
        durations = [
            int(t["duration"]) for t in transits if t.get("duration") not in (None, "")
        ]
        if not durations:
            return None
        seconds = min(durations)
        return max(1, -(-seconds // 60))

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
