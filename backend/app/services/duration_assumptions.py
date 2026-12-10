"""建议时长的规划假设层。

景点库只放有来源的事实；这里放拿不到事实时的显式假设，排线时临时注入，
不写回景点库、不进预算、不当作事实展示。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app.models.poi import UNVERIFIED, Poi

PATH = Path(__file__).resolve().parents[2] / "data" / "duration_assumptions.json"
DEFAULT_HOURS = 2.0


@dataclass(frozen=True)
class DurationAssumption:
    hours: float
    basis: str


def load_assumptions(path: Path | str = PATH) -> dict[str, DurationAssumption]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return {
        poi_id: DurationAssumption(hours=float(item["hours"]), basis=item["basis"])
        for poi_id, item in raw["assumptions"].items()
    }


def planning_duration(
    poi: Poi,
    assumptions: dict[str, DurationAssumption] | None = None,
    default_hours: float = DEFAULT_HOURS,
) -> tuple[str, str | None]:
    """返回 (注入排线的时长字符串, 需要写进 notes 的说明或 None)。

    官网已给建议时长时原样返回，不套假设；经验值与未获取才套假设并标注原因。
    """
    text = poi.suggested_duration_hours
    unverified = UNVERIFIED in text
    empirical = "经验值" in text
    if not unverified and not empirical:
        return text, None

    table = assumptions if assumptions is not None else load_assumptions()
    assumption = table.get(poi.id)
    hours = assumption.hours if assumption else default_hours
    basis = assumption.basis if assumption else "缺少该景点的规划假设，使用统一默认值"
    label = f"{hours:g} 小时（规划假设，非官方建议时长）"
    if empirical:
        note = f"{poi.name} 建议时长是经验值而非官方数据，按 {label} 排线（{basis}）"
    else:
        note = f"{poi.name} 建议时长未获取，按 {label} 排线（{basis}）"
    return label, note
