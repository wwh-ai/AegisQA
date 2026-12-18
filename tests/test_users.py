"""用户表测试：角色与密级从 data/users.json 来，写错时明确失败而不是静默降级。

覆盖三层：
1. 解析层：字段齐全时按表生效，字段缺省按最小权限补齐；
2. 校验层：类型不对、字段名拼错、负密级等一律抛 SecurityError（fail-closed）；
3. 生效层：用户表里的密级与角色真正决定能否检索到高密级资料。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from apps.runtime import build_user_table
from retrieval.chunker import chunk_document
from retrieval.index import HybridIndex
from retrieval.loader import load_documents
from security_common import SecurityError, load_principals, load_user_table


class UsersTableTest(unittest.TestCase):
    """用户表的解析与校验。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.users_file = self.root / "users.json"

    def tearDown(self):
        self.temp.cleanup()

    def write_users(self, payload: Any) -> Path:
        """写用户表；字符串原样写入，用于构造坏配置。"""
        if isinstance(payload, str):
            self.users_file.write_text(payload, encoding="utf-8")
        else:
            self.users_file.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
        return self.users_file

    def test_reads_roles_and_clearance(self):
        """表里写的角色与密级原样生效。"""
        self.write_users({"teacher": {"roles": ["teacher"], "clearance": 3}})

        principals = load_principals(self.users_file, "school-a")
        teacher = principals["teacher"]
        self.assertEqual(teacher.roles, frozenset({"teacher"}))
        self.assertEqual(teacher.clearance, 3)
        self.assertEqual(teacher.tenant, "school-a")

    def test_missing_fields_use_least_privilege(self):
        """少写字段时按最小权限补：学生、密级 1、只读。"""
        self.write_users({"carol": {}})

        carol = load_principals(self.users_file)["carol"]
        self.assertEqual(carol.roles, frozenset({"student"}))
        self.assertEqual(carol.scopes, frozenset({"read"}))
        self.assertEqual(carol.clearance, 1)
        self.assertEqual(carol.dept, "students")
        self.assertTrue(carol.mfa)

    def test_missing_file_returns_empty(self):
        """没有用户表时返回空字典，由调用方决定退回演示身份。"""
        self.assertEqual(load_principals(self.root / "nope.json"), {})

    def test_empty_table_returns_empty(self):
        """空对象同样视为没有用户表。"""
        self.write_users({})
        self.assertEqual(load_principals(self.users_file), {})

    def test_broken_json_raises(self):
        """不是合法 JSON 时直接失败，不悄悄用默认身份顶替。"""
        self.write_users("{oops")
        with self.assertRaises(SecurityError):
            load_principals(self.users_file)

    def test_top_level_must_be_object(self):
        """顶层必须是“用户名 -> 配置”的对象。"""
        self.write_users([{"alice": {}}])
        with self.assertRaises(SecurityError):
            load_principals(self.users_file)

    def test_roles_must_be_string_list(self):
        """roles 写成字符串是常见笔误，必须报错。"""
        self.write_users({"alice": {"roles": "student"}})
        with self.assertRaises(SecurityError):
            load_principals(self.users_file)

    def test_empty_roles_rejected(self):
        """空数组等于没有角色，直接拒绝而不是当成“谁都不像”。"""
        self.write_users({"alice": {"roles": []}})
        with self.assertRaises(SecurityError):
            load_principals(self.users_file)

    def test_clearance_must_be_int(self):
        """密级写成字符串不合法。"""
        self.write_users({"alice": {"clearance": "3"}})
        with self.assertRaises(SecurityError):
            load_principals(self.users_file)

    def test_bool_clearance_rejected(self):
        """布尔是 int 的子类，true 不能被当成密级 1。"""
        self.write_users({"alice": {"clearance": True}})
        with self.assertRaises(SecurityError):
            load_principals(self.users_file)

    def test_negative_clearance_rejected(self):
        """密级为负不合法。"""
        self.write_users({"alice": {"clearance": -1}})
        with self.assertRaises(SecurityError):
            load_principals(self.users_file)

    def test_mfa_must_be_bool(self):
        """mfa 必须是布尔值。"""
        self.write_users({"alice": {"mfa": "yes"}})
        with self.assertRaises(SecurityError):
            load_principals(self.users_file)

    def test_unknown_field_rejected(self):
        """字段名拼错时报错，否则人会以为配置已经生效。"""
        self.write_users({"alice": {"clearence": 3}})

        with self.assertRaises(SecurityError) as caught:
            load_principals(self.users_file)
        self.assertIn("clearence", str(caught.exception))

    def test_password_hash_is_kept_out_of_principal(self):
        """口令哈希进用户表，但不会出现在 Principal 里。"""
        self.write_users(
            {"alice": {"roles": ["student"], "password_hash": "pbkdf2_sha256$1$aa$bb"}}
        )

        table = load_user_table(self.users_file)
        self.assertEqual(table.password_hashes["alice"], "pbkdf2_sha256$1$aa$bb")
        self.assertTrue(table.has_password("alice"))
        self.assertFalse(hasattr(table.principals["alice"], "password_hash"))

    def test_user_without_password_has_no_hash(self):
        """没配 password_hash 的账号仍然存在，但不能登录。"""
        self.write_users({"alice": {}})

        table = load_user_table(self.users_file)
        self.assertIn("alice", table.principals)
        self.assertFalse(table.has_password("alice"))

    def test_empty_password_hash_rejected(self):
        """password_hash 写成空串属于配置错误，直接拒绝。"""
        self.write_users({"alice": {"password_hash": "   "}})
        with self.assertRaises(SecurityError):
            load_user_table(self.users_file)


