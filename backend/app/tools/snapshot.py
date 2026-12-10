from __future__ import annotations

import json
from pathlib import Path

from app.models.poi import Poi

SNAPSHOT_DIR = Path(__file__).resolve().parents[2] / "data" / "snapshot"
POI_SNAPSHOT = SNAPSHOT_DIR / "chengdu_poi_amap.json"
MATRIX_SNAPSHOT = SNAPSHOT_DIR / "commute_matrix.json"


def load_snapshot_pois(path: Path | str = POI_SNAPSHOT) -> list[Poi]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return [Poi.model_validate(item) for item in raw["pois"]]


def load_snapshot_matrix(path: Path | str = MATRIX_SNAPSHOT) -> dict[tuple[str, str], int]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    matrix: dict[tuple[str, str], int] = {}
    for key, minutes in raw["matrix"].items():
        origin, destination = key.split("->")
        matrix[(origin, destination)] = int(minutes)
    return matrix


def snapshot_available() -> bool:
    return POI_SNAPSHOT.exists() and MATRIX_SNAPSHOT.exists()
