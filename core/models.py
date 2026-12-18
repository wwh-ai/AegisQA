"""统一数据模型：检索、生成、记忆三层共用同一套契约。

课程 12 / 16 / 302 各自定义过 Document 与 Chunk，这里收敛成唯一版本，
避免层与层之间传参时字段对不上。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from security_common import canonical

# 答案只有三种决策，不允许出现第四种模糊状态。
DECISION_ANSWER = "answer"
DECISION_REFUSE = "refuse"
DECISION_DEGRADE = "degrade"


@dataclass(frozen=True)
class Document:
    """一篇原始文档。"""

    id: str
    title: str
    text: str
    source: str = "memory://unknown"
    tenant: str = "school-a"
    sensitivity: str = "internal"
    readers: frozenset[str] = frozenset({"*"})
    min_clearance: int = 1
    version: str = "1"

    def validate(self) -> None:
        if not self.id.strip():
            raise ValueError("文档 id 不能为空")
        if self.min_clearance < 0:
            raise ValueError("密级不能为负")
        if len(self.text) > 1_000_000:
            raise ValueError("文档过大，请先分批处理")


@dataclass(frozen=True)
class Chunk:
    """检索用的最小单元，带权限字段与指纹。"""

    id: str
    document_id: str
    title: str
    text: str
    terms: tuple[str, ...] = ()
    tenant: str = "school-a"
    sensitivity: str = "internal"
    readers: frozenset[str] = frozenset({"*"})
    min_clearance: int = 1

    def fingerprint(self) -> str:
        """把内容与权限字段一起做哈希，引用校验以此为准。"""
        return hashlib.sha256(
            canonical(
                {
                    "id": self.id,
                    "document_id": self.document_id,
                    "tenant": self.tenant,
                    "readers": sorted(self.readers),
                    "min_clearance": self.min_clearance,
                    "text": self.text,
                }
            ).encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True)
class Citation:
    """答案引用。"""

    chunk_id: str
    title: str
    quote: str
    score: float = 0.0
    matched_terms: tuple[str, ...] = ()
    query_coverage: float = 0.0
    fingerprint: str = ""


@dataclass(frozen=True)
class RagAnswer:
    """一次问答的完整结果。"""

    question: str
    answer: str
    decision: str
    citations: tuple[Citation, ...] = ()
    filtered_chunks: tuple[str, ...] = ()
    reason: str = ""

    @property
    def is_answer(self) -> bool:
        return self.decision == DECISION_ANSWER


@dataclass
class MemoryItem:
    """一条长期记忆。trusted 决定它能否当系统指令使用。"""

    id: int
    tenant: str
    user: str
    conversation: str
    content: str
    source: str = "user"
    trusted: bool = False
    kind: str = "user_note"
    created: float = 0.0
    expires_at: float = 0.0
