from __future__ import annotations

import json
import os
import re
from typing import Any

DEFAULT_TIMEOUT = 20.0

_CODE_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class LlmClient:
    """OpenAI 兼容客户端。任何失败都返回 None，由调用方降级，不抛异常。

    模型 ID 只从环境变量读：魔搭上的模型会下线，写死等于埋雷。
    """

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        timeout: float = DEFAULT_TIMEOUT,
        client: Any | None = None,
    ) -> None:
        self.model = model
        if client is None:
            from openai import OpenAI

            client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout)
        self._client = client

    @classmethod
    def from_env(cls) -> "LlmClient | None":
        api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        base_url = os.environ.get("DEEPSEEK_BASE_URL", "").strip()
        model = os.environ.get("DEEPSEEK_MODEL", "").strip()
        if not (api_key and base_url and model):
            return None
        return cls(api_key=api_key, base_url=base_url, model=model)

    def complete_json(self, system: str, user: str) -> dict | None:
        """要求模型只回 JSON 对象。解析不出对象就当没拿到，不做任何猜测。"""
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=0,
            )
            content = response.choices[0].message.content
        except Exception:
            return None

        if not content or not content.strip():
            return None
        try:
            data = json.loads(_CODE_FENCE.sub("", content).strip())
        except ValueError:
            return None
        return data if isinstance(data, dict) else None
