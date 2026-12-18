"""短期记忆（short-term memory）：滑动窗口 + 摘要槽位。

设计（来自课程 19）：
- 会话只保留最近 N 轮原文，保证近期信息的精度；
- 被挤出窗口的消息由压缩器 summarizer 压进摘要，远期信息不直接丢；
- 本类不直接依赖模型：summarizer 由调用方注入，缺省用规则拼接（降级），
  保证无密钥时程序仍能跑。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

SUMMARY_PREFIX = "（历史摘要）"


@dataclass(frozen=True)
class Turn:
    """一轮对话：角色 + 文本。"""

    role: str
    text: str


def rule_summarize(overflow: list[Turn], existing_summary: str) -> str:
    """缺省压缩器：没有模型时，把溢出消息用分号拼进摘要，不丢信息。"""
    parts: list[str] = []
    if existing_summary:
        parts.append(existing_summary)
    for turn in overflow:
        parts.append(turn.text)
    return "；".join(parts)


class ShortTermMemory:
    """滑动窗口记忆：recent 原文 + summary 摘要。"""

    def __init__(
        self,
        window_size: int = 6,
        summarizer: Callable[[list[Turn], str], str] | None = None,
    ):
        self.window_size = max(1, int(window_size))
        self.summarizer = summarizer or rule_summarize
        self.messages: list[Turn] = []
        self.summary = ""

    def add(self, role: str, text: str) -> list[Turn]:
        """追加一轮，返回被挤出窗口的消息（可能为空）。"""
        self.messages.append(Turn(role=role, text=text))
        overflow: list[Turn] = []
        while len(self.messages) > self.window_size:
            overflow.append(self.messages.pop(0))
        if overflow:
            self.summary = self.summarizer(overflow, self.summary)
        return overflow

    def char_count(self) -> int:
        total = len(self.summary)
        for turn in self.messages:
            total += len(turn.text)
        return total

    def build_context(self) -> str:
        """拼成可供生成使用的短期上下文文本。"""
        lines: list[str] = []
        if self.summary:
            lines.append(SUMMARY_PREFIX + self.summary)
        for turn in self.messages:
            lines.append(f"{turn.role}：{turn.text}")
        return "\n".join(lines)

    def clear(self) -> None:
        self.messages = []
        self.summary = ""
