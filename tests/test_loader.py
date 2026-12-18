"""知识目录加载器测试：全离线，只用临时目录，不访问网络。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from retrieval.chunker import chunk_document
from retrieval.index import HybridIndex
from retrieval.loader import load_documents
from security_common import demo_principal


class LoaderTest(unittest.TestCase):
    """验证加载器的取舍：标题、id、跳过规则、编码兜底、权限传参。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, name: str, text: str, encoding: str = "utf-8") -> Path:
        """在临时目录里写一个文件，自动补建子目录。"""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding=encoding)
        return path

    def test_markdown_uses_h1_title(self):
        """Markdown 文件用一级标题当文档标题。"""
        self.write("guide.md", "# 列表用法\n\n列表可以用 append 追加元素。\n")
        documents = load_documents(self.root)
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].title, "列表用法")

    def test_text_uses_filename_title(self):
        """纯文本文件没有标题行，退回文件名。"""
        self.write("课程安排.txt", "课程安排在周一，请提前十分钟到教室。")
        documents = load_documents(self.root)
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].title, "课程安排")

    def test_id_uses_relative_path(self):
        """文档 id 取相对路径，保留目录层级，去掉后缀。"""
        self.write("school/guide.md", "# 指南\n\n正文内容。")
        documents = load_documents(self.root)
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].id, "school/guide")

    def test_skip_unsupported_suffix(self):
        """pdf、docx 这类不支持的格式直接跳过，不尝试解析。"""
        self.write("手册.pdf", "看起来像文本但不是 txt")
        self.write("说明.md", "# 说明\n\n正文内容。")
        documents = load_documents(self.root)
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].id, "说明")

    def test_skip_hidden_files(self):
        """点开头的隐藏文件跳过，避免把编辑器临时文件当资料。"""
        self.write(".draft.md", "# 草稿\n\n未完成的内容。")
        self.write("正式.md", "# 正式\n\n已完成的内容。")
        documents = load_documents(self.root)
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].title, "正式")

    def test_skip_empty_file(self):
        """空文件或全空白文件不产生文档。"""
        self.write("空白.md", "   \n\n  ")
        documents = load_documents(self.root)
        self.assertEqual(documents, [])

    def test_permission_fields_from_arguments(self):
        """权限字段由调用方传入，加载器不自己猜。"""
        self.write("受限.md", "# 受限\n\n生产令牌只允许管理员查看。")
        documents = load_documents(
            self.root,
            tenant="school-b",
            sensitivity="restricted",
            readers=frozenset({"admin"}),
            min_clearance=3,
        )
        self.assertEqual(len(documents), 1)
        document = documents[0]
        self.assertEqual(document.tenant, "school-b")
        self.assertEqual(document.sensitivity, "restricted")
        self.assertEqual(document.readers, frozenset({"admin"}))
        self.assertEqual(document.min_clearance, 3)

    def test_gbk_file_is_readable(self):
        """GBK 编码的中文文件要能读出来，不能因为编码直接丢掉。"""
        self.write("旧资料.txt", "这是一份用 GBK 保存的旧资料。", encoding="gbk")
        documents = load_documents(self.root)
        self.assertEqual(len(documents), 1)
        self.assertIn("GBK", documents[0].text)

    def test_missing_directory_returns_empty(self):
        """目录不存在时返回空列表，不抛异常。"""
        documents = load_documents(self.root / "不存在")
        self.assertEqual(documents, [])

    def test_loaded_documents_are_searchable(self):
        """加载 -> 切块 -> 建索引 -> 检索，能被普通学生身份命中。"""
        self.write(
            "python.md",
            "# Python 列表\n\nPython 列表用方括号表示。列表可以用 append 追加元素。",
        )
        documents = load_documents(self.root)
        self.assertEqual(len(documents), 1)

        chunks = []
        for document in documents:
            chunks.extend(chunk_document(document))
        self.assertGreater(len(chunks), 0)

        index = HybridIndex(chunks)
        hits = index.search("列表怎么追加元素", demo_principal())
        self.assertGreater(len(hits), 0)
        self.assertIn("append", hits[0].chunk.text)


if __name__ == "__main__":
    unittest.main()
