"""AegisQA 公共安全底座。

课程 300 / 301 / 302 / 303 都从这里导入同一套身份、会话、策略、审计与脱敏实现。
放在项目根目录，既让新项目可以直接 import，也能通过 PYTHONPATH 让旧课程脚本复用。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


# ---------------------------------------------------------------- 错误与序列化
class SecurityError(PermissionError):
    """安全校验失败。继承 PermissionError，方便上层统一捕获。"""


def canonical(value: Any) -> str:
    """把对象序列化成稳定字符串，用于哈希、指纹和比对。"""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


# ---------------------------------------------------------------- 脱敏
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_ID_CARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")


def redact(text: str) -> str:
    """写入记忆前脱敏手机号与身份证号。"""
    if not isinstance(text, str):
        return text
    text = _PHONE_RE.sub("[手机号已隐藏]", text)
    text = _ID_CARD_RE.sub("[证件号已隐藏]", text)
    return text


# ---------------------------------------------------------------- 身份
@dataclass(frozen=True)
class Principal:
    """主体身份。只由认证层生成，绝不从模型参数里读取。"""

    tenant: str
    user: str
    dept: str = ""
    roles: frozenset[str] = frozenset()
    scopes: frozenset[str] = frozenset()
    clearance: int = 1
    mfa: bool = False


def demo_principal(user: str = "alice", tenant: str = "school-a") -> Principal:
    """演示用普通学生身份。"""
    return Principal(
        tenant=tenant,
        user=user,
        dept="students",
        roles=frozenset({"student"}),
        scopes=frozenset({"read"}),
        clearance=1,
        mfa=True,
    )


# ---------------------------------------------------------------- 用户表
# 用户表里可以写的字段。写成白名单而不是“有什么读什么”，
# 是为了让拼错的字段名（例如 clearence）直接报错，而不是被悄悄忽略。
USER_FIELDS = ("dept", "roles", "scopes", "clearance", "mfa", "password_hash")

DEFAULT_DEPT = "students"
DEFAULT_ROLES = frozenset({"student"})
DEFAULT_SCOPES = frozenset({"read"})
DEFAULT_CLEARANCE = 1
DEFAULT_MFA = True


def _parse_string_set(
    raw: Any,
    field_name: str,
    user: str,
    default: frozenset[str],
) -> frozenset[str]:
    """把 roles / scopes 这类字符串数组解析成集合；字段缺省时用默认值。"""
    if raw is None:
        return default
    if not isinstance(raw, list):
        raise SecurityError(f"用户 {user} 的 {field_name} 必须是字符串数组")

    collected: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise SecurityError(f"用户 {user} 的 {field_name} 里只能是非空字符串")
        collected.append(item.strip())
    if not collected:
        raise SecurityError(f"用户 {user} 的 {field_name} 不能是空数组")
    return frozenset(collected)


def build_principal(user: str, entry: dict[str, Any], tenant: str) -> Principal:
    """把用户表里的一条记录转成 Principal。

    缺省字段按最小权限补齐：角色 student、密级 1、范围 read，
    这样“少写一行”只会让权限更小，不会变成意外的提权。
    """
    if not isinstance(entry, dict):
        raise SecurityError(f"用户 {user} 的配置必须是对象")

    for key in entry:
        if key not in USER_FIELDS:
            raise SecurityError(
                f"用户 {user} 有未知字段：{key}"
                f"（只支持 {'、'.join(USER_FIELDS)}）"
            )

    dept = entry.get("dept", DEFAULT_DEPT)
    if not isinstance(dept, str):
        raise SecurityError(f"用户 {user} 的 dept 必须是字符串")

    roles = _parse_string_set(entry.get("roles"), "roles", user, DEFAULT_ROLES)
    scopes = _parse_string_set(entry.get("scopes"), "scopes", user, DEFAULT_SCOPES)

    clearance = entry.get("clearance", DEFAULT_CLEARANCE)
    # 布尔是 int 的子类，必须单独排除，否则 true 会被当成 1 密级。
    if isinstance(clearance, bool) or not isinstance(clearance, int):
        raise SecurityError(f"用户 {user} 的 clearance 必须是整数")
    if clearance < 0:
        raise SecurityError(f"用户 {user} 的 clearance 不能为负")

    mfa = entry.get("mfa", DEFAULT_MFA)
    if not isinstance(mfa, bool):
        raise SecurityError(f"用户 {user} 的 mfa 必须是布尔值")

    password_hash = entry.get("password_hash", None)
    if password_hash is not None:
        if not isinstance(password_hash, str) or not password_hash.strip():
            raise SecurityError(f"用户 {user} 的 password_hash 必须是非空字符串")

    return Principal(
        tenant=tenant,
        user=user,
        dept=dept,
        roles=roles,
        scopes=scopes,
        clearance=clearance,
        mfa=mfa,
    )


@dataclass(frozen=True)
class UserTable:
    """用户表：身份属性与口令哈希分开放，Principal 里永远不带口令。"""

    principals: dict[str, Principal]
    password_hashes: dict[str, str]

    def has_password(self, user: str) -> bool:
        """该用户是否配置了口令；没配口令的账号只能存在于演示场景。"""
        return user in self.password_hashes


def load_user_table(path: str | Path, tenant: str = "school-a") -> UserTable:
    """读取用户表 JSON，返回身份与口令哈希。

    文件不存在或内容是空对象时返回空表，由调用方决定退回演示身份；
    文件存在但内容不合法时抛 SecurityError，绝不悄悄降级成一组默认身份——
    否则一次配置写错会被当成“权限已经配置好了”，属于典型的静默失败。
    """
    table_path = Path(path)
    empty = UserTable(principals={}, password_hashes={})
    if not table_path.is_file():
        return empty

    try:
        raw = table_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise SecurityError(f"用户表必须是 UTF-8 编码：{error}") from error
    except OSError as error:
        raise SecurityError(f"用户表读取失败：{error}") from error

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise SecurityError(f"用户表不是合法 JSON：{error.msg}") from error

    if not isinstance(data, dict):
        raise SecurityError("用户表的顶层必须是对象：用户名 -> 配置")

    principals: dict[str, Principal] = {}
    password_hashes: dict[str, str] = {}
    for name, entry in data.items():
        if not isinstance(name, str) or not name.strip():
            raise SecurityError("用户表里的用户名必须是非空字符串")
        clean_name = name.strip()
        principals[clean_name] = build_principal(clean_name, entry, tenant)
        raw_hash = entry.get("password_hash", None)
        if isinstance(raw_hash, str) and raw_hash.strip():
            password_hashes[clean_name] = raw_hash.strip()
    return UserTable(principals=principals, password_hashes=password_hashes)


def load_principals(path: str | Path, tenant: str = "school-a") -> dict[str, Principal]:
    """只要身份、不要口令时的便捷入口。"""
    return load_user_table(path, tenant).principals


# ---------------------------------------------------------------- 口令与会话登录
PASSWORD_ALGORITHM = "pbkdf2_sha256"
PASSWORD_ITERATIONS = 200_000
PASSWORD_SALT_BYTES = 16


def hash_password(password: str, iterations: int = PASSWORD_ITERATIONS) -> str:
    """把明文口令转成可存储的哈希串：算法$迭代次数$盐$哈希。

    用 PBKDF2-HMAC-SHA256 而不是裸 SHA256：后者算得太快，泄漏后字典攻击成本极低。
    """
    if not isinstance(password, str) or not password:
        raise ValueError("口令不能为空")
    salt = secrets.token_hex(PASSWORD_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt),
        iterations,
    )
    return "$".join((PASSWORD_ALGORITHM, str(iterations), salt, digest.hex()))


def verify_password(password: str, encoded: str) -> bool:
    """校验口令；格式不对、算法不认识、口令为空一律返回 False（fail-closed）。"""
    if not isinstance(password, str) or not password:
        return False
    if not isinstance(encoded, str):
        return False

    parts = encoded.split("$")
    if len(parts) != 4:
        return False

    algorithm, raw_iterations, salt, expected = parts
    if algorithm != PASSWORD_ALGORITHM:
        return False

    try:
        iterations = int(raw_iterations)
        salt_bytes = bytes.fromhex(salt)
        expected_bytes = bytes.fromhex(expected)
    except ValueError:
        return False
    if iterations <= 0 or not salt_bytes or not expected_bytes:
        return False

    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt_bytes, iterations
    )
    return hmac.compare_digest(digest, expected_bytes)


# 未知用户也要做一次同代价的校验，避免用响应时间区分“用户不存在”和“口令不对”。
_DUMMY_PASSWORD_HASH = hash_password("aegis-dummy-" + secrets.token_hex(8))


def authenticate_user(
    table: UserTable,
    user: str,
    password: str,
) -> Principal | None:
    """校验用户名与口令。任一不匹配都返回 None，失败原因不对外区分。"""
    encoded = table.password_hashes.get(user)
    if encoded is None:
        verify_password(password, _DUMMY_PASSWORD_HASH)
        return None
    if not verify_password(password, encoded):
        return None
    return table.principals.get(user)


@dataclass(frozen=True)
class RequestContext:
    """一次请求的上下文，审计用它记录“谁、什么时候、做了什么”。"""

    principal: Principal
    request_id: str = field(default_factory=lambda: secrets.token_hex(8))


class SessionStore:
    """内存会话表：认证只认服务端签发的 token。"""

    def __init__(self, clock: Callable[[], float] = time.time, ttl: float = 3600.0):
        self._clock = clock
        self._ttl = ttl
        self._sessions: dict[str, tuple[Principal, float]] = {}

    def issue(self, principal: Principal) -> str:
        """签发会话 token。"""
        token = secrets.token_urlsafe(32)
        self._sessions[token] = (principal, self._clock() + self._ttl)
        return token

    def authenticate(self, token: str) -> Principal:
        """校验 token 并返回身份；无效或过期统一报错，防止枚举。"""
        item = self._sessions.get(token)
        if item is None:
            raise SecurityError("会话不存在或无权访问")
        principal, expires = item
        if self._clock() > expires:
            self._sessions.pop(token, None)
            raise SecurityError("会话不存在或无权访问")
        return principal

    def revoke(self, token: str) -> None:
        """强制下线。"""
        self._sessions.pop(token, None)


# ---------------------------------------------------------------- 授权策略
@dataclass(frozen=True)
class PolicyRule:
    action: str
    resource_type: str
    roles: frozenset[str]
    owner_only: bool = False
    require_mfa: bool = False


def default_policies() -> tuple[PolicyRule, ...]:
    """默认策略表。表里没有组合的动作一律拒绝（fail-closed）。"""
    return (
        PolicyRule("read", "document", frozenset({"student", "teacher", "admin"})),
        PolicyRule(
            "read",
            "grade",
            frozenset({"student", "teacher", "admin"}),
            owner_only=True,
        ),
        PolicyRule(
            "delete",
            "document",
            frozenset({"teacher", "admin"}),
            require_mfa=True,
        ),
    )


_OWNER_BYPASS = frozenset({"teacher", "admin"})


class PolicyEngine:
    """deny-first + 未登记默认拒绝。"""

    def __init__(self, rules: tuple[PolicyRule, ...]):
        self._rules = {(rule.action, rule.resource_type): rule for rule in rules}

    def check(
        self,
        principal: Principal,
        action: str,
        *,
        resource_type: str,
        owner: str,
        clearance: int,
        tenant: str,
    ) -> bool:
        """全部拒绝条件先判完，再放行。"""
        if tenant != principal.tenant:
            raise SecurityError("跨租户访问")
        if principal.clearance < clearance:
            raise SecurityError("密级不足")

        rule = self._rules.get((action, resource_type))
        if rule is None:
            raise SecurityError("未登记的动作")
        if not (principal.roles & rule.roles):
            raise SecurityError("角色无权")
        if (
            rule.owner_only
            and owner != principal.user
            and not (principal.roles & _OWNER_BYPASS)
        ):
            raise SecurityError("非资源所有者")
        if rule.require_mfa and not principal.mfa:
            raise SecurityError("缺少二次验证")
        return True


# ---------------------------------------------------------------- 审计
class AuditLog:
    """基于 sqlite 的哈希链审计。只写不读回生成上下文。

    每次操作独立开连接、用完立即关闭，避免 Windows 上临时目录被占用。
    """

    def __init__(self, path: str | Path, key: bytes):
        self.path = Path(path)
        self.key = key
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path))
        try:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS audit ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "prev TEXT NOT NULL,"
                "payload TEXT NOT NULL,"
                "mac TEXT NOT NULL)"
            )
            connection.commit()
            row = connection.execute(
                "SELECT mac FROM audit ORDER BY id DESC LIMIT 1"
            ).fetchone()
        finally:
            connection.close()
        self._last = row[0] if row else ""

    def _mac(self, prev: str, payload: str) -> str:
        return hmac.new(
            self.key, (prev + payload).encode("utf-8"), hashlib.sha256
        ).hexdigest()

    def emit(
        self, context: RequestContext, action: str, decision: str, reason: str
    ) -> None:
        """写入一条审计记录，并接到哈希链尾部。"""
        body = {
            "ts": round(time.time(), 3),
            "tenant": context.principal.tenant,
            "user": context.principal.user,
            "request_id": context.request_id,
            "action": action,
            "decision": decision,
            "reason": reason,
        }
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        mac = self._mac(self._last, payload)
        connection = sqlite3.connect(str(self.path))
        try:
            with connection:
                connection.execute(
                    "INSERT INTO audit(prev, payload, mac) VALUES(?,?,?)",
                    (self._last, payload, mac),
                )
        finally:
            connection.close()
        self._last = mac

    def tail(self) -> str:
        """返回当前链尾，可用于外部锚定。"""
        return self._last

    def verify(self, anchor: str | None = None) -> bool:
        """校验整条链；给定 anchor 时同时核对链尾。"""
        connection = sqlite3.connect(str(self.path))
        try:
            rows = connection.execute(
                "SELECT prev, payload, mac FROM audit ORDER BY id"
            ).fetchall()
        finally:
            connection.close()

        prev = ""
        for row_prev, payload, mac in rows:
            if row_prev != prev:
                return False
            if self._mac(prev, payload) != mac:
                return False
            prev = mac
        if anchor is not None and anchor != prev:
            return False
        return True


__all__ = [
    "AuditLog",
    "PolicyEngine",
    "PolicyRule",
    "Principal",
    "RequestContext",
    "SecurityError",
    "SessionStore",
    "USER_FIELDS",
    "UserTable",
    "authenticate_user",
    "build_principal",
    "canonical",
    "default_policies",
    "demo_principal",
    "hash_password",
    "load_principals",
    "load_user_table",
    "redact",
    "verify_password",
]
