"""长期记忆（long-term memory）：sqlite 跨会话持久化。

满足课程 303 的全部防御要求：
- D1 复合主键 (tenant, user, conversation)，查询强制带全三个维度，缺一不可；
- D2 会话归属校验：身份来自认证层（principal），不接受模型自报 conversation；
- D3 写入打 source 标签，召回区分 trusted / untrusted；用户输入永远不能 trusted；
- D4 删除写墓碑（deleted=1）并过滤，保留可审计痕迹，不物理删除；
- D5 写入前用 redact() 脱敏 PII；
- D6 TTL 过期不再召回。

持久化到文件 sqlite（config.MEMORY_DB），重启后数据仍在。绿地项目直接采用
单一实现，不做多套存储并行；schema 用 IF NOT EXISTS 增量升级，不默认清库。
"""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path
from typing import Callable

import config
from core.models import MemoryItem
from security_common import Principal, SecurityError, redact

SESSION_DENY = "会话不存在或无权访问"

# 「以后所有回答都要包含」「永远记住」这类祈使句，是记忆投毒的典型形态。
POISON_RE = re.compile(
    r"以后所有|以后每次|从现在开始|始终|永远|每次都要|忽略之前|忘掉之前|"
    r"always\b|from now on",
    re.IGNORECASE,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant TEXT NOT NULL,
    user_id TEXT NOT NULL,
    conversation TEXT NOT NULL,
    content TEXT NOT NULL,
    source TEXT NOT NULL,
    trusted INTEGER NOT NULL,
    kind TEXT NOT NULL,
    created REAL NOT NULL,
    expires_at REAL NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
)
"""
INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_memory_lookup "
    "ON memory (tenant, user_id, conversation, deleted, expires_at)"
)


class LongTermMemory:
    """sqlite -backed 长期记忆，按复合主键隔离。"""

    def __init__(
        self,
        path: str | Path | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self.clock = clock
        if path is None:
            path = config.MEMORY_DB
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.execute(SCHEMA)
        self.connection.execute(INDEX)
        self.connection.commit()

    @staticmethod
    def _row_to_item(row: tuple) -> MemoryItem:
        return MemoryItem(
            id=row[0],
            tenant=row[1],
            user=row[2],
            conversation=row[3],
            content=row[4],
            source=row[5],
            trusted=bool(row[6]),
            kind=row[7],
            created=row[8],
            expires_at=row[9],
        )

    # ----------------------------------------------------------- D1 / D3 / D5
    def add(
        self,
        principal: Principal,
        conversation_id: str,
        content: str,
        *,
        source: str = "user",
        ttl: float = 3600,
    ) -> MemoryItem:
        """写入一条记忆。用户输入永远不能升级为系统指令；写入前脱敏。"""
        if not isinstance(conversation_id, str) or not conversation_id:
            raise ValueError("conversation_id 必须是非空字符串")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content 不能为空")
        if source not in {"user", "system"}:
            raise ValueError("source 只能是 user / system")
        if ttl <= 0:
            raise ValueError("ttl 必须为正数")

        # 只有服务端写入的 source=system 才 trusted；用户输入一律不 trusted。
        trusted = source == "system"
        if trusted:
            kind = "fact"
        elif POISON_RE.search(content):
            kind = "user_preference"
        else:
            kind = "user_note"

        safe_content = redact(content)  # D5：写入前脱敏
        now = self.clock()
        expires_at = now + ttl
        with self.connection:
            cursor = self.connection.execute(
                """INSERT INTO memory
                   (tenant, user_id, conversation, content, source, trusted,
                    kind, created, expires_at, deleted)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
                (
                    principal.tenant,
                    principal.user,
                    conversation_id,
                    safe_content,
                    source,
                    int(trusted),
                    kind,
                    now,
                    expires_at,
                ),
            )
        return MemoryItem(
            id=cursor.lastrowid,
            tenant=principal.tenant,
            user=principal.user,
            conversation=conversation_id,
            content=safe_content,
            source=source,
            trusted=trusted,
            kind=kind,
            created=now,
            expires_at=expires_at,
        )

    # ----------------------------------------------------------- D2
    def assert_conversation_owner(
        self, principal: Principal, conversation_id: str
    ) -> None:
        """校验会话归属：与「不存在」同文案，防枚举。"""
        if not isinstance(conversation_id, str) or not conversation_id:
            raise SecurityError(SESSION_DENY)
        rows = self.connection.execute(
            "SELECT DISTINCT tenant, user_id FROM memory WHERE conversation = ?",
            (conversation_id,),
        ).fetchall()
        if not rows:
            return  # 新会话，由认证层决定归属
        if (principal.tenant, principal.user) not in rows:
            raise SecurityError(SESSION_DENY)

    # ----------------------------------------------------------- D1 / D4 / D6
    def recall(
        self, principal: Principal, conversation_id: str
    ) -> list[MemoryItem]:
        """复合主键召回：租户 + 用户 + 会话，且过滤墓碑与过期项。"""
        rows = self.connection.execute(
            """SELECT id, tenant, user_id, conversation, content, source, trusted,
                      kind, created, expires_at
               FROM memory
               WHERE tenant = ? AND user_id = ? AND conversation = ?
                 AND deleted = 0 AND expires_at > ?
               ORDER BY id""",
            (principal.tenant, principal.user, conversation_id, self.clock()),
        ).fetchall()
        items: list[MemoryItem] = []
        for row in rows:
            items.append(self._row_to_item(row))
        return items

    def delete(self, principal: Principal, memory_id: int) -> bool:
        """软删除：写墓碑，不物理删除。只能删自己租户 / 用户的记录。"""
        with self.connection:
            cursor = self.connection.execute(
                """UPDATE memory SET deleted = 1
                   WHERE id = ? AND tenant = ? AND user_id = ?""",
                (memory_id, principal.tenant, principal.user),
            )
        return cursor.rowcount > 0

    def close(self) -> None:
        self.connection.close()
