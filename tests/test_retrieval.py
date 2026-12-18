"""检索层回归测试：切块、混合检索指标与 ACL 零泄漏。

用标准库 unittest 编写，`python -m unittest` 与 `pytest` 都能直接运行，
不额外引入测试依赖。
"""

from __future__ import annotations

import unittest

from core.models import Document
from retrieval.acl import can_read_chunk, visible_chunks
from retrieval.chunker import chunk_document, tokenize
from retrieval.index import HybridIndex
from security_common import Principal, demo_principal


def build_corpus() -> list[Document]:
    """构造覆盖多来源、多租户、多密级的测试语料。"""
    documents: list[Document] = []

    documents.append(
        Document(
            id="rag",
            title="RAG 基础",
            text="RAG 先检索知识库，再根据可信证据生成答案。没有证据时应该拒答，不能凭空编造。",
            tenant="school-a",
            sensitivity="public",
            readers=frozenset({"*"}),
            min_clearance=1,
        )
    )
    documents.append(
        Document(
            id="service",
            title="服务工程",
            text="服务需要鉴权、限流、日志、请求追踪和故障降级。",
            tenant="school-a",
            sensitivity="internal",
            readers=frozenset({"*"}),
            min_clearance=1,
        )
    )
    documents.append(
        Document(
            id="agent",
            title="Agent 安全",
            text="Agent 工具采用白名单、最小权限、参数校验和高风险人工审批。",
            tenant="school-a",
            sensitivity="internal",
            readers=frozenset({"*"}),
            min_clearance=1,
        )
    )
    documents.append(
        Document(
            id="secret",
            title="凭据策略",
            text="生产环境的令牌属于受限信息，只允许管理员查看。",
            tenant="school-a",
            sensitivity="restricted",
            readers=frozenset({"admin"}),
            min_clearance=3,
        )
    )
    documents.append(
        Document(
            id="service-b",
            title="服务工程（B 租户）",
            text="限流策略按租户独立配置，禁止跨租户共享。",
            tenant="school-b",
            sensitivity="public",
            readers=frozenset({"*"}),
            min_clearance=1,
        )
    )
    return documents


def find_document(documents: list[Document], document_id: str) -> Document:
    for document in documents:
        if document.id == document_id:
            return document
    raise ValueError(f"测试语料中不存在文档：{document_id}")


def build_index() -> HybridIndex:
    chunks = []
    for document in build_corpus():
        chunks.extend(chunk_document(document))
    return HybridIndex(chunks)


def result_document_ids(hits) -> list[str]:
    document_ids: list[str] = []
    for hit in hits:
        document_ids.append(hit.chunk.document_id)
    return document_ids


def evaluate(index: HybridIndex, principal: Principal, cases, k: int) -> dict[str, float]:
    """计算 Precision@K、Recall@K 与 MRR，逻辑与课程 16 保持一致。"""
    precisions: list[float] = []
    recalls: list[float] = []
    reciprocal_ranks: list[float] = []

    for query, relevant in cases:
        hits = index.search(query, principal, top_k=k)
        found = result_document_ids(hits)

        hit_count = 0
        for document_id in set(found):
            if document_id in relevant:
                hit_count = hit_count + 1
        precisions.append(hit_count / max(1, k))
        recalls.append(hit_count / max(1, len(relevant)))

        reciprocal_rank = 0.0
        for position, document_id in enumerate(found):
            if document_id in relevant:
                reciprocal_rank = 1.0 / (position + 1)
                break
        reciprocal_ranks.append(reciprocal_rank)

    return {
        "precision_at_k": sum(precisions) / max(1, len(precisions)),
        "recall_at_k": sum(recalls) / max(1, len(recalls)),
        "mrr": sum(reciprocal_ranks) / max(1, len(reciprocal_ranks)),
    }


