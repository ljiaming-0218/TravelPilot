from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_ENV_PATH = Path(__file__).resolve().parents[3] / ".env"

# 铁路工具在 cmcp 入口，与航班工具（ai.variflight.com）是两个站点。
# 实测结论见 AGENTS.md：两个入口是否共用同一 key 待核实。
TRAIN_MCP_URL = "https://cmcp.variflight.com/api/v1/mcp/data"
FLIGHT_MCP_URL = "https://ai.variflight.com/api/v1/mcp/data"


class VariFlightError(RuntimeError):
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


class VariFlightClient:
    """飞常准 MCP 的最小封装。只做真实调用，票价不缓存。"""

    def __init__(self, key: str | None = None) -> None:
        self.key = key or os.environ.get("VARIFLIGHT_API_KEY") or read_env().get("VARIFLIGHT_API_KEY", "")
        if not self.key:
            raise VariFlightError("缺少 VARIFLIGHT_API_KEY，请先在 .env 中配置")

    def _call(self, url: str, tool: str, arguments: dict) -> dict:
        payload = json.dumps({"tool": tool, "arguments": arguments}).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "X-VARIFLIGHT-KEY": self.key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:300]
            raise VariFlightError(f"飞常准接口失败：HTTP {exc.code} | {body}") from exc
        except urllib.error.URLError as exc:
            raise VariFlightError(f"飞常准接口不可达：{exc.reason}") from exc

    def search_direct_trains(
        self,
        dep_date: str,
        dep_city: str,
        arr_city: str,
        dep_stations: list[str] | None = None,
        arr_stations: list[str] | None = None,
    ) -> dict:
        """国内直达火车查询。返回车次列表；票价与余票要再调 trainDetail。

        飞常准的分工是：这里出车次快照，trainDetail 出坐席/票价/余票。
        余票与票价不缓存，每次都要现查。
        """
        arguments = {"depDate": dep_date, "depCityName": dep_city, "arrCityName": arr_city}
        if dep_stations:
            arguments["depStationNames"] = dep_stations
        if arr_stations:
            arguments["arrStationNames"] = arr_stations
        return self._call(TRAIN_MCP_URL, "domesticDirectTrainSearch", arguments)

    def train_detail(
        self,
        train_no: str,
        dep_date: str,
        dep_station_code: str,
        arr_station_code: str,
    ) -> dict:
        """车次的坐席、票价、余票。车次与站点代码必须取自实际搜索结果。"""
        return self._call(
            TRAIN_MCP_URL,
            "trainDetail",
            {
                "trainNo": train_no,
                "depDate": dep_date,
                "depStationCode": dep_station_code,
                "arrStationCode": arr_station_code,
            },
        )

    def search_flights(self, dep_city: str, arr_city: str, dep_date: str) -> dict:
        """两城之间在售航班的结构化票价。城市用 depcity/arrcity，机场用 dep/arr，同侧不混用。"""
        return self._call(
            FLIGHT_MCP_URL,
            "getFlightPriceByCities",
            {"dep_city": dep_city, "arr_city": arr_city, "dep_date": dep_date},
        )
