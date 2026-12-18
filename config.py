"""项目配置：集中管理密钥、模型与路径。

约定：所有密钥只从环境变量读取，不写进代码，也不进版本库。
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
KNOWLEDGE_DIR = DATA_DIR / "knowledge"
AUDIT_DIR = DATA_DIR / "audit"
USERS_FILE = DATA_DIR / "users.json"
MEMORY_DB = DATA_DIR / "memory.sqlite3"

API_KEY_ENV = "DEEPSEEK_API_KEY"
DEFAULT_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

REQUEST_TIMEOUT = 30.0
MAX_OUTPUT_TOKENS = 800


def api_key() -> str | None:
    """读取 API Key，缺失时返回 None，由上层降级而不是崩溃。"""
    value = os.getenv(API_KEY_ENV)
    return value.strip() if value and value.strip() else None


def ensure_dirs() -> None:
    """确保运行期需要的目录存在。"""
    for folder in (KNOWLEDGE_DIR, AUDIT_DIR):
        folder.mkdir(parents=True, exist_ok=True)
