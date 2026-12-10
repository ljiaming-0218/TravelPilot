"""长期偏好：单一 JSON 存储，不搞多个数据库。

每条偏好带来源原文和时间，能被解释（写进行程单）。只记录用户明确表达过的
偏好，不从行为里推断、不猜。读取失败时返回空偏好，不影响主链路。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field

PREFERENCES_PATH = Path(__file__).resolve().parents[2] / "data" / "preferences.json"


class Preference(BaseModel):
    key: str
    value: str
    source_text: str
    recorded_at: str


class PreferenceStore(BaseModel):
    version: int = 1
    preferences: list[Preference] = Field(default_factory=list)

    def get(self, key: str) -> str | None:
        for pref in self.preferences:
            if pref.key == key:
                return pref.value
        return None

    def explain(self, key: str) -> str | None:
        for pref in self.preferences:
            if pref.key == key:
                return f"因为你说过{pref.source_text}，所以{pref.value}"
        return None


def load(path: Path | str = PREFERENCES_PATH) -> PreferenceStore:
    target = Path(path)
    if not target.exists():
        return PreferenceStore()
    try:
        return PreferenceStore.model_validate(json.loads(target.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, ValueError):
        return PreferenceStore()


def save(store: PreferenceStore, path: Path | str = PREFERENCES_PATH) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(store.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def remember(
    store: PreferenceStore,
    key: str,
    value: str,
    source_text: str,
    *,
    now: datetime | None = None,
) -> PreferenceStore:
    """记录一条偏好；同一 key 覆盖旧值，保留最新来源。"""
    timestamp = (now or datetime.now()).isoformat(timespec="seconds")
    remaining = [p for p in store.preferences if p.key != key]
    entry = Preference(
        key=key, value=value, source_text=source_text, recorded_at=timestamp
    )
    return store.model_copy(update={"preferences": remaining + [entry]})
