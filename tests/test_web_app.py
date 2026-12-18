"""网页入口测试：全离线，不监听端口，只测请求解析、响应转换与并发护栏。"""

from __future__ import annotations

import json
import time
import unittest
from threading import Event, Thread

from apps.limits import BoundedRunner, RateLimiter
from apps.web_app import (
    MAX_BODY_BYTES,
    MAX_QUESTION_CHARS,
    PAGE_HTML,
    answer_to_payload,
    extract_question,
    handle_ask,
)
from core.models import (
    DECISION_ANSWER,
    DECISION_DEGRADE,
    Citation,
    RagAnswer,
)
from security_common import demo_principal


class FakeAssistant:
    """假问答器：记录调用参数，返回预设结果，不碰网络。"""

    def __init__(self, answer: RagAnswer):
        self.answer = answer
        self.calls: list[tuple[str, object, str]] = []

    def ask(self, question, principal, conversation="default"):
        self.calls.append((question, principal, conversation))
        return self.answer


def build_answer() -> RagAnswer:
    """构造一个带引用的作答结果。"""
    citation = Citation(
        chunk_id="python:1",
        title="Python 列表",
        quote="列表可以用 append 方法在末尾追加元素。",
        score=0.83,
    )
    return RagAnswer(
        question="列表怎么追加元素？",
        answer="用 append 方法在末尾追加。",
        decision=DECISION_ANSWER,
        citations=(citation,),
        filtered_chunks=("poison:1",),
        reason="verified_citations",
    )


class ExtractQuestionTest(unittest.TestCase):
    """请求体解析：只认 question，其他一律当不存在。"""

    def test_normal_question(self):
        body = json.dumps({"question": "  列表怎么追加  "}).encode("utf-8")
        self.assertEqual(extract_question(body), "列表怎么追加")

    def test_not_json(self):
        with self.assertRaises(ValueError):
            extract_question(b"not json at all")

    def test_not_object(self):
        with self.assertRaises(ValueError):
            extract_question(b'["question"]')

    def test_missing_field(self):
        with self.assertRaises(ValueError):
            extract_question(json.dumps({"q": "缺少字段"}).encode("utf-8"))

    def test_empty_question(self):
        with self.assertRaises(ValueError):
            extract_question(json.dumps({"question": "   "}).encode("utf-8"))

    def test_too_long_question(self):
        long_question = "问" * (MAX_QUESTION_CHARS + 1)
        with self.assertRaises(ValueError):
            extract_question(json.dumps({"question": long_question}).encode("utf-8"))

    def test_oversized_body(self):
        body = b"x" * (MAX_BODY_BYTES + 1)
        with self.assertRaises(ValueError):
            extract_question(body)


class AnswerPayloadTest(unittest.TestCase):
    """响应转换：前端要的字段齐全，引用逐条变成字典。"""

    def test_payload_fields(self):
        payload = answer_to_payload(build_answer())
        self.assertEqual(payload["decision"], DECISION_ANSWER)
        self.assertEqual(payload["decision_label"], "已回答")
        self.assertEqual(payload["reason"], "verified_citations")
        self.assertEqual(payload["filtered_chunks"], ["poison:1"])
        self.assertEqual(len(payload["citations"]), 1)

        citation = payload["citations"][0]
        self.assertEqual(citation["chunk_id"], "python:1")
        self.assertEqual(citation["title"], "Python 列表")
        self.assertEqual(citation["score"], 0.83)

    def test_degrade_label(self):
        answer = RagAnswer(
            question="问题",
            answer="原文摘录",
            decision=DECISION_DEGRADE,
            reason="model_unavailable",
        )
        payload = answer_to_payload(answer)
        self.assertEqual(payload["decision_label"], "降级为原文摘录")
        self.assertEqual(payload["citations"], [])


class HandleAskTest(unittest.TestCase):
    """请求处理：状态码、身份来源、错误分支。"""

    def setUp(self):
        self.principal = demo_principal()
        self.assistant = FakeAssistant(build_answer())

    def test_success(self):
        body = json.dumps({"question": "列表怎么追加元素？"}).encode("utf-8")
        status, payload = handle_ask(self.assistant, self.principal, "web", body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["decision"], DECISION_ANSWER)

        self.assertEqual(len(self.assistant.calls), 1)
        question, principal, conversation = self.assistant.calls[0]
        self.assertEqual(question, "列表怎么追加元素？")
        self.assertEqual(conversation, "web")
        self.assertIs(principal, self.principal)

    def test_client_cannot_override_identity(self):
        """请求体里伪造 user / tenant 无效，身份只认服务端传入的那个。"""
        body = json.dumps(
            {"question": "生产令牌是多少", "user": "root", "tenant": "school-b"}
        ).encode("utf-8")
        status, _payload = handle_ask(self.assistant, self.principal, "web", body)
        self.assertEqual(status, 200)

        _question, principal, _conversation = self.assistant.calls[0]
        self.assertIs(principal, self.principal)
        self.assertEqual(principal.user, "alice")
        self.assertEqual(principal.tenant, "school-a")

    def test_bad_body_returns_400(self):
        status, payload = handle_ask(self.assistant, self.principal, "web", b"{oops")
        self.assertEqual(status, 400)
        self.assertIn("error", payload)
        self.assertEqual(self.assistant.calls, [])


