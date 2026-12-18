"""登录与会话测试：口令哈希、用户校验、会话签发与吊销、cookie 解析。

全部离线，不启动服务器、不访问网络。
"""

from __future__ import annotations

import json
import unittest

from apps.web_app import (
    MAX_BODY_BYTES,
    build_cleared_cookie,
    build_session_cookie,
    parse_login,
    read_session_token,
    resolve_session,
)
from security_common import (
    Principal,
    SecurityError,
    SessionStore,
    UserTable,
    authenticate_user,
    hash_password,
    verify_password,
)


class PasswordHashTest(unittest.TestCase):
    """口令只以 PBKDF2 哈希形式存储，校验失败一律返回 False。"""

    def test_round_trip(self):
        encoded = hash_password("correct-horse")
        self.assertTrue(verify_password("correct-horse", encoded))

    def test_wrong_password_rejected(self):
        encoded = hash_password("correct-horse")
        self.assertFalse(verify_password("correct-hors", encoded))
        self.assertFalse(verify_password("", encoded))

    def test_same_password_different_salt(self):
        """同一条口令两次哈希结果不同，说明盐是随机的。"""
        first = hash_password("same-password")
        second = hash_password("same-password")
        self.assertNotEqual(first, second)
        self.assertTrue(verify_password("same-password", first))
        self.assertTrue(verify_password("same-password", second))

    def test_empty_password_refused(self):
        with self.assertRaises(ValueError):
            hash_password("")

    def test_malformed_hash_rejected(self):
        """格式不对、算法不认识、字段缺失都返回 False，不抛异常。"""
        bad_values = [
            "",
            "plain-text",
            "pbkdf2_sha256$200000$aa",
            "pbkdf2_sha256$abc$aa$bb",
            "pbkdf2_sha256$0$aa$bb",
            "md5$1$aa$bb",
        ]
        for encoded in bad_values:
            self.assertFalse(verify_password("anything", encoded), encoded)


class AuthenticateUserTest(unittest.TestCase):
    """登录校验：只看用户名与口令，失败原因不对外区分。"""

    def setUp(self):
        self.principal = Principal(tenant="school-a", user="alice", clearance=1)
        self.table = UserTable(
            principals={"alice": self.principal},
            password_hashes={"alice": hash_password("alice123")},
        )

    def test_correct_password_returns_principal(self):
        result = authenticate_user(self.table, "alice", "alice123")
        self.assertIs(result, self.principal)

    def test_wrong_password_returns_none(self):
        self.assertIsNone(authenticate_user(self.table, "alice", "wrong"))

    def test_unknown_user_returns_none(self):
        self.assertIsNone(authenticate_user(self.table, "root", "alice123"))

    def test_user_without_password_cannot_login(self):
        """配置了口令的用户才能登录，没配的账号无法用空口令进来。"""
        table = UserTable(
            principals={"bob": Principal(tenant="school-a", user="bob")},
            password_hashes={},
        )
        self.assertIsNone(authenticate_user(table, "bob", ""))
        self.assertIsNone(authenticate_user(table, "bob", "anything"))


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now


class SessionStoreTest(unittest.TestCase):
    """会话：只有服务端签发的 token 才有效，过期与吊销后一律不认。"""

    def setUp(self):
        self.clock = FakeClock()
        self.store = SessionStore(clock=self.clock, ttl=60.0)
        self.principal = Principal(tenant="school-a", user="teacher", clearance=3)

    def test_issue_then_authenticate(self):
        token = self.store.issue(self.principal)
        self.assertEqual(self.store.authenticate(token), self.principal)

    def test_unknown_token_rejected(self):
        with self.assertRaises(SecurityError):
            self.store.authenticate("forged-token")

    def test_expired_token_rejected(self):
        token = self.store.issue(self.principal)
        self.clock.now += 61.0
        with self.assertRaises(SecurityError):
            self.store.authenticate(token)

    def test_revoked_token_rejected(self):
        token = self.store.issue(self.principal)
        self.store.revoke(token)
        with self.assertRaises(SecurityError):
            self.store.authenticate(token)

    def test_tokens_are_distinct(self):
        first = self.store.issue(self.principal)
        second = self.store.issue(self.principal)
        self.assertNotEqual(first, second)


class LoginBodyTest(unittest.TestCase):
    """登录请求体解析：只认 user 与 password。"""

    def test_normal_login(self):
        body = json.dumps({"user": " alice ", "password": " a b "}).encode("utf-8")
        user, password = parse_login(body)
        self.assertEqual(user, "alice")
        # 口令首尾空格是口令的一部分，不能被悄悄去掉。
        self.assertEqual(password, " a b ")

    def test_missing_user(self):
        with self.assertRaises(ValueError):
            parse_login(json.dumps({"password": "x"}).encode("utf-8"))

    def test_missing_password(self):
        with self.assertRaises(ValueError):
            parse_login(json.dumps({"user": "alice"}).encode("utf-8"))

    def test_empty_password(self):
        with self.assertRaises(ValueError):
            parse_login(json.dumps({"user": "alice", "password": ""}).encode("utf-8"))

    def test_broken_json(self):
        with self.assertRaises(ValueError):
            parse_login(b"{oops")

    def test_oversized_body(self):
        with self.assertRaises(ValueError):
            parse_login(b"x" * (MAX_BODY_BYTES + 1))


class CookieTest(unittest.TestCase):
    """cookie 属性与解析：token 只放在 HttpOnly cookie 里。"""

    def test_cookie_attributes(self):
        header = build_session_cookie("abc123", 3600)
        self.assertIn("aegis_session=abc123", header)
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Strict", header)
        self.assertIn("Max-Age=3600", header)

    def test_cleared_cookie_expires_immediately(self):
        header = build_cleared_cookie()
        self.assertIn("Max-Age=0", header)

    def test_read_token_from_cookie_header(self):
        header = "other=1; aegis_session=token-value; last=2"
        self.assertEqual(read_session_token(header), "token-value")

    def test_missing_cookie_returns_empty(self):
        self.assertEqual(read_session_token(None), "")
        self.assertEqual(read_session_token(""), "")
        self.assertEqual(read_session_token("other=1"), "")


class ResolveSessionTest(unittest.TestCase):
    """把 cookie 换成身份：没有或失效都不给身份。"""

    def setUp(self):
        self.store = SessionStore(ttl=60.0)
        self.principal = Principal(tenant="school-a", user="alice")

    def test_valid_token_resolves_principal(self):
        token = self.store.issue(self.principal)
        principal, reason = resolve_session(self.store, f"aegis_session={token}")
        self.assertEqual(reason, "")
        self.assertEqual(principal, self.principal)

    def test_missing_cookie_rejected(self):
        principal, reason = resolve_session(self.store, None)
        self.assertIsNone(principal)
        self.assertIn("未登录", reason)

    def test_forged_token_rejected(self):
        principal, reason = resolve_session(self.store, "aegis_session=forged")
        self.assertIsNone(principal)
        self.assertIn("失效", reason)


if __name__ == "__main__":
    unittest.main()
