"""Phase 5 测试：多 Agent 编排 + 结构化评分。

不联网：Worker 用 StubLlm 喂合法引用，评审器用桩对象或可解析 JSON。
覆盖完成标准：审查不通过不提交；评分可结构化输出。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from agent.multi_agent import (
    REJECT_PLACEHOLDER,
    AgentResult,
    Planner,
    ReviewOrchestrator,
)
from apps.rag_assistant import RagAssistant
from evaluation.evaluator import EvaluationResult, LlmScoreEvaluator
from security_common import AuditLog, demo_principal
from test_pipeline import StubLlm, build_index, first_safe_chunk_id


DRAFT_MARKER = "DRAFT_ANSWER_XYZ_7788"


class CitingLlm:
    """按问题返回带合法引用的 JSON，模拟 Worker 模型。"""

    def __init__(self, answer_by_question: dict[str, tuple[str, str]]):
        self.map = answer_by_question
        self.calls: list[tuple[str, str]] = []

    def chat(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        question = user
        try:
            question = json.loads(user).get("question", user)
        except (json.JSONDecodeError, AttributeError):
            pass
        for key, (answer_text, chunk_id) in self.map.items():
            if key in question:
                return json.dumps(
                    {"answer": answer_text, "citations": [{"chunk_id": chunk_id, "quote": "q"}]},
                    ensure_ascii=False,
                )
        return json.dumps({"answer": "默认草稿", "citations": []}, ensure_ascii=False)


class FixedPlanner:
    """返回固定子问题清单的规划器。"""

    def __init__(self, sub_questions: list[str]):
        self.subs = list(sub_questions)

    def split(self, question: str) -> list[str]:
        return list(self.subs)


class CountingAssistant:
    """包裹 RagAssistant，统计 ask 调用次数。"""

    def __init__(self, assistant: RagAssistant):
        self.inner = assistant
        self.calls = 0

    def ask(self, question: str, principal, conversation: str = "default"):
        self.calls += 1
        return self.inner.ask(question, principal, conversation)


class StubEvaluator:
    """可配置通过/失败的评审器桩。"""

    def __init__(self, passed: bool, score: int = 4, feedback: str = "ok"):
        self.passed = passed
        self.score = score
        self.feedback = feedback
        self.calls = 0

    def evaluate(self, question: str, answer: str, citations: tuple = ()) -> EvaluationResult:
        self.calls += 1
        return EvaluationResult(self.score, self.passed, self.feedback)


class MultiAgentTest(unittest.TestCase):
    def setUp(self):
        self.index = build_index()
        self.alice = demo_principal("alice", "school-a")
        self.list_id = first_safe_chunk_id(self.index, "Python 列表", self.alice)
        self.course_id = first_safe_chunk_id(self.index, "课程安排", self.alice)
        self.audit_path = os.path.join(
            tempfile.gettempdir(), f"phase5_audit_{id(self)}.sqlite3"
        )
        self.audit = AuditLog(self.audit_path, b"test-audit-key")

    def tearDown(self):
        try:
            os.remove(self.audit_path)
        except OSError:
            pass

    def _assistant(self, llm) -> RagAssistant:
        return RagAssistant(self.index, llm=llm, audit_log=None)

    # ---------------------------------------------- 完成标准 1：不提交
    def test_review_pass_submits_result(self):
        llm = StubLlm(
            response=json.dumps(
                {"answer": DRAFT_MARKER, "citations": [{"chunk_id": self.list_id, "quote": "q"}]},
                ensure_ascii=False,
            )
        )
        assistant = self._assistant(llm)
        orchestrator = ReviewOrchestrator(assistant, StubEvaluator(True, 5, "通过"))
        result = orchestrator.run("Python 列表", self.alice)

        self.assertTrue(result.submitted)
        self.assertEqual(result.decision, "answer")
        self.assertIn(DRAFT_MARKER, result.answer)
        self.assertEqual(result.score, 5)

    def test_review_reject_does_not_submit_or_leak(self):
        llm = StubLlm(
            response=json.dumps(
                {"answer": DRAFT_MARKER, "citations": [{"chunk_id": self.list_id, "quote": "q"}]},
                ensure_ascii=False,
            )
        )
        assistant = self._assistant(llm)
        orchestrator = ReviewOrchestrator(
            assistant, StubEvaluator(False, 2, "需改进"), max_attempts=1
        )
        result = orchestrator.run("Python 列表", self.alice)

        self.assertFalse(result.submitted)
        self.assertEqual(result.answer, REJECT_PLACEHOLDER)
        self.assertNotIn(DRAFT_MARKER, result.answer)
        self.assertEqual(result.citations, ())
        self.assertEqual(result.decision, "degrade")

    def test_max_attempts_stops_loop(self):
        llm = StubLlm(
            response=json.dumps(
                {"answer": DRAFT_MARKER, "citations": [{"chunk_id": self.list_id, "quote": "q"}]},
                ensure_ascii=False,
            )
        )
        counting = CountingAssistant(self._assistant(llm))
        evaluator = StubEvaluator(False, 2)
        orchestrator = ReviewOrchestrator(counting, evaluator, max_attempts=3)
        result = orchestrator.run("Python 列表", self.alice)

        self.assertFalse(result.submitted)
        self.assertEqual(result.attempts, 3)
        self.assertEqual(evaluator.calls, 3)
        self.assertEqual(counting.calls, 3)

    def test_empty_question_rejected(self):
        orchestrator = ReviewOrchestrator(
            self._assistant(StubLlm(response="x")), StubEvaluator(True)
        )
        result = orchestrator.run("   ", self.alice)
        self.assertFalse(result.submitted)
        self.assertEqual(result.attempts, 0)

    # ---------------------------------------------- 聚合与预算
    def test_aggregator_combines_sub_answers(self):
        llm = CitingLlm(
            {
                "Python 列表": ("子答案A_LIST", self.list_id),
                "课程安排": ("子答案B_COURSE", self.course_id),
            }
        )
        assistant = self._assistant(llm)
        orchestrator = ReviewOrchestrator(
            assistant,
            StubEvaluator(True, 5),
            planner=FixedPlanner(["Python 列表", "课程安排"]),
        )
        result = orchestrator.run("综合问题", self.alice)

        self.assertTrue(result.submitted)
        self.assertIn("子答案A_LIST", result.answer)
        self.assertIn("子答案B_COURSE", result.answer)
        self.assertEqual(len(result.citations), 2)

    def test_budget_max_steps_limits_worker_calls(self):
        llm = CitingLlm(
            {
                "Python 列表": ("子答案A_LIST", self.list_id),
                "课程安排": ("子答案B_COURSE", self.course_id),
            }
        )
        counting = CountingAssistant(self._assistant(llm))
        orchestrator = ReviewOrchestrator(
            counting,
            StubEvaluator(True, 5),
            planner=FixedPlanner(["Python 列表", "课程安排"]),
            max_steps=1,
        )
        result = orchestrator.run("综合问题", self.alice)

        self.assertEqual(counting.calls, 1)
        self.assertTrue(result.submitted)

    # ---------------------------------------------- 完成标准 2：结构化评分
    def test_structured_score_output(self):
        evaluator = LlmScoreEvaluator(
            llm=StubLlm(response='{"score": 5, "feedback": "紧扣问题"}')
        )
        result = evaluator.evaluate("问题", "一个答案", ())
        self.assertEqual(result.score, 5)
        self.assertTrue(result.passed)
        self.assertEqual(result.feedback, "紧扣问题")
        self.assertTrue(result.criteria)

    def test_low_score_does_not_pass(self):
        evaluator = LlmScoreEvaluator(
            llm=StubLlm(response='{"score": 2, "feedback": "偏题"}'),
            passing_score=4,
        )
        result = evaluator.evaluate("问题", "答案", ())
        self.assertEqual(result.score, 2)
        self.assertFalse(result.passed)

    def test_unparseable_eval_fails_safe(self):
        evaluator = LlmScoreEvaluator(llm=StubLlm(response="这不是 JSON"))
        result = evaluator.evaluate("问题", "答案", ())
        self.assertFalse(result.passed)
        self.assertEqual(result.score, 0)

    def test_llm_unavailable_fails_safe(self):
        evaluator = LlmScoreEvaluator(llm=StubLlm(fail=True))
        result = evaluator.evaluate("问题", "答案", ())
        self.assertFalse(result.passed)
        self.assertEqual(result.score, 0)

    def test_score_clamped_to_range(self):
        evaluator = LlmScoreEvaluator(
            llm=StubLlm(response='{"score": 99, "feedback": "x"}')
        )
        result = evaluator.evaluate("问题", "答案", ())
        self.assertEqual(result.score, 5)


if __name__ == "__main__":
    unittest.main()
