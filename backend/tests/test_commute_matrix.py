from __future__ import annotations

import json
from pathlib import Path

from app.tools.snapshot import MATRIX_SNAPSHOT

RAW = json.loads(MATRIX_SNAPSHOT.read_text(encoding="utf-8"))


def test_matrix_uses_real_transit_source() -> None:
    """通勤矩阵必须来自真实公交换乘接口，不能是驾车或纯公交直线折算。"""
    assert "transit/integrated" in RAW["source"]
    assert "strategy=0" in RAW["route_type"]
    assert "分钟" == RAW["unit"]


def test_matrix_has_no_absurd_commute() -> None:
    """真实换乘不会给出 10 小时以上的市内通勤（纯公交 type=3 曾有 16 小时荒谬值）。"""
    values = list(RAW["matrix"].values())
    assert values
    assert max(values) < 300  # 5 小时作为荒谬值上限
    median = sorted(values)[len(values) // 2]
    assert median <= 90  # 中位数应为真实市内通勤量级，而非纯公交的 88+ 分钟


def test_matrix_is_complete() -> None:
    """18 个景点应有 306 条有向边，不允许大范围缺边。"""
    assert len(RAW["matrix"]) >= 300


def test_probe_note_records_why_not_driving() -> None:
    note = RAW.get("probe_note", "")
    assert "驾车" in note and "偏乐观" in note
    assert "transit/integrated" in note or "transit/integrated" in RAW.get("source", "")