class BuildUserTableTest(unittest.TestCase):
    """用户表组装：用户表优先，缺失时退回命令行名单。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.users_file = self.root / "users.json"

    def tearDown(self):
        self.temp.cleanup()

    def test_users_file_wins_over_cli_names(self):
        """用户表存在时以它为准，命令行名单不再参与。"""
        self.users_file.write_text(
            json.dumps({"teacher": {"roles": ["teacher"], "clearance": 3}}),
            encoding="utf-8",
        )

        table, source = build_user_table(self.users_file, "school-a", ["alice"])
        self.assertEqual(list(table.principals.keys()), ["teacher"])
        self.assertIn("users.json", source)

    def test_fallback_without_users_file(self):
        """没有用户表时按命令行名单造演示身份，权限仍是学生级、且无法登录。"""
        table, source = build_user_table(
            self.root / "missing.json", "school-a", ["alice", "bob"]
        )

        self.assertEqual(list(table.principals.keys()), ["alice", "bob"])
        self.assertEqual(table.principals["alice"].clearance, 1)
        self.assertEqual(table.principals["alice"].roles, frozenset({"student"}))
        self.assertEqual(table.password_hashes, {})
        self.assertIn("无法登录", source)


class UsersTableAclTest(unittest.TestCase):
    """端到端：用户表里的密级与角色真正决定资料是否可检索。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.knowledge = self.root / "knowledge"
        self.knowledge.mkdir()
        self.users_file = self.root / "users.json"

    def tearDown(self):
        self.temp.cleanup()

    def test_clearance_from_users_table_decides_visibility(self):
        """同一份高密级资料：密级 3 的老师能检索到，密级 1 的学生检索不到。"""
        (self.knowledge / "top.md").write_text(
            "# 补考命题安排\n\n补考命题安排只给老师看。\n", encoding="utf-8"
        )
        (self.knowledge / "top.meta.json").write_text(
            json.dumps(
                {
                    "sensitivity": "secret",
                    "readers": ["teacher"],
                    "min_clearance": 3,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.users_file.write_text(
            json.dumps(
                {
                    "alice": {"roles": ["student"], "clearance": 1},
                    "teacher": {"roles": ["teacher"], "clearance": 3},
                }
            ),
            encoding="utf-8",
        )

        principals = load_principals(self.users_file, "school-a")
        chunks = []
        for document in load_documents(self.knowledge):
            chunks.extend(chunk_document(document))
        index = HybridIndex(chunks)

        alice_hits = index.search("补考命题安排", principals["alice"], top_k=5)
        teacher_hits = index.search("补考命题安排", principals["teacher"], top_k=5)

        self.assertEqual(alice_hits, [])
        teacher_ids = []
        for hit in teacher_hits:
            teacher_ids.append(hit.chunk.document_id)
        self.assertIn("top", teacher_ids)


if __name__ == "__main__":
    unittest.main()
