"""知识目录加载器：把文件夹里的 txt / md 读成 Document。

约定（与 README 第六节一致）：
1. 只认 .txt 与 .md，其余后缀跳过，不做格式猜测；
2. 以点开头的隐藏文件跳过，避免把编辑器临时文件当成资料；
3. 文档 id 取相对路径且不含后缀，例如 school/guide.md -> school/guide，
   这样同一份资料挪到子目录后仍能看出归属，也不会和别处重名；
4. 标题优先取 Markdown 的一级标题，没有就用文件名；
5. 编码先按 utf-8 读，失败再按 gbk 读（Windows 上常见），都失败就跳过该文件。

权限字段由调用方传入默认值，单份资料可以用同名 .meta.json 覆盖，
例如 路由.md 配 路由.meta.json。配置写错时跳过该资料而不是退回默认值：
默认值是“全校可见”，配置失误不应该变成一次泄密。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.models import Document

SUPPORTED_SUFFIXES = (".txt", ".md")
# 同名权限配置的后缀：foo.md 对应 foo.meta.json。
META_SUFFIX = ".meta.json"

DEFAULT_TENANT = "school-a"
DEFAULT_SENSITIVITY = "internal"
DEFAULT_READERS = frozenset({"*"})
DEFAULT_CLEARANCE = 1


def read_text(path: Path) -> str | None:
    """读取文本；编码不认或文件读不了时返回 None，交给上层跳过。"""
    for encoding in ("utf-8", "gbk"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
        except OSError:
            return None
    return None


def extract_title(path: Path, text: str | None) -> str:
    """取标题：Markdown 一级标题优先，否则退回文件名。"""
    if text:
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("# "):
                title = stripped[2:].strip()
                if title:
                    return title
    return path.stem


def build_document_id(path: Path, root: Path) -> str:
    """用相对路径当 id，统一成正斜杠，去掉后缀。"""
    relative = path.relative_to(root)
    joined = "/".join(relative.parts)
    for suffix in SUPPORTED_SUFFIXES:
        if joined.lower().endswith(suffix):
            return joined[: -len(suffix)]
    return joined


def meta_file_for(path: Path) -> Path:
    """同名权限配置文件：foo.md 对应 foo.meta.json。"""
    return path.with_name(path.stem + META_SUFFIX)


def read_meta_file(path: Path) -> dict[str, Any] | None:
    """读取同名权限配置；没有该文件返回 None，内容不合法抛 ValueError。"""
    meta_path = meta_file_for(path)
    if not meta_path.is_file():
        return None

    raw = read_text(meta_path)
    if raw is None:
        raise ValueError("权限配置文件读不出来")

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError(f"权限配置不是合法 JSON：{error.msg}") from error

    if not isinstance(data, dict):
        raise ValueError("权限配置的顶层必须是对象")
    return data


def build_permissions(
    meta: dict[str, Any],
    default_tenant: str,
    default_sensitivity: str,
    default_readers: frozenset[str],
    default_clearance: int,
) -> dict[str, Any]:
    """校验权限配置并补全缺省字段；任何字段类型不对都抛 ValueError。"""
    tenant = meta.get("tenant", default_tenant)
    if not isinstance(tenant, str) or not tenant.strip():
        raise ValueError("tenant 必须是非空字符串")

    sensitivity = meta.get("sensitivity", default_sensitivity)
    if not isinstance(sensitivity, str) or not sensitivity.strip():
        raise ValueError("sensitivity 必须是非空字符串")

    final_readers = default_readers
    raw_readers = meta.get("readers", None)
    if raw_readers is not None:
        if not isinstance(raw_readers, list):
            raise ValueError("readers 必须是字符串数组")
        collected: list[str] = []
        for item in raw_readers:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("readers 里只能是非空字符串")
            collected.append(item.strip())
        final_readers = frozenset(collected)

    clearance = meta.get("min_clearance", default_clearance)
    # 布尔是 int 的子类，必须单独排除，否则 true 会被当成 1 密级。
    if isinstance(clearance, bool) or not isinstance(clearance, int):
        raise ValueError("min_clearance 必须是整数")
    if clearance < 0:
        raise ValueError("min_clearance 不能为负")

    return {
        "tenant": tenant.strip(),
        "sensitivity": sensitivity.strip(),
        "readers": final_readers,
        "min_clearance": clearance,
    }


def load_documents(
    root: Path,
    tenant: str = DEFAULT_TENANT,
    sensitivity: str = DEFAULT_SENSITIVITY,
    readers: frozenset[str] = DEFAULT_READERS,
    min_clearance: int = DEFAULT_CLEARANCE,
    warnings: list[str] | None = None,
) -> list[Document]:
    """递归读取目录下的文本资料；目录不存在时返回空列表，不抛异常。

    warnings 传列表时把跳过的原因追加进去，方便调用方统一展示；
    不传就直接打印。权限配置文件存在但写坏时，这份资料不会进索引。
    """
    folder = Path(root)
    if not folder.is_dir():
        return []

    documents: list[Document] = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file():
            continue
        if path.name.startswith("."):
            continue
        if path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue

        text = read_text(path)
        if text is None:
            continue
        if not text.strip():
            continue

        document_id = build_document_id(path, folder)
        try:
            meta = read_meta_file(path)
            if meta is None:
                final_tenant = tenant
                final_sensitivity = sensitivity
                final_readers = readers
                final_clearance = min_clearance
            else:
                permissions = build_permissions(
                    meta, tenant, sensitivity, readers, min_clearance
                )
                final_tenant = permissions["tenant"]
                final_sensitivity = permissions["sensitivity"]
                final_readers = permissions["readers"]
                final_clearance = permissions["min_clearance"]
        except ValueError as error:
            message = f"跳过《{document_id}》：权限配置有问题（{error}）"
            if warnings is None:
                print(message)
            else:
                warnings.append(message)
            continue

        document = Document(
            id=document_id,
            title=extract_title(path, text),
            text=text,
            source=f"file://{path.as_posix()}",
            tenant=final_tenant,
            sensitivity=final_sensitivity,
            readers=final_readers,
            min_clearance=final_clearance,
        )
        documents.append(document)

    return documents
