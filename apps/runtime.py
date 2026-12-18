"""运行期组装：把知识目录变成可用的问答实例。

命令行入口（main.py）与网页入口（apps/web_app.py）共用这里的组装逻辑，
避免两个入口各写一遍加载、切块、建索引、审计，改一处漏一处。
"""

from __future__ import annotations

import os
from pathlib import Path

import config
from apps.rag_assistant import RagAssistant
from core.llm import LlmClient
from core.models import DECISION_ANSWER, DECISION_DEGRADE, DECISION_REFUSE
from memory.long_term import LongTermMemory
from memory.short_term import ShortTermMemory
from retrieval.chunker import chunk_document
from retrieval.index import HybridIndex
from retrieval.loader import load_documents
from security_common import (
    AuditLog,
    Principal,
    UserTable,
    demo_principal,
    load_user_table,
)

AUDIT_KEY_ENV = "AEGIS_AUDIT_KEY"
# 本地开发用的审计 HMAC 密钥；生产环境必须通过环境变量覆盖。
DEFAULT_AUDIT_KEY = b"aegisqa-local-dev-key"
AUDIT_FILE_NAME = "audit.sqlite3"

# 三种决策的中文标签，命令行与网页共用同一套说法。
DECISION_LABELS = {
    DECISION_ANSWER: "已回答",
    DECISION_REFUSE: "已拒答",
    DECISION_DEGRADE: "降级为原文摘录",
}


def build_index(knowledge_dir: Path) -> tuple[HybridIndex, int]:
    """加载目录并建索引；返回索引与文档篇数。

    权限配置写错的资料会被加载器跳过，这里统一打印出来，
    避免它悄悄消失、用户还以为资料已经生效。
    """
    warnings: list[str] = []
    documents = load_documents(knowledge_dir, warnings=warnings)
    for message in warnings:
        print(message)

    chunks = []
    for document in documents:
        try:
            chunks.extend(chunk_document(document))
        except ValueError as error:
            print(f"跳过《{document.title}》：{error}")
    return HybridIndex(chunks), len(documents)


def build_user_table(
    users_file: Path,
    tenant: str,
    fallback_names: list[str],
) -> tuple[UserTable, str]:
    """构造用户表，返回 (用户表, 来源说明)。

    用户表存在且至少有一个用户时以它为准，角色、密级与口令哈希都从表里来；
    用户表不存在或为空时退回命令行给的名字，每个都是最低权限的演示身份，
    但没有口令哈希，所以网页入口无法登录——这是 fail-closed，不是 bug。
    用户表写坏时异常直接抛给入口，由入口明确报错退出。
    """
    table = load_user_table(users_file, tenant)
    if table.principals:
        return table, f"{users_file}（{len(table.principals)} 个身份）"

    principals: dict[str, Principal] = {}
    for name in fallback_names:
        principals[name] = demo_principal(name, tenant)
    fallback = UserTable(principals=principals, password_hashes={})
    return fallback, "命令行名单（未找到用户表，网页入口无法登录）"


def build_audit() -> AuditLog:
    """创建审计日志；密钥优先取环境变量。"""
    raw_key = os.getenv(AUDIT_KEY_ENV)
    if raw_key and raw_key.strip():
        key = raw_key.strip().encode("utf-8")
    else:
        key = DEFAULT_AUDIT_KEY
    return AuditLog(config.AUDIT_DIR / AUDIT_FILE_NAME, key)


def build_assistant(
    knowledge_dir: Path,
    use_memory: bool = False,
) -> tuple[RagAssistant, int]:
    """组装问答实例；长期记忆默认关闭，显式开启才接入。"""
    index, document_count = build_index(knowledge_dir)

    long_term = None
    short_term = None
    if use_memory:
        long_term = LongTermMemory(config.MEMORY_DB)
        short_term = ShortTermMemory()

    assistant = RagAssistant(
        index,
        llm=LlmClient(),
        audit_log=build_audit(),
        long_term=long_term,
        short_term=short_term,
    )
    return assistant, document_count
