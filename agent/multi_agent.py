"""多 Agent 编排：Planner → Worker → Aggregator → Reviewer。

对应课程 10 的“生成—评审”循环（去 langgraph 版），落实 Phase 5 完成标准：
- 审查不通过时不提交结果：评审未通过则返回占位，不泄漏 Worker 草稿；
- 每次循环都受 max_attempts / max_steps 限制，防止无限循环与预算耗尽。

不修改现有流水线：Worker 直接复用 RagAssistant.ask（已含检索/安全/审计），
Reviewer 复用 evaluation 里的评分器，Planner 默认是确定性拆分（LLM 规划器可注入）。
"""

from __future__ import annotations

from dataclasses import dataclass

from apps.rag_assistant import RagAssistant
from core.models import DECISION_ANSWER, DECISION_DEGRADE, Citation, RagAnswer
from evaluation.evaluator import EvaluationResult
from security_common import AuditLog, Principal, RequestContext

# 评审未通过时对外返回的占位文本，刻意不包含 Worker 草稿内容。
REJECT_PLACEHOLDER = "审查未通过，结果不予提交。"


class Planner:
    """默认规划器：把问题原样作为单一子任务。可被注入对象替换。"""

    def split(self, question: str) -> list[str]:
        if not isinstance(question, str) or not question.strip():
            return []
        return [question]


@dataclass(frozen=True)
class AgentResult:
    """多 Agent 编排的最终对外结果。submitted 为假时草稿不会出现在 answer 里。"""

    question: str
    answer: str
    decision: str
    citations: tuple[Citation, ...]
    score: int
    feedback: str
    attempts: int
    submitted: bool
    sub_answers: tuple[RagAnswer, ...] = ()


class ReviewOrchestrator:
    """生成—评审循环：通过才提交，否则重试到上限后拒绝。"""

    def __init__(
        self,
        assistant: RagAssistant,
        evaluator,
        *,
        planner: Planner | None = None,
        max_attempts: int = 3,
        max_steps: int = 8,
        audit_log: AuditLog | None = None,
    ):
        self.assistant = assistant
        self.evaluator = evaluator
        self.planner = planner or Planner()
        self.max_attempts = max(1, int(max_attempts))
        self.max_steps = max(1, int(max_steps))
        self.audit = audit_log

    def _emit(self, principal: Principal, action: str, reason: str) -> None:
        if self.audit is None:
            return
        self.audit.emit(RequestContext(principal=principal), "multi_agent", action, reason)

    @staticmethod
    def _aggregate(answers: list[RagAnswer]) -> tuple[str, tuple[Citation, ...]]:
        """合并多个子答案：拼接正文、合并引用。"""
        texts: list[str] = []
        citations: list[Citation] = []
        for answer in answers:
            if answer.answer:
                texts.append(answer.answer)
            citations.extend(answer.citations)
        return "\n\n".join(texts), tuple(citations)

    def run(
        self,
        question: str,
        principal: Principal,
        conversation: str = "default",
    ) -> AgentResult:
        sub_questions = self.planner.split(question)
        if not sub_questions:
            self._emit(principal, "reject", "empty_question")
            return AgentResult(
                question=question,
                answer=REJECT_PLACEHOLDER,
                decision=DECISION_DEGRADE,
                citations=(),
                score=0,
                feedback="空问题",
                attempts=0,
                submitted=False,
            )

        worker_calls = 0
        last_eval: EvaluationResult | None = None
        last_subs: tuple[RagAnswer, ...] = ()
        attempts_done = 0

        for attempt in range(1, self.max_attempts + 1):
            attempts_done = attempt
            sub_answers: list[RagAnswer] = []
            for sub in sub_questions:
                if worker_calls >= self.max_steps:
                    break
                sub_answers.append(self.assistant.ask(sub, principal, conversation))
                worker_calls += 1
            if not sub_answers:
                break

            last_subs = tuple(sub_answers)
            draft, citations = self._aggregate(sub_answers)
            evaluation = self.evaluator.evaluate(question, draft, citations)
            last_eval = evaluation
            self._emit(principal, "review", f"attempt={attempt} score={evaluation.score}")

            if evaluation.passed:
                self._emit(principal, "submit", f"score={evaluation.score}")
                return AgentResult(
                    question=question,
                    answer=draft,
                    decision=DECISION_ANSWER,
                    citations=citations,
                    score=evaluation.score,
                    feedback=evaluation.feedback,
                    attempts=attempts_done,
                    submitted=True,
                    sub_answers=last_subs,
                )
            # 评审未通过：不提交草稿，进入下一轮重试

        # 用尽重试次数或预算：不提交草稿，返回占位
        if last_eval is None:
            score = 0
            feedback = "未产生可用评审结果"
        else:
            score = last_eval.score
            feedback = last_eval.feedback
        self._emit(principal, "reject", f"score={score}")
        return AgentResult(
            question=question,
            answer=REJECT_PLACEHOLDER,
            decision=DECISION_DEGRADE,
            citations=(),
            score=score,
            feedback=feedback,
            attempts=attempts_done,
            submitted=False,
            sub_answers=last_subs,
        )
