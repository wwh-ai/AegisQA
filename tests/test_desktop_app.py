"""桌面窗口的纯函数测试：只测文本整理，不创建窗口、不启动 mainloop。

窗口本身依赖图形环境，没有可断言的确定性输出；能稳定测的是它怎么把
RagAnswer 变成给人看的几行字，包括分数显示规则与多行引用的缩进。
"""

from __future__ import annotations

import unittest

from apps.desktop_app import citation_lines, decision_text, filtered_text, reason_text
from core.models import (
    DECISION_ANSWER,
    DECISION_DEGRADE,
    DECISION_REFUSE,
    Citation,
    RagAnswer,
)


def build_answer(
    decision: str = DECISION_ANSWER,
    citations: tuple[Citation, ...] = (),
    filtered: tuple[str, ...] = (),
    reason: str = "",
) -> RagAnswer:
    return RagAnswer(
        question="列表怎么追加元素？",
        answer="用 append 方法在末尾追加。",
        decision=decision,
        citations=citations,
        filtered_chunks=filtered,
        reason=reason,
    )


class DecisionTextTest(unittest.TestCase):
    """三种决策的标签与网页、命令行保持一致。"""

    def test_answer_label(self):
        self.assertEqual(decision_text(build_answer(DECISION_ANSWER)), "【已回答】")

    def test_refuse_label(self):
        self.assertEqual(decision_text(build_answer(DECISION_REFUSE)), "【已拒答】")

    def test_degrade_label(self):
        self.assertEqual(decision_text(build_answer(DECISION_DEGRADE)), "【降级为原文摘录】")


class ReasonTextTest(unittest.TestCase):
    def test_with_reason(self):
        answer = build_answer(reason="verified_citations")
        self.assertEqual(reason_text(answer), "原因：verified_citations")

    def test_without_reason(self):
        self.assertEqual(reason_text(build_answer()), "")


class CitationLinesTest(unittest.TestCase):
    """引用展示：有分数才显示分数，多行原文要缩进对齐。"""

    def test_no_citations(self):
        self.assertEqual(citation_lines(build_answer()), [])

    def test_citation_without_score(self):
        citation = Citation(chunk_id="python:1", title="Python 列表", quote="用 append 追加。")
        lines = citation_lines(build_answer(citations=(citation,)))
        self.assertEqual(lines[0], "[python:1] Python 列表")
        self.assertEqual(lines[1], "    用 append 追加。")

    def test_citation_with_score(self):
        citation = Citation(
            chunk_id="python:1",
            title="Python 列表",
            quote="用 append 追加。",
            score=0.83,
        )
        lines = citation_lines(build_answer(citations=(citation,)))
        self.assertIn("得分 0.83", lines[0])

    def test_multiline_quote_indented(self):
        citation = Citation(
            chunk_id="secret:1",
            title="命题安排",
            quote="第一行\n第二行",
        )
        lines = citation_lines(build_answer(citations=(citation,)))
        self.assertEqual(lines[1], "    第一行")
        self.assertEqual(lines[2], "    第二行")


class FilteredTextTest(unittest.TestCase):
    def test_with_filtered_chunks(self):
        answer = build_answer(filtered=("poison:1", "poison:2"))
        self.assertEqual(filtered_text(answer), "已隔离片段：poison:1、poison:2")

    def test_without_filtered_chunks(self):
        self.assertEqual(filtered_text(build_answer()), "")


if __name__ == "__main__":
    unittest.main()
