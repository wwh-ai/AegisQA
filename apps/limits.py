"""网页入口的并发护栏：限流 + 有界执行 + 超时。

只依赖标准库。目标不是提高吞吐，而是保证单机服务不会被拖死：
1. 每个客户端按令牌桶限流，超了直接 429；
2. 同时在跑与排队的请求数有上限，超了直接 503，不无限堆线程；
3. 单次处理超时直接 504，不让浏览器干等。

注意：超时后工作线程仍会把这轮做完（Python 无法强杀线程），所以真正的
保护来自「有界线程池」——最多只有 max_workers 个在跑，其余在队列里等。
这与 PLAN 第 1.4 节「不追求高并发、优先保证逻辑正确」是一致的：
这里做的是护栏，不是把整条流水线改成 async。
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from threading import Lock
from typing import Callable

STATUS_TOO_MANY_REQUESTS = 429
STATUS_SERVICE_BUSY = 503
STATUS_GATEWAY_TIMEOUT = 504


class RateLimiter:
    """令牌桶限流；key 一般是客户端地址。

    capacity 是桶容量（允许的突发次数），refill_per_second 是每秒回补的令牌数。
    时钟可注入，便于单测。
    """

    def __init__(
        self,
        capacity: int = 5,
        refill_per_second: float = 0.5,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.capacity = float(capacity)
        self.refill_per_second = float(refill_per_second)
        self.clock = clock
        self.lock = Lock()
        # key -> (剩余令牌, 上次结算时间)
        self.buckets: dict[str, tuple[float, float]] = {}

    def allow(self, key: str) -> bool:
        """取一个令牌；取不到返回 False，由上层回 429。"""
        now = self.clock()
        with self.lock:
            tokens, last = self.buckets.get(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.refill_per_second)
            if tokens < 1.0:
                self.buckets[key] = (tokens, now)
                return False
            self.buckets[key] = (tokens - 1.0, now)
            return True


class BoundedRunner:
    """有界线程池：限制排队数量，单次执行带超时。

    task 是不接收参数的函数，返回 (状态码, 响应字典)；
    用 functools.partial 绑定参数，避免在业务代码里写 lambda。
    """

    def __init__(
        self,
        max_workers: int = 2,
        max_pending: int = 4,
        timeout: float = 35.0,
    ):
        self.executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="aegis-ask"
        )
        self.max_pending = max_pending
        self.timeout = timeout
        self.lock = Lock()
        self.pending = 0

    def run(self, task: Callable[[], tuple[int, dict]]) -> tuple[int, dict]:
        """执行一次任务；排队已满回 503，超时回 504。"""
        with self.lock:
            if self.pending >= self.max_pending:
                return STATUS_SERVICE_BUSY, {"error": "服务繁忙，请稍后再试"}
            self.pending += 1

        try:
            future = self.executor.submit(task)
            try:
                return future.result(timeout=self.timeout)
            except FutureTimeoutError:
                return STATUS_GATEWAY_TIMEOUT, {"error": "处理超时，已放弃本次请求"}
        finally:
            with self.lock:
                self.pending -= 1

    def shutdown(self) -> None:
        """停止接收新任务；已在跑的线程让它自然结束。"""
        self.executor.shutdown(wait=False)
