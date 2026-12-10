from __future__ import annotations

import importlib
import os
from pathlib import Path

from app import config
from app.tools.llm import LlmClient


def test_reads_key_value_pairs(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("DEEPSEEK_MODEL=abc\nDEEPSEEK_BASE_URL=https://x/v1/\n", encoding="utf-8")
    environ: dict[str, str] = {}
    assert config.load_env_file(env, environ) == {
        "DEEPSEEK_MODEL": "abc",
        "DEEPSEEK_BASE_URL": "https://x/v1/",
    }
    assert environ["DEEPSEEK_MODEL"] == "abc"


def test_skips_comments_blank_lines_and_malformed(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("# 注释\n\nA=1\n没有等号的行\nB=2\n", encoding="utf-8")
    environ: dict[str, str] = {}
    assert config.load_env_file(env, environ) == {"A": "1", "B": "2"}


def test_strips_export_prefix_and_quotes(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("export A=1\nB=\"two\"\nC='three'\n", encoding="utf-8")
    environ: dict[str, str] = {}
    assert config.load_env_file(env, environ) == {"A": "1", "B": "two", "C": "three"}


def test_existing_environment_wins(tmp_path: Path) -> None:
    """真实环境变量优先于 .env，否则部署时改不动配置。"""
    env = tmp_path / ".env"
    env.write_text("A=from_file\n", encoding="utf-8")
    environ = {"A": "from_shell"}
    assert config.load_env_file(env, environ) == {}
    assert environ["A"] == "from_shell"


def test_missing_file_is_not_an_error(tmp_path: Path) -> None:
    """无 .env 时必须静默跳过：离线演示没有 key 也要能起服务。"""
    environ: dict[str, str] = {}
    assert config.load_env_file(tmp_path / "nope.env", environ) == {}
    assert environ == {}


def test_env_path_is_project_root() -> None:
    assert config.ENV_PATH.name == ".env"
    assert (config.ENV_PATH.parent / "backend" / "app" / "main.py").exists()


def test_llm_client_is_built_after_loading_env(tmp_path: Path, monkeypatch) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "DEEPSEEK_API_KEY=sk-test\nDEEPSEEK_BASE_URL=https://x/v1/\nDEEPSEEK_MODEL=m\n",
        encoding="utf-8",
    )
    for name in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL"):
        monkeypatch.delenv(name, raising=False)
    config.load_env_file(env, os.environ)
    client = LlmClient.from_env()
    assert client is not None
    assert client.model == "m"


def test_main_loads_env_file_on_import(monkeypatch) -> None:
    """回归锁：uvicorn 启动时不加载 .env，页面就永远拿不到 LLM。"""
    calls: list[Path] = []
    import app.main

    importlib.reload(app.main)
    monkeypatch.setattr(config, "load_env_file", lambda path, environ=None: calls.append(path) or {})
    importlib.reload(app.main)
    assert calls == [config.ENV_PATH]