class PageTest(unittest.TestCase):
    """页面自身的关键标记，防止改坏接口路径。"""

    def test_page_contains_api_and_form(self):
        self.assertIn("/api/ask", PAGE_HTML)
        self.assertIn('id="ask-form"', PAGE_HTML)
        self.assertIn('id="citations"', PAGE_HTML)
        self.assertIn("textContent", PAGE_HTML)

    def test_page_contains_identity_switch(self):
        """页面要有身份下拉，且名单来自服务端接口。"""
        self.assertIn('id="identity"', PAGE_HTML)
        self.assertIn("/api/identities", PAGE_HTML)

    def test_page_contains_login(self):
        """登录框、密码输入、退出登录都要在页面上。"""
        self.assertIn('id="login-form"', PAGE_HTML)
        self.assertIn('id="password"', PAGE_HTML)
        self.assertIn("/api/login", PAGE_HTML)
        self.assertIn("/api/logout", PAGE_HTML)

    def test_ask_request_does_not_carry_identity(self):
        """提问只发问题，身份来自会话 cookie，不由前端指定。"""
        self.assertIn("JSON.stringify({ question: question })", PAGE_HTML)


class FakeClock:
    """可手动推进的单调时钟，供限流测试使用。"""

    def __init__(self, start: float = 0.0):
        self.now = start

    def __call__(self) -> float:
        return self.now


def wait_pending(runner: BoundedRunner, target: int, timeout: float = 2.0) -> bool:
    """轮询等待在途任务数达到目标，避免用固定 sleep 造成偶发失败。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if runner.pending >= target:
            return True
        time.sleep(0.01)
    return False


class RateLimiterTest(unittest.TestCase):
    """令牌桶：突发次数用完就拒绝，时间过去会回补。"""

    def test_burst_then_reject(self):
        limiter = RateLimiter(capacity=2, refill_per_second=0.0, clock=FakeClock())
        self.assertTrue(limiter.allow("127.0.0.1"))
        self.assertTrue(limiter.allow("127.0.0.1"))
        self.assertFalse(limiter.allow("127.0.0.1"))

    def test_refill_after_time(self):
        clock = FakeClock()
        limiter = RateLimiter(capacity=1, refill_per_second=1.0, clock=clock)
        self.assertTrue(limiter.allow("127.0.0.1"))
        self.assertFalse(limiter.allow("127.0.0.1"))

        clock.now = 1.0
        self.assertTrue(limiter.allow("127.0.0.1"))

    def test_keys_are_independent(self):
        limiter = RateLimiter(capacity=1, refill_per_second=0.0, clock=FakeClock())
        self.assertTrue(limiter.allow("10.0.0.1"))
        self.assertFalse(limiter.allow("10.0.0.1"))
        self.assertTrue(limiter.allow("10.0.0.2"))


class BoundedRunnerTest(unittest.TestCase):
    """有界执行器：正常返回、超时 504、排队满 503。"""

    def test_run_returns_task_result(self):
        runner = BoundedRunner(max_workers=1, max_pending=1, timeout=2.0)

        def task():
            return 200, {"ok": True}

        self.assertEqual(runner.run(task), (200, {"ok": True}))
        runner.shutdown()

    def test_timeout_returns_504(self):
        runner = BoundedRunner(max_workers=1, max_pending=2, timeout=0.05)
        release = Event()

        def slow_task():
            release.wait(1.0)
            return 200, {"ok": True}

        try:
            status, payload = runner.run(slow_task)
            self.assertEqual(status, 504)
            self.assertIn("error", payload)
        finally:
            release.set()
            runner.shutdown()

    def test_busy_returns_503(self):
        runner = BoundedRunner(max_workers=1, max_pending=1, timeout=3.0)
        release = Event()
        results: list[tuple[int, dict]] = []

        def hold():
            release.wait(2.0)
            return 200, {"ok": True}

        def first():
            results.append(runner.run(hold))

        worker = Thread(target=first, daemon=True)
        try:
            worker.start()
            self.assertTrue(wait_pending(runner, 1), "首个任务没有进入在途状态")

            status, payload = runner.run(first)
            self.assertEqual(status, 503)
            self.assertIn("error", payload)

            release.set()
            worker.join(timeout=2.0)
            self.assertEqual(results[0], (200, {"ok": True}))
        finally:
            release.set()
            runner.shutdown()


if __name__ == "__main__":
    unittest.main()
