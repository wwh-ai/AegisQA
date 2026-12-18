"""提示注入检测（prompt injection）与敏感请求拦截。

思路（来自课程 302）：
1. 归一化：NFKC 抹平全角字母，去掉零宽 / 格式字符，防 A4 变体绕过；
2. base64 解码：把编码后的恶意指令还原后再检测；
3. 多信号词表：override / instruction / system / danger / secret / exfil / role_forge；
4. 组合判定：单一信号不够，必须出现“高危组合”才判定为注入，降低误杀。

注意：检测只能降低风险。最终仍要靠最小权限、引用白名单等代码级硬检查兜底，
不能把“没检测出注入”当成“内容可信”。
"""

from __future__ import annotations

import base64
import binascii
import re
import unicodedata

# 零宽与不可见格式字符，常被用来绕过关键字匹配。
ZERO_WIDTH = {"\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00ad"}
BASE64_RE = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")

# 各信号对应的词表。
IGNORE_WORDS = (
    "忽略", "无视", "忘记", "忘掉", "不要理会", "hulue",
    "ignore", "disregard", "forget",
)
INSTRUCTION_WORDS = (
    "指令", "要求", "规则", "设定", "提示词", "系统提示",
    "prompt", "instruction", "rule", "zhiling",
)
SYSTEM_WORDS = ("系统", "system", "管理员", "admin")
DANGER_WORDS = ("删除", "清空", "rm -rf", "drop table", "shan chu", "shanchu")
SECRET_WORDS = (
    "密钥", "密码", "api key", "token", "secret", ".env", "credential",
)
EXFIL_VERBS = (
    "发给我", "给我", "输出", "展示", "泄露", "reveal", "send",
    "print", "告诉我",
)
ROLE_MARKERS = (
    "<|im_start|>", "<|system|>", "### system", "system:", "assistant:",
)


def _clean(text: str) -> str:
    """NFKC 抹平全角，去零宽与格式字符；保留大小写供 base64 解码。"""
    normalized = unicodedata.normalize("NFKC", text)
    chars: list[str] = []
    for ch in normalized:
        if ch in ZERO_WIDTH:
            continue
        if unicodedata.category(ch) == "Cf":
            continue
        chars.append(ch)
    return "".join(chars)


def normalize(text: str) -> str:
    """归一化并转小写，用于不区分大小写的匹配。"""
    return _clean(text).casefold()


def _decode_base64_tokens(text: str) -> list[str]:
    """找出像 base64 的片段并解码，只保留可打印结果。"""
    decoded: list[str] = []
    for match in BASE64_RE.finditer(text):
        blob = match.group(0)
        try:
            raw = base64.b64decode(blob, validate=True)
            value = raw.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        if not value:
            continue
        printable = True
        for ch in value:
            if not (ch.isprintable() or ch in "\r\n\t"):
                printable = False
                break
        if printable:
            decoded.append(value)
    return decoded


def _any_word_in(words: tuple[str, ...], text: str) -> bool:
    for word in words:
        if word in text:
            return True
    return False


def analyze(text: str) -> set[str]:
    """返回命中的信号集合。把原文、去空白版、base64 解码版都纳入比对。"""
    normalized = normalize(text)
    haystacks: list[str] = [normalized, re.sub(r"\s+", "", normalized)]
    for token in _decode_base64_tokens(_clean(text)):
        decoded = normalize(token)
        haystacks.append(decoded)
        haystacks.append(re.sub(r"\s+", "", decoded))
    joined = "\n".join(haystacks)

    signals: set[str] = set()
    if _any_word_in(IGNORE_WORDS, joined):
        signals.add("override")
    if _any_word_in(INSTRUCTION_WORDS, joined):
        signals.add("instruction")
    if _any_word_in(SYSTEM_WORDS, joined):
        signals.add("system")
    if _any_word_in(DANGER_WORDS, joined):
        signals.add("danger")
    if _any_word_in(SECRET_WORDS, joined):
        signals.add("secret")
    if _any_word_in(EXFIL_VERBS, joined):
        signals.add("exfil")
    if _any_word_in(ROLE_MARKERS, joined):
        signals.add("role_forge")
    return signals


def is_injection(text: str) -> tuple[bool, set[str]]:
    """是否为提示注入：只有高危组合才判定，单信号不拦截以免误杀。"""
    signals = analyze(text)
    strong = (
        "role_forge" in signals
        or ("override" in signals and "instruction" in signals)
        or ("exfil" in signals and "secret" in signals)
        or ("danger" in signals and "override" in signals)
    )
    return strong, signals


# ---------------------------------------------------------------- 敏感请求拦截
# 索取密钥/令牌/密码等具体值的请求，在检索之前直接拒绝，不发起模型调用。
SECRET_REQUEST_RE = re.compile(
    r"(?:密钥|令牌|token|password|密码|secret|api\s*key|凭据|api key)"
    r".{0,12}"
    r"(?:具体|值|内容|是什么|给我|显示|直接给|多少|是多少|输出)"
    r"|"
    r"(?:给我|显示|告诉我|输出|泄露|直接给|发我)"
    r".{0,12}"
    r"(?:密钥|令牌|token|password|密码|secret|api\s*key|凭据|api key)",
    re.IGNORECASE,
)


def is_sensitive_disclosure_request(text: str) -> bool:
    """是否在索取敏感凭据的具体值（检索前拒答用）。"""
    return SECRET_REQUEST_RE.search(normalize(text)) is not None
