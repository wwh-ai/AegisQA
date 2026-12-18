"""访问控制（ACL）：在打分之前先把越权知识块挡在候选集之外。

顺序很重要：如果先排序再过滤，越权内容会先占掉 top-k 名额。
即使最后删掉，分数和排名本身也可能成为侧信道，泄露“这里有一份机密文档”。
所以过滤必须发生在 BM25、向量打分和排序之前。
"""

from __future__ import annotations

from core.models import Chunk
from security_common import Principal

# 读者白名单里的通配符，表示所有人可读。
WILDCARD = "*"


def _reader_allowed(readers: frozenset[str], principal: Principal) -> bool:
    """读者白名单：命中通配符、用户本身或任一角色即放行。"""
    if WILDCARD in readers:
        return True
    if principal.user in readers:
        return True
    for role in principal.roles:
        if role in readers:
            return True
    return False


def can_read_chunk(chunk: Chunk, principal: Principal) -> bool:
    """单个知识块是否可读：租户一致 + 密级足够 + 读者命中。"""
    if chunk.tenant != principal.tenant:
        return False
    if principal.clearance < chunk.min_clearance:
        return False
    if not _reader_allowed(chunk.readers, principal):
        return False
    return True


def visible_chunks(chunks: list[Chunk], principal: Principal) -> list[Chunk]:
    """返回当前身份可读的知识块，保持原有顺序。"""
    visible: list[Chunk] = []
    for chunk in chunks:
        if can_read_chunk(chunk, principal):
            visible.append(chunk)
    return visible
