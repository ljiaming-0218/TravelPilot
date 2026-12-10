from __future__ import annotations

import os
from pathlib import Path
from typing import MutableMapping

ENV_PATH = Path(__file__).resolve().parents[2] / ".env"


def load_env_file(
    path: Path, environ: MutableMapping[str, str] | None = None
) -> dict[str, str]:
    """把 .env 的键值写进 environ，已存在的键不覆盖。返回实际写入的键。

    文件不存在不是错误：离线演示没有 key 也要能起服务。
    """
    target = os.environ if environ is None else environ
    if not path.is_file():
        return {}

    applied: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export ") :].strip()
        if not key or key in target:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        target[key] = value
        applied[key] = value
    return applied
