"""混合索引（hybrid index）：BM25 关键词 + 词袋向量 + RRF 融合。

- BM25：按词频、稀有度和块长度给关键词打分，结果可解释；
- 向量：词袋加余弦相似度，作为 Embedding 的教学替身，预留
  EmbeddingProvider 扩展点，将来可替换成真实向量模型；
- RRF（Reciprocal Rank Fusion，倒数排名融合）：只看两路的名次，
  把量纲不同的两路结果稳定地合并到一起。

ACL 在打分之前执行：先过滤掉当前身份不可读的知识块，再排序取 top-k。
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from typing import Protocol

from core.models import Chunk
from retrieval.acl import visible_chunks
from retrieval.chunker import tokenize
from security_common import Principal


class EmbeddingProvider(Protocol):
    """向量编码扩展点：默认是词袋，将来可替换成真实向量模型。"""

    def embed(self, text: str) -> Counter[str]:
        ...


class BagOfWordsEmbedding:
    """词袋向量：教学替身，不冒充神经网络 Embedding。"""

    def embed(self, text: str) -> Counter[str]:
        return Counter(tokenize(text))


@dataclass(frozen=True)
class SearchHit:
    """一条检索命中，保留完整可解释字段，便于调试与引用校验。"""

    chunk: Chunk
    score: float
    bm25_score: float
    vector_score: float
    bm25_rank: int
    vector_rank: int
    matched_terms: tuple[str, ...]
    query_coverage: float


def cosine(left: Counter[str], right: Counter[str]) -> float:
    """两个词袋向量的余弦相似度。"""
    dot = 0.0
    for term in set(left) | set(right):
        dot += left.get(term, 0) * right.get(term, 0)

    norm_left = 0.0
    for value in left.values():
        norm_left += value * value

    norm_right = 0.0
    for value in right.values():
        norm_right += value * value

    if norm_left <= 0 or norm_right <= 0:
        return 0.0
    return dot / math.sqrt(norm_left * norm_right)


def _score_key(pair: tuple[float, str]) -> float:
    return pair[0]


def _hit_sort_key(hit: SearchHit) -> tuple[float, float]:
    return (hit.score, hit.query_coverage)


class HybridIndex:
    """BM25 + 向量 + RRF 的混合索引。"""

    def __init__(
        self,
        chunks: list[Chunk],
        embedding: EmbeddingProvider | None = None,
        k1: float = 1.5,
        b: float = 0.75,
        rrf_alpha: float = 0.55,
        rrf_k: int = 60,
    ):
        self.chunks = list(chunks)
        self.embedding = embedding or BagOfWordsEmbedding()
        self.k1 = k1
        self.b = b
        self.rrf_alpha = rrf_alpha
        self.rrf_k = rrf_k

        self.term_counts: dict[str, Counter[str]] = {}
        self.document_frequency: Counter[str] = Counter()
        total_length = 0
        for chunk in self.chunks:
            counts = self.embedding.embed(chunk.text)
            self.term_counts[chunk.id] = counts
            length = 0
            for value in counts.values():
                length += value
            total_length += length
            for term in counts:
                self.document_frequency[term] += 1

        self.chunk_count = len(self.chunks)
        self.average_length = total_length / max(1, self.chunk_count)

    def _bm25(self, query_terms: list[str], chunk_id: str) -> float:
        """BM25 关键词分数，只对同时出现在问题和块里的词计分。"""
        counts = self.term_counts[chunk_id]
        length = 0
        for value in counts.values():
            length += value
        length_factor = 1 - self.b + self.b * length / max(1.0, self.average_length)

        score = 0.0
        for term in set(query_terms):
            frequency = counts.get(term, 0)
            if frequency <= 0:
                continue
            document_frequency = self.document_frequency.get(term, 0)
            idf = math.log(
                1 + (self.chunk_count - document_frequency + 0.5) / (document_frequency + 0.5)
            )
            denominator = frequency + self.k1 * length_factor
            score += idf * frequency * (self.k1 + 1) / denominator
        return score

    def _ranks(self, visible: list[Chunk], scores: dict[str, float]) -> dict[str, int]:
        """按分数从高到低给可见块排名，从 1 开始。"""
        pairs: list[tuple[float, str]] = []
        for chunk in visible:
            pairs.append((scores[chunk.id], chunk.id))
        pairs.sort(key=_score_key, reverse=True)

        ranks: dict[str, int] = {}
        position = 1
        for value, chunk_id in pairs:
            ranks[chunk_id] = position
            position = position + 1
        return ranks

    def search(
        self,
        query: str,
        principal: Principal,
        top_k: int = 5,
        min_score: float = 0.0,
        min_query_coverage: float = 0.0,
    ) -> list[SearchHit]:
        """先做 ACL 过滤，再混合打分，最后取 top-k。

        principal 决定可见范围；min_score 与 min_query_coverage
        给上层留出“证据不足就拒答”的调参空间。
        """
        query_terms = tokenize(query)
        if top_k <= 0 or not query_terms:
            return []

        visible = visible_chunks(self.chunks, principal)
        if not visible:
            return []

        query_vector = self.embedding.embed(query)
        unique_terms = set(query_terms)

        lexical_scores: dict[str, float] = {}
        vector_scores: dict[str, float] = {}
        for chunk in visible:
            lexical_scores[chunk.id] = self._bm25(query_terms, chunk.id)
            vector_scores[chunk.id] = cosine(query_vector, self.term_counts[chunk.id])

        lexical_rank = self._ranks(visible, lexical_scores)
        vector_rank = self._ranks(visible, vector_scores)

        hits: list[SearchHit] = []
        for chunk in visible:
            fused = (
                self.rrf_alpha / (self.rrf_k + lexical_rank[chunk.id])
                + (1 - self.rrf_alpha) / (self.rrf_k + vector_rank[chunk.id])
            )

            matched: list[str] = []
            for term in unique_terms:
                if term in self.term_counts[chunk.id]:
                    matched.append(term)
            matched.sort()
            coverage = len(matched) / max(1, len(unique_terms))

            if fused < min_score:
                continue
            if coverage < min_query_coverage:
                continue

            hit = SearchHit(
                chunk=chunk,
                score=round(fused, 6),
                bm25_score=round(lexical_scores[chunk.id], 6),
                vector_score=round(vector_scores[chunk.id], 6),
                bm25_rank=lexical_rank[chunk.id],
                vector_rank=vector_rank[chunk.id],
                matched_terms=tuple(matched),
                query_coverage=round(coverage, 3),
            )
            hits.append(hit)

        hits.sort(key=_hit_sort_key, reverse=True)
        return hits[:top_k]