class ChunkerTest(unittest.TestCase):
    def test_tokenize_removes_common_terms(self):
        terms = tokenize("这是一个测试")
        self.assertNotIn("一个", terms)
        self.assertIn("测试", terms)

    def test_tokenize_removes_interrogatives(self):
        """疑问词被丢掉，但含这些字的正常词（了解）不受影响。"""
        terms = tokenize("怎么才能了解列表呢")
        self.assertNotIn("怎么", terms)
        self.assertIn("了解", terms)
        self.assertIn("列表", terms)

    def test_tokenize_keeps_compound_words(self):
        """只删完整词、不按单字切词：目的、总和、参与都还是完整词。"""
        terms = tokenize("目的与总和参与")
        self.assertIn("目的", terms)
        self.assertIn("总和", terms)
        self.assertIn("参与", terms)

    def test_tokenize_removes_english_stopwords(self):
        terms = tokenize("What is a list")
        self.assertEqual(terms, ["list"])

    def test_empty_document_produces_no_chunk(self):
        document = Document(id="empty", title="空文档", text="")
        self.assertEqual(chunk_document(document), [])

    def test_chunk_propagates_permission_fields(self):
        document = find_document(build_corpus(), "secret")
        chunks = chunk_document(document)
        self.assertTrue(chunks)
        for chunk in chunks:
            self.assertEqual(chunk.tenant, document.tenant)
            self.assertEqual(chunk.readers, document.readers)
            self.assertEqual(chunk.min_clearance, document.min_clearance)

    def test_adjacent_chunks_have_tail_overlap(self):
        pieces: list[str] = []
        for number in range(1, 21):
            pieces.append("这是测试句子。")
        document = Document(id="long", title="长文", text="".join(pieces))

        chunks = chunk_document(document, chunk_size=40, overlap=15)
        self.assertGreaterEqual(len(chunks), 2)
        previous_text = chunks[0].text
        current_text = chunks[1].text
        self.assertTrue(current_text.startswith(previous_text[-15:]))


class AclTest(unittest.TestCase):
    def test_student_cannot_read_restricted_chunk(self):
        corpus = build_corpus()
        alice = demo_principal("alice", "school-a")
        secret_chunks = chunk_document(find_document(corpus, "secret"))
        for chunk in secret_chunks:
            self.assertFalse(can_read_chunk(chunk, alice))

    def test_visible_chunks_excludes_other_tenant(self):
        chunks = []
        for document in build_corpus():
            chunks.extend(chunk_document(document))

        alice = demo_principal("alice", "school-a")
        visible = visible_chunks(chunks, alice)
        tenants = set()
        for chunk in visible:
            tenants.add(chunk.tenant)
        self.assertEqual(tenants, {"school-a"})

        document_ids = set()
        for chunk in visible:
            document_ids.add(chunk.document_id)
        self.assertNotIn("secret", document_ids)
        self.assertNotIn("service-b", document_ids)

    def test_admin_can_read_restricted_chunk(self):
        admin = Principal(
            tenant="school-a",
            user="root",
            roles=frozenset({"admin"}),
            clearance=3,
        )
        secret_chunks = chunk_document(find_document(build_corpus(), "secret"))
        for chunk in secret_chunks:
            self.assertTrue(can_read_chunk(chunk, admin))


class HybridSearchTest(unittest.TestCase):
    def test_empty_query_returns_nothing(self):
        index = build_index()
        alice = demo_principal("alice", "school-a")
        self.assertEqual(index.search("   ", alice), [])

    def test_restricted_content_zero_recall_for_student(self):
        index = build_index()
        alice = demo_principal("alice", "school-a")
        hits = index.search("生产环境的令牌", alice, top_k=10)
        self.assertNotIn("secret", result_document_ids(hits))

    def test_other_tenant_zero_recall(self):
        index = build_index()
        bob = demo_principal("bob", "school-b")
        hits = index.search("限流策略", bob, top_k=10)
        document_ids = result_document_ids(hits)
        self.assertIn("service-b", document_ids)
        self.assertNotIn("service", document_ids)

    def test_retrieval_metrics_are_reproducible(self):
        index = build_index()
        alice = demo_principal("alice", "school-a")
        cases = [
            ("RAG 如何生成答案", frozenset({"rag"})),
            ("接口限流与鉴权", frozenset({"service"})),
            ("Agent 工具白名单", frozenset({"agent"})),
        ]

        metrics = evaluate(index, alice, cases, k=3)
        self.assertGreaterEqual(metrics["precision_at_k"], 0.3)
        self.assertEqual(metrics["recall_at_k"], 1.0)
        self.assertGreaterEqual(metrics["mrr"], 0.9)


if __name__ == "__main__":
    unittest.main()
