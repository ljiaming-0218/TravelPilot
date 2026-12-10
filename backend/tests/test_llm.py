from __future__ import annotations

import json

from app.tools.llm import LlmClient


class FakeCompletions:
    def __init__(self, content: str | None = None, error: Exception | None = None) -> None:
        self.content = content
        self.error = error
        self.kwargs: dict | None = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        if self.error is not None:
            raise self.error
        message = type("Message", (), {"content": self.content})()
        choice = type("Choice", (), {"message": message})()
        return type("Response", (), {"choices": [choice]})()


class FakeOpenAI:
    def __init__(self, content: str | None = None, error: Exception | None = None) -> None:
        self.completions = FakeCompletions(content, error)
        self.chat = type("Chat", (), {"completions": self.completions})()


def client(content: str | None = None, error: Exception | None = None) -> LlmClient:
    return LlmClient(
        api_key="k", base_url="https://example.invalid/v1/", model="m", client=FakeOpenAI(content, error)
    )


# --- 环境变量 ---------------------------------------------------------------


def test_from_env_returns_none_without_api_key(monkeypatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert LlmClient.from_env() is None


def test_from_env_returns_none_without_model(monkeypatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://example.invalid/v1/")
    monkeypatch.delenv("DEEPSEEK_MODEL", raising=False)
    assert LlmClient.from_env() is None


def test_from_env_reads_model_id_from_environment(monkeypatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://example.invalid/v1/")
    monkeypatch.setenv("DEEPSEEK_MODEL", "some/model")
    built = LlmClient.from_env()
    assert built is not None
    assert built.model == "some/model"


# --- 调用与降级 -------------------------------------------------------------


def test_complete_json_parses_json_object() -> None:
    assert client(content='{"traveler_type": "family_elder"}').complete_json("s", "u") == {
        "traveler_type": "family_elder"
    }


def test_complete_json_tolerates_code_fence() -> None:
    assert client(content='```json\n{"a": 1}\n```').complete_json("s", "u") == {"a": 1}


def test_complete_json_returns_none_on_transport_error() -> None:
    assert client(error=RuntimeError("网络不可达")).complete_json("s", "u") is None


def test_complete_json_returns_none_on_empty_content() -> None:
    assert client(content="").complete_json("s", "u") is None


def test_complete_json_returns_none_on_non_json_content() -> None:
    assert client(content="抱歉，我无法回答").complete_json("s", "u") is None


def test_complete_json_returns_none_on_non_object_json() -> None:
    assert client(content="[1, 2, 3]").complete_json("s", "u") is None


def test_complete_json_never_raises() -> None:
    for content in (None, "{", "null", "   "):
        assert client(content=content).complete_json("s", "u") is None


def test_complete_json_does_not_request_structured_output() -> None:
    """实测 response_format=json_object 会让该模型返回空内容，不能用。"""
    fake = FakeOpenAI(content="{}")
    built = LlmClient(api_key="k", base_url="https://example.invalid/v1/", model="m", client=fake)
    built.complete_json("s", "u")
    assert fake.completions.kwargs is not None
    assert "response_format" not in fake.completions.kwargs


def test_complete_json_uses_zero_temperature_for_reproducibility() -> None:
    fake = FakeOpenAI(content="{}")
    built = LlmClient(api_key="k", base_url="https://example.invalid/v1/", model="m", client=fake)
    built.complete_json("s", "u")
    assert fake.completions.kwargs is not None
    assert fake.completions.kwargs["temperature"] == 0


def test_complete_json_sends_system_and_user_messages() -> None:
    fake = FakeOpenAI(content="{}")
    built = LlmClient(api_key="k", base_url="https://example.invalid/v1/", model="m", client=fake)
    built.complete_json("系统提示", "用户原话")
    messages = fake.completions.kwargs["messages"]
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[0]["content"] == "系统提示"
    assert messages[1]["content"] == "用户原话"
