"""DeepSeek 客户端封装。

设计原则：客户端不可用或调用失败时一律返回 None，
由上层决定“拒答”还是“降级为原文摘录”，绝不让异常冒出去中断程序。
"""

from __future__ import annotations

import config
from openai import OpenAI


class LlmClient:
    def __init__(self, model: str | None = None, timeout: float | None = None):
        self.model = model or config.DEFAULT_MODEL
        key = config.api_key()
        self._client = (
            OpenAI(
                api_key=key,
                base_url=config.BASE_URL,
                timeout=timeout or config.REQUEST_TIMEOUT,
            )
            if key
            else None
        )

    def available(self) -> bool:
        """是否具备调用条件（仅看密钥，不探测网络）。"""
        return self._client is not None

    def chat(
        self,
        system: str,
        user: str,
        *,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> str | None:
        """发送一次对话；失败返回 None。"""
        if self._client is None:
            return None
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=temperature,
                max_tokens=max_tokens or config.MAX_OUTPUT_TOKENS,
            )
            return response.choices[0].message.content or None
        except Exception:
            return None

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
