from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from app.agents.hotel_agent import HotelLead

DEFAULT_ENV_PATH = Path(__file__).resolve().parents[3] / ".env"
SEARCH_URL = "https://api.tavily.com/search"

# 只做线索不做价格：搜索结果里的数字一律不进模型。
MAX_RESULTS = 8


class TavilyError(RuntimeError):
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


class TavilyClient:
    """Tavily 搜索的最小封装。只取线索，**不解析价格**。

    外发字段只有搜索关键词（城市、区域、住宿类型），不含预算、偏好、过敏/忌口。
    """

    def __init__(self, key: str | None = None) -> None:
        self.key = key or os.environ.get("TAVILY_API_KEY") or read_env().get("TAVILY_API_KEY", "")
        if not self.key:
            raise TavilyError("缺少 TAVILY_API_KEY，请先在 .env 中配置")

    def search(self, query: str, max_results: int = MAX_RESULTS) -> list[dict]:
        payload = json.dumps(
            {
                "query": query,
                "search_depth": "basic",
                "max_results": max_results,
                "include_answer": False,
                "include_raw_content": False,
                "include_images": False,
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            SEARCH_URL,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:300]
            raise TavilyError(f"Tavily 接口失败：HTTP {exc.code} | {body}") from exc
        except urllib.error.URLError as exc:
            raise TavilyError(f"Tavily 接口不可达：{exc.reason}") from exc
        return data.get("results") or []

    def hotel_leads(self, query: str) -> list[HotelLead]:
        """把搜索结果转成线索。价格字段在模型层就不存在，摘要里的数字不会被当成报价。"""
        leads: list[HotelLead] = []
        for item in self.search(query):
            url = item.get("url") or ""
            if not url.startswith("https://"):
                continue
            title = (item.get("title") or "").strip()
            if not title:
                continue
            leads.append(
                HotelLead(
                    name=title,
                    area="",
                    source_url=url,
                    snippet=(item.get("content") or "")[:200],
                )
            )
        return leads
