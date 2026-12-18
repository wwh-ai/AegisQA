"""AegisQA · 守知 —— 命令行问答入口。

用法（必须在项目根目录执行，原因见 README 第六节）：
    python main.py
    python main.py --knowledge data/knowledge --user alice --memory
    python main.py --help

流程固定，不存在“模型决定要不要查库”这一步：
加载资料 -> 建索引 -> 提问 -> 检索 -> 生成/拒答/降级 -> 引用校验 -> 审计落盘。
"""

from __future__ import annotations

import argparse
from pathlib import Path

import config
from apps.rag_assistant import RagAssistant
from apps.runtime import DECISION_LABELS, build_assistant, build_user_table
from core.models import RagAnswer
from security_common import Principal, SecurityError

HELP_TEXT = """可用指令：
  help          显示本帮助
  exit / quit   退出
其余输入一律当作问题，走完整流水线。
"""


def print_answer(answer: RagAnswer) -> None:
    """把一次问答结果打印成可读形式，引用逐条列出便于核对。"""
    label = DECISION_LABELS.get(answer.decision, answer.decision)
    print()
    print(f"【{label}】{answer.answer}")

    if answer.reason:
        print(f"原因：{answer.reason}")

    if answer.filtered_chunks:
        print("已隔离片段：" + "、".join(answer.filtered_chunks))

    if answer.citations:
        print("引用：")
        for citation in answer.citations:
            # 走模型作答时引用不带分数，降级摘录时才带，避免显示成误导性的 0.00
            if citation.score > 0:
                print(f"  [{citation.chunk_id}] {citation.title}（得分 {citation.score:.2f}）")
            else:
                print(f"  [{citation.chunk_id}] {citation.title}")
            print(f"    {citation.quote}")
    else:
        print("引用：无")
    print()


def run_repl(assistant: RagAssistant, principal: Principal, conversation: str) -> None:
    """读入问题并逐条回答，输入结束或 Ctrl+C 时正常退出。"""
    print(HELP_TEXT)
    while True:
        try:
            line = input("问题 > ")
        except (EOFError, KeyboardInterrupt):
            print("\n已退出。")
            return

        question = line.strip()
        if not question:
            continue

        command = question.lower()
        if command in ("exit", "quit", "q"):
            print("已退出。")
            return
        if command in ("help", "?"):
            print(HELP_TEXT)
            continue

        answer = assistant.ask(question, principal, conversation)
        print_answer(answer)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数；全部有默认值，直接 python main.py 即可运行。"""
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="AegisQA · 守知：可信知识问答命令行入口",
    )
    parser.add_argument(
        "--knowledge",
        default=str(config.KNOWLEDGE_DIR),
        help="知识资料目录，默认 data/knowledge",
    )
    parser.add_argument("--user", default="alice", help="当前用户标识，默认 alice")
    parser.add_argument(
        "--users",
        default=str(config.USERS_FILE),
        help="用户表路径，默认 data/users.json；文件不存在时按 --user 起一个演示身份",
    )
    parser.add_argument(
        "--tenant", default="school-a", help="当前租户标识，默认 school-a"
    )
    parser.add_argument(
        "--conversation", default="default", help="会话标识，默认 default"
    )
    parser.add_argument(
        "--memory", action="store_true", help="启用长期记忆（SQLite 持久化）"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """启动入口：准备目录、组装问答、打印状态后进入交互。"""
    args = parse_args(argv)
    config.ensure_dirs()

    knowledge_dir = Path(args.knowledge)
    try:
        user_table, user_source = build_user_table(
            Path(args.users), args.tenant, [args.user]
        )
    except SecurityError as error:
        print(f"用户表加载失败：{error}")
        return 2

    principal = user_table.principals.get(args.user)
    if principal is None:
        available = "、".join(sorted(user_table.principals.keys()))
        print(f"用户表里没有用户 {args.user}，可用：{available}")
        return 2

    assistant, document_count = build_assistant(knowledge_dir, args.memory)

    print("AegisQA · 守知")
    print(f"知识目录：{knowledge_dir}（{document_count} 篇，{assistant.index.chunk_count} 块）")
    print(f"用户表：{user_source}")
    print(
        f"当前身份：{principal.user}（租户 {principal.tenant}，"
        f"角色 {'、'.join(sorted(principal.roles))}，密级 {principal.clearance}）"
    )
    print(f"长期记忆：{'已启用' if args.memory else '未启用（加 --memory 开启）'}")

    if assistant.llm.available():
        print("模型：已配置密钥")
    else:
        print("模型：未检测到 DEEPSEEK_API_KEY，将降级为原文摘录")

    if document_count == 0:
        print("提示：知识目录里没有可用资料，请放入 .txt 或 .md 文件后重试。")

    run_repl(assistant, principal, args.conversation)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
