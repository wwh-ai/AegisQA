"""切块（chunking）：把文档按完整句子切成带权限字段的知识块。

设计要点：
1. 优先在句号、问号、感叹号、分号处断开，避免把一句话切两半；
2. 相邻块保留约 15 个字符的尾部重叠（overlap），让跨块上下文不丢；
3. 切块时把文档的权限字段原样带过去，后续 ACL 过滤才有依据。
"""

from __future__ import annotations

import re

from core.models import Chunk, Document

# 中文按连续汉字成段，英文和数字按完整单词成段。
TOKEN_PATTERN = re.compile(r"[\u4e00-\u9fff]+|[a-zA-Z0-9_]+")

# 高频虚词与疑问词没有区分度，直接丢掉，避免“的”“是什么”把无关文档拉进来。
#
# 只收录“完整词”，绝不收录会出现在正常词中间的字：中文是按双字切分的，
# 一旦按单字（的/了/是/和/在/与/或）去切，就会把「了解」「目的」「参与」
# 「总和」这类词拆成残片，那是拿确定的召回损失换一个看不见的收益。
# 同理，三个字以上的词（为什么、有没有）根本不会成为一个 token，收进来也是死条目。
COMMON_TERMS = frozenset(
    {
        # 单字虚词：只在它单独成段时才会出现（例如夹在英文之间）
        "的", "了", "是", "和", "在", "与", "或",
        "呢", "吗", "啊", "吧", "呀", "嘛",
        # 双字疑问 / 指代
        "如何", "什么", "怎么", "怎样", "为何",
        "哪些", "哪个", "哪里", "多少", "是否", "请问", "一下",
        "这个", "那个", "这样", "那样", "我们", "你们", "他们",
        # 双字连接词
        "一个", "进行", "如果", "那么", "然后", "但是",
        "因为", "所以", "或者", "以及", "关于", "对于",
        # 英文虚词：资料里常混英文，问题也可能是英文
        "a", "an", "the", "is", "are", "was", "were", "do", "does", "did",
        "what", "which", "how", "why", "of", "to", "in", "on", "for",
        "and", "or", "with", "please",
    }
)
# 按句末标点切句；末尾的 $ 兜底处理没有标点的最后一句。
SENTENCE_PATTERN = re.compile(r".+?(?:[。！？!?；;]+|$)")
CHINESE_PATTERN = re.compile(r"[\u4e00-\u9fff]+")


def tokenize(text: str) -> list[str]:
    """零依赖分词：中文取双字词，英文数字取完整单词，再过滤高频虚词。"""
    terms: list[str] = []
    for part in TOKEN_PATTERN.findall(str(text).lower()):
        is_chinese = CHINESE_PATTERN.fullmatch(part) is not None
        if is_chinese and len(part) > 1:
            position = 0
            while position < len(part) - 1:
                terms.append(part[position:position + 2])
                position = position + 1
        else:
            terms.append(part)

    kept: list[str] = []
    for term in terms:
        if term not in COMMON_TERMS:
            kept.append(term)
    return kept


def split_sentences(text: str) -> list[str]:
    """把正文归一化后按句末标点拆成句子列表。"""
    normalized = re.sub(r"\s+", " ", text).strip()
    if not normalized:
        return []
    sentences: list[str] = []
    for item in SENTENCE_PATTERN.findall(normalized):
        sentence = item.strip()
        if sentence:
            sentences.append(sentence)
    return sentences


def tail_overlap(text: str, overlap: int) -> str:
    """取上一块尾部若干字符，作为下一块的重叠前缀。"""
    if overlap <= 0:
        return ""
    if len(text) <= overlap:
        return text
    return text[-overlap:]


def chunk_document(
    document: Document,
    chunk_size: int = 260,
    overlap: int = 15,
) -> list[Chunk]:
    """按完整句子切块，相邻块约 overlap 字尾部重叠。"""
    document.validate()

    size_limit = max(40, int(chunk_size))
    overlap_limit = max(0, int(overlap))
    if overlap_limit > size_limit // 2:
        overlap_limit = size_limit // 2

    sentences = split_sentences(document.text)
    if not sentences:
        return []

    chunk_texts: list[str] = []
    current_text = ""
    for sentence in sentences:
        if current_text and len(current_text) + len(sentence) > size_limit:
            chunk_texts.append(current_text)
            current_text = tail_overlap(current_text, overlap_limit)
        current_text = current_text + sentence
    if current_text:
        chunk_texts.append(current_text)

    chunks: list[Chunk] = []
    number = 1
    for text in chunk_texts:
        chunk = Chunk(
            id=f"{document.id}:{number}",
            document_id=document.id,
            title=document.title or document.id,
            text=text,
            terms=tuple(tokenize(text)),
            tenant=document.tenant,
            sensitivity=document.sensitivity,
            readers=document.readers,
            min_clearance=document.min_clearance,
        )
        chunks.append(chunk)
        number = number + 1
    return chunks
