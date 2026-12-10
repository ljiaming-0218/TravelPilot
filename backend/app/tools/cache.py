from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any

DEFAULT_CACHE_PATH = Path(__file__).resolve().parents[2] / "data" / "cache.json"

# 缓存分级：静态事实缓存数月，通勤矩阵缓存 7 天。
# 票价与余票**不在表里**——它们不是「TTL 短」，而是根本不缓存。
TTL: dict[str, datetime.timedelta] = {
    "poi_static": datetime.timedelta(days=180),
    "commute_matrix": datetime.timedelta(days=7),
}


def intra_cluster_pairs(clusters: list[list[str]]) -> list[tuple[str, str]]:
    """只算同一分区内的有向点对。

    降量的核心：跨区不查。A→B 与 B→A 时长不同，所以两个方向都要保留。
    """
    pairs: list[tuple[str, str]] = []
    for cluster in clusters:
        for origin in cluster:
            for destination in cluster:
                if origin != destination:
                    pairs.append((origin, destination))
    return pairs


class CacheStore:
    """按类别分级的本地缓存。票价类写入直接报错，不靠调用方自觉。"""

    def __init__(self, path: Path | str = DEFAULT_CACHE_PATH) -> None:
        self.path = Path(path)
        self.entries: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self.entries = raw.get("entries", {})
            except (json.JSONDecodeError, OSError):
                self.entries = {}

    def _key(self, category: str, key: str) -> str:
        return f"{category}::{key}"

    def get(self, category: str, key: str) -> Any | None:
        entry = self.entries.get(self._key(category, key))
        if entry is None:
            return None
        if category not in TTL:
            return None
        stored_at = datetime.datetime.fromisoformat(entry["stored_at"])
        if stored_at.tzinfo is None:
            stored_at = stored_at.replace(tzinfo=datetime.timezone.utc)
        if datetime.datetime.now(datetime.timezone.utc) - stored_at > TTL[category]:
            return None
        return entry["value"]

    def put(
        self,
        category: str,
        key: str,
        value: Any,
        now: datetime.datetime | None = None,
    ) -> None:
        if category not in TTL:
            raise ValueError(
                f"类别 {category!r} 不允许缓存；只有 {sorted(TTL)} 可缓存，票价与余票永不缓存"
            )
        stamp = now or datetime.datetime.now(datetime.timezone.utc)
        self.entries[self._key(category, key)] = {
            "stored_at": stamp.isoformat(),
            "value": value,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"entries": self.entries}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
