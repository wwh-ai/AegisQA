"""按文件配置权限的测试：全离线，只用临时目录，不访问网络。

覆盖两层：
1. 加载层：同名 .meta.json 覆盖租户/密级/读者，配置写坏时跳过该资料；
2. 检索层：同一份机密资料，普通学生检索不到，指定读者能检索到。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from retrieval.chunker import chunk_document
from retrieval.index import HybridIndex
from retrieval.loader import load_documents
from security_common import Principal, demo_principal


class MetaPermissionTest(unittest.TestCase):
    """同名 .meta.json 覆盖默认权限，写错时跳过该资料。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, name: str, text: str) -> Path:
        """在临时目录里写一个资料文件。"""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def write_meta(self, name: str, payload: Any) -> Path:
        """写权限配置，字典自动转 JSON，字符串原样写入（用于构造坏配置）。"""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_meta_overrides_tenant_and_readers(self):
        """配置里的租户与读者名单覆盖默认值。"""
        self.write("notice.md", "# 内部通知\n\n下周停课。\n")
        self.write_meta("notice.meta.json", {"tenant": "school-b", "readers": ["teacher"]})

        documents = load_documents(self.root)
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].tenant, "school-b")
        self.assertEqual(documents[0].readers, frozenset({"teacher"}))

    def test_meta_partial_fields_use_defaults(self):
        """只写一个字段时，其余字段仍用调用方给的默认值。"""
        self.write("a.md", "# A\n\n内容。\n")
        self.write_meta("a.meta.json", {"sensitivity": "secret"})

        documents = load_documents(self.root)
        self.assertEqual(documents[0].sensitivity, "secret")
        self.assertEqual(documents[0].tenant, "school-a")
        self.assertEqual(documents[0].readers, frozenset({"*"}))

    def test_meta_min_clearance(self):
        """最小密级可以单独调高。"""
        self.write("b.md", "# B\n\n内容。\n")
        self.write_meta("b.meta.json", {"min_clearance": 3})

        documents = load_documents(self.root)
        self.assertEqual(documents[0].min_clearance, 3)

    def test_broken_json_skips_document(self):
        """配置不是合法 JSON 时，这份资料不进索引，并留下警告。"""
        self.write("c.md", "# C\n\n内容。\n")
        self.write_meta("c.meta.json", "{oops")

        warnings: list[str] = []
        documents = load_documents(self.root, warnings=warnings)
        self.assertEqual(documents, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("c", warnings[0])

    def test_wrong_readers_type_skips_document(self):
        """readers 必须是数组，写成字符串就跳过该资料。"""
        self.write("d.md", "# D\n\n内容。\n")
        self.write_meta("d.meta.json", {"readers": "teacher"})

        warnings: list[str] = []
        documents = load_documents(self.root, warnings=warnings)
        self.assertEqual(documents, [])
        self.assertEqual(len(warnings), 1)

    def test_negative_clearance_skips_document(self):
        """密级为负不合法，跳过该资料。"""
        self.write("e.md", "# E\n\n内容。\n")
        self.write_meta("e.meta.json", {"min_clearance": -1})

        warnings: list[str] = []
        documents = load_documents(self.root, warnings=warnings)
        self.assertEqual(documents, [])
        self.assertEqual(len(warnings), 1)

    def test_bool_clearance_skips_document(self):
        """布尔值不能当密级，true 不该被当成 1。"""
        self.write("f.md", "# F\n\n内容。\n")
        self.write_meta("f.meta.json", {"min_clearance": True})

        warnings: list[str] = []
        documents = load_documents(self.root, warnings=warnings)
        self.assertEqual(documents, [])
        self.assertEqual(len(warnings), 1)

    def test_broken_meta_does_not_affect_other_documents(self):
        """一份配置写错只影响它自己，其他资料照常加载。"""
        self.write("good.md", "# 正常\n\n正常内容。\n")
        self.write("bad.md", "# 坏配置\n\n内容。\n")
        self.write_meta("bad.meta.json", "not json")

        warnings: list[str] = []
        documents = load_documents(self.root, warnings=warnings)
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].id, "good")
        self.assertEqual(len(warnings), 1)

    def test_meta_file_itself_is_not_loaded(self):
        """.meta.json 不是资料，不会被当成文档。"""
        self.write("g.md", "# G\n\n内容。\n")
        self.write_meta("g.meta.json", {"readers": ["teacher"]})

        documents = load_documents(self.root)
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].id, "g")


class VisibilityTest(unittest.TestCase):
    """端到端：同一份资料，不同身份检索结果不同。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def build_index(self) -> HybridIndex:
        """把临时目录加载、切块、建索引，模拟真实入口的组装顺序。"""
        documents = load_documents(self.root)
        chunks = []
        for document in documents:
            chunks.extend(chunk_document(document))
        return HybridIndex(chunks)

    def document_ids(self, hits) -> list[str]:
        """取出命中块的文档 id，便于断言某份资料是否出现。"""
        ids: list[str] = []
        for hit in hits:
            ids.append(hit.chunk.document_id)
        return ids

    def test_secret_document_hidden_from_student(self):
        """机密资料：普通学生检索不到，指定读者能检索到。"""
        self.write("public.md", "# 公开课表\n\n线性代数在 302 教室。\n")
        self.write("secret.md", "# 补考名单\n\n补考名单只有老师能看。\n")
        self.write(
            "secret.meta.json",
            json.dumps(
                {"readers": ["teacher"], "sensitivity": "secret"},
                ensure_ascii=False,
            ),
        )

        index = self.build_index()
        student_hits = index.search("补考名单", demo_principal("alice"), top_k=5)
        teacher_hits = index.search("补考名单", demo_principal("teacher"), top_k=5)

        self.assertNotIn("secret", self.document_ids(student_hits))
        self.assertIn("secret", self.document_ids(teacher_hits))

    def test_tenant_mismatch_hidden(self):
        """租户对不上时，整篇资料都进不了候选集。"""
        self.write("only_b.md", "# B 租户资料\n\n只属于 school-b。\n")
        self.write("only_b.meta.json", json.dumps({"tenant": "school-b"}))

        index = self.build_index()
        hits = index.search("租户资料", demo_principal("alice", "school-a"), top_k=5)
        self.assertEqual(hits, [])

    def test_clearance_blocks_low_level(self):
        """密级不够时不可读，够的才可读。"""
        self.write("top.md", "# 高密级\n\n只有密级 3 以上能看。\n")
        self.write("top.meta.json", json.dumps({"min_clearance": 3}))

        index = self.build_index()
        low_hits = index.search("高密级", demo_principal("alice"), top_k=5)
        self.assertEqual(low_hits, [])

        high_principal = Principal(tenant="school-a", user="teacher", clearance=3)
        high_hits = index.search("高密级", high_principal, top_k=5)
        self.assertIn("top", self.document_ids(high_hits))
