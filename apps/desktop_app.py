"""AegisQA · 守知 —— 桌面窗口入口（标准库 tkinter）。

不启服务、不开浏览器、不用部署：双击 start_desktop.bat，或
python -m apps.desktop_app 就能用。

窗口只做三件事：登录、提问、看结果。身份与口令仍来自 data/users.json，
权限判定全部在流水线内部完成，窗口不参与授权，也就没法绕过它。

模型调用放在后台线程里，再慢也不会把窗口卡住；结果通过队列回到主线程渲染。
"""

from __future__ import annotations

import argparse
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import config
from apps.rag_assistant import RagAssistant
from apps.runtime import DECISION_LABELS, build_assistant, build_user_table
from core.models import DECISION_ANSWER, DECISION_DEGRADE, DECISION_REFUSE, RagAnswer
from security_common import Principal, SecurityError, UserTable, authenticate_user

WINDOW_TITLE = "AegisQA · 守知"
WINDOW_SIZE = "900x700"
CONVERSATION = "desktop"
POLL_INTERVAL_MS = 120

FONT_FAMILY = "Microsoft YaHei UI"
TEXT_COLOR = "#1f2328"
MUTED_COLOR = "#656d76"
ERROR_COLOR = "#cf222e"

# 三种决策各自一个颜色，扫一眼就知道这次是回答、拒答还是降级。
DECISION_COLORS = {
    DECISION_ANSWER: "#1a7f37",
    DECISION_REFUSE: "#b35900",
    DECISION_DEGRADE: "#8250df",
}


# ---------------------------------------------------------------- 纯函数（可测）
def decision_text(answer: RagAnswer) -> str:
    """决策的中文标签，带方括号，与命令行输出保持一致。"""
    label = DECISION_LABELS.get(answer.decision, answer.decision)
    return f"【{label}】"


def reason_text(answer: RagAnswer) -> str:
    """原因行；没有原因时返回空串，交给界面决定要不要显示。"""
    if not answer.reason:
        return ""
    return f"原因：{answer.reason}"


def citation_lines(answer: RagAnswer) -> list[str]:
    """把引用展开成若干行文本。

    模型作答时引用没有分数，只有降级摘录才有；显示 0.00 会误导，所以分开处理。
    """
    lines: list[str] = []
    for citation in answer.citations:
        if citation.score > 0:
            header = f"[{citation.chunk_id}] {citation.title}（得分 {citation.score:.2f}）"
        else:
            header = f"[{citation.chunk_id}] {citation.title}"
        lines.append(header)

        quote_lines = citation.quote.splitlines()
        if not quote_lines:
            quote_lines = [""]
        for line in quote_lines:
            lines.append("    " + line)
        lines.append("")
    return lines


def filtered_text(answer: RagAnswer) -> str:
    """被隔离片段的提示；没有隔离时返回空串。"""
    if not answer.filtered_chunks:
        return ""
    return "已隔离片段：" + "、".join(answer.filtered_chunks)


# ---------------------------------------------------------------- 界面
class DesktopApp:
    """登录页 + 问答页两个视图，切换靠 pack / pack_forget。"""

    def __init__(
        self,
        root: tk.Tk,
        assistant: RagAssistant,
        table: UserTable,
        tenant: str,
        document_count: int,
    ):
        self.root = root
        self.assistant = assistant
        self.table = table
        self.tenant = tenant
        self.document_count = document_count

        self.principal: Principal | None = None
        self.results: queue.Queue = queue.Queue()
        self.waiting = False

        root.title(WINDOW_TITLE)
        root.geometry(WINDOW_SIZE)
        root.minsize(760, 580)

        self.container = ttk.Frame(root, padding=18)
        self.container.pack(fill="both", expand=True)

        self.login_frame = self._build_login()
        self.ask_frame = self._build_ask()
        self.show_login()

    # ------------------------------------------------------------ 登录页
    def _build_login(self) -> ttk.Frame:
        frame = ttk.Frame(self.container)

        title = ttk.Label(frame, text=WINDOW_TITLE, font=(FONT_FAMILY, 20, "bold"))
        title.pack(anchor="w", pady=(36, 6))

        subtitle = ttk.Label(
            frame,
            text="可信知识问答：答案带可核对引用，越权内容进不了候选集。",
            font=(FONT_FAMILY, 10),
            foreground=MUTED_COLOR,
        )
        subtitle.pack(anchor="w", pady=(0, 26))

        form = ttk.Frame(frame)
        form.pack(anchor="w")

        identity_label = ttk.Label(form, text="身份", font=(FONT_FAMILY, 10))
        identity_label.grid(row=0, column=0, sticky="w", padx=(0, 12), pady=7)

        self.identity_var = tk.StringVar()
        names = list(self.table.principals.keys())
        self.identity_box = ttk.Combobox(
            form,
            textvariable=self.identity_var,
            values=names,
            state="readonly",
            width=20,
            font=(FONT_FAMILY, 10),
        )
        if names:
            self.identity_box.current(0)
        self.identity_box.grid(row=0, column=1, sticky="w", pady=7)

        password_label = ttk.Label(form, text="密码", font=(FONT_FAMILY, 10))
        password_label.grid(row=1, column=0, sticky="w", padx=(0, 12), pady=7)

        self.password_var = tk.StringVar()
        self.password_entry = ttk.Entry(
            form,
            textvariable=self.password_var,
            show="*",
            width=22,
            font=(FONT_FAMILY, 10),
        )
        self.password_entry.grid(row=1, column=1, sticky="w", pady=7)
        self.password_entry.bind("<Return>", self._on_login_return)

        self.login_button = ttk.Button(form, text="登录", command=self.handle_login)
        self.login_button.grid(row=2, column=1, sticky="w", pady=(10, 0))

        self.login_error = ttk.Label(
            frame,
            text="",
            foreground=ERROR_COLOR,
            font=(FONT_FAMILY, 10),
            wraplength=560,
        )
        self.login_error.pack(anchor="w", pady=(14, 0))

        hint = ttk.Label(
            frame,
            text="账号与口令来自 data/users.json；没有配置 password_hash 的账号无法登录。",
            foreground=MUTED_COLOR,
            font=(FONT_FAMILY, 9),
            wraplength=600,
        )
        hint.pack(anchor="w", pady=(10, 0))
        return frame

    # ------------------------------------------------------------ 问答页
    def _build_ask(self) -> ttk.Frame:
        frame = ttk.Frame(self.container)

        top = ttk.Frame(frame)
        top.pack(fill="x")
        self.current_user = ttk.Label(top, text="", font=(FONT_FAMILY, 11, "bold"))
        self.current_user.pack(side="left")
        ttk.Button(top, text="退出登录", command=self.handle_logout).pack(side="right")

        ask_row = ttk.Frame(frame)
        ask_row.pack(fill="x", pady=(14, 8))
        self.question_var = tk.StringVar()
        self.question_entry = ttk.Entry(
            ask_row, textvariable=self.question_var, font=(FONT_FAMILY, 11)
        )
        self.question_entry.pack(side="left", fill="x", expand=True)
        self.question_entry.bind("<Return>", self._on_ask_return)
        self.submit_button = ttk.Button(ask_row, text="提问", command=self.handle_ask)
        self.submit_button.pack(side="left", padx=(8, 0))

        self.decision_label = ttk.Label(frame, text="", font=(FONT_FAMILY, 11, "bold"))
        self.decision_label.pack(anchor="w", pady=(4, 6))

        self.answer_text = tk.Text(
            frame,
            height=12,
            wrap="word",
            font=(FONT_FAMILY, 10),
            foreground=TEXT_COLOR,
            relief="solid",
            borderwidth=1,
            padx=10,
            pady=8,
        )
        self.answer_text.pack(fill="both", expand=True)
        self.answer_text.configure(state="disabled")

        citations_title = ttk.Label(
            frame, text="引用", font=(FONT_FAMILY, 10, "bold")
        )
        citations_title.pack(anchor="w", pady=(12, 4))

        self.citation_text = tk.Text(
            frame,
            height=8,
            wrap="word",
            font=(FONT_FAMILY, 9),
            foreground=MUTED_COLOR,
            relief="solid",
            borderwidth=1,
            padx=10,
            pady=6,
        )
        self.citation_text.pack(fill="both", expand=False)
        self.citation_text.configure(state="disabled")

        self.reason_label = ttk.Label(
            frame, text="", foreground=MUTED_COLOR, font=(FONT_FAMILY, 9)
        )
        self.reason_label.pack(anchor="w", pady=(8, 0))

        status = ttk.Label(
            frame, text=self._status_text(), foreground=MUTED_COLOR, font=(FONT_FAMILY, 9)
        )
        status.pack(anchor="w", pady=(2, 0))
        return frame

    def _status_text(self) -> str:
        """底部状态：知识篇数与模型可用性，避免用户以为系统没生效。"""
        if self.assistant.llm.available():
            model_state = "模型已配置密钥"
        else:
            model_state = "未检测到 DEEPSEEK_API_KEY，将降级为原文摘录"
        return f"知识目录 {self.document_count} 篇　|　{model_state}"

    # ------------------------------------------------------------ 视图切换
    def show_login(self) -> None:
        self.ask_frame.pack_forget()
        self.login_frame.pack(fill="both", expand=True)
        self.password_entry.focus_set()

    def show_ask(self) -> None:
        self.login_frame.pack_forget()
        self.ask_frame.pack(fill="both", expand=True)
        self.question_entry.focus_set()

    # ------------------------------------------------------------ 登录
    def _on_login_return(self, _event) -> str:
        self.handle_login()
        return "break"

    def handle_login(self) -> None:
        user = self.identity_var.get().strip()
        password = self.password_var.get()
        if not user:
            self.login_error.configure(text="请选择身份")
            return
        if not password:
            self.login_error.configure(text="请输入密码")
            return

        principal = authenticate_user(self.table, user, password)
        if principal is None:
            # 与网页入口同一句话术：不区分账号不存在和口令错误。
            self.password_var.set("")
            self.login_error.configure(text="用户名或密码不正确")
            return

        self.principal = principal
        self.login_error.configure(text="")
        self.password_var.set("")
        self.current_user.configure(text=f"当前身份：{principal.user}")
        self.question_var.set("")
        self._clear_result()
        self.show_ask()

    def handle_logout(self) -> None:
        self.principal = None
        self._clear_result()
        self.show_login()

    # ------------------------------------------------------------ 提问
    def _on_ask_return(self, _event) -> str:
        self.handle_ask()
        return "break"

    def handle_ask(self) -> None:
        if self.waiting or self.principal is None:
            return

        question = self.question_var.get().strip()
        if not question:
            return

        self.waiting = True
        self.submit_button.configure(state="disabled")
        self.decision_label.configure(text="正在检索并生成…", foreground=MUTED_COLOR)
        self._set_text(self.answer_text, "")
        self._set_text(self.citation_text, "")
        self.reason_label.configure(text="")

        worker = threading.Thread(
            target=self._run_ask,
            args=(question, self.principal),
            daemon=True,
        )
        worker.start()
        self.root.after(POLL_INTERVAL_MS, self._poll_result)

    def _run_ask(self, question: str, principal: Principal) -> None:
        """后台线程里跑完整流水线；异常也装进队列，不吞掉。"""
        try:
            answer = self.assistant.ask(question, principal, CONVERSATION)
        except Exception as error:  # noqa: BLE001 - 界面必须拿到失败原因而不是崩掉
            self.results.put((None, error))
            return
        self.results.put((answer, None))

    def _poll_result(self) -> None:
        try:
            answer, error = self.results.get_nowait()
        except queue.Empty:
            self.root.after(POLL_INTERVAL_MS, self._poll_result)
            return

        self.waiting = False
        self.submit_button.configure(state="normal")

        if error is not None:
            self.decision_label.configure(text="请求失败", foreground=ERROR_COLOR)
            self._set_text(self.answer_text, str(error))
            return

        self.render(answer)

    def render(self, answer: RagAnswer) -> None:
        color = DECISION_COLORS.get(answer.decision, TEXT_COLOR)
        self.decision_label.configure(text=decision_text(answer), foreground=color)
        self._set_text(self.answer_text, answer.answer)

        hint = filtered_text(answer)
        reason = reason_text(answer)
        if reason and hint:
            text = reason + "　" + hint
        elif reason:
            text = reason
        else:
            text = hint
        self.reason_label.configure(text=text)

        lines = citation_lines(answer)
        if lines:
            self._set_text(self.citation_text, "\n".join(lines))
        else:
            self._set_text(self.citation_text, "引用：无")

    # ------------------------------------------------------------ 小工具
    def _set_text(self, widget: tk.Text, value: str) -> None:
        """只读文本框要临时解锁才能写，写完立刻锁回去。"""
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value)
        widget.configure(state="disabled")

    def _clear_result(self) -> None:
        self.decision_label.configure(text="", foreground=TEXT_COLOR)
        self._set_text(self.answer_text, "")
        self._set_text(self.citation_text, "")
        self.reason_label.configure(text="")


# ---------------------------------------------------------------- 启动
def show_startup_error(message: str) -> None:
    """窗口还没建起来就失败时，用系统弹窗说清楚原因。"""
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror(WINDOW_TITLE, message)
    root.destroy()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="apps/desktop_app.py",
        description="AegisQA · 守知：桌面窗口入口（无需部署）",
    )
    parser.add_argument(
        "--knowledge",
        default=str(config.KNOWLEDGE_DIR),
        help="知识资料目录，默认 data/knowledge",
    )
    parser.add_argument(
        "--users",
        default=str(config.USERS_FILE),
        help="用户表路径，默认 data/users.json",
    )
    parser.add_argument(
        "--tenant", default="school-a", help="当前租户标识，默认 school-a"
    )
    parser.add_argument(
        "--memory", action="store_true", help="启用长期记忆（SQLite 持久化）"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """启动流程：读用户表 -> 建索引 -> 开窗口。"""
    args = parse_args(argv)
    config.ensure_dirs()

    try:
        table, _source = build_user_table(
            Path(args.users), args.tenant, ["alice"]
        )
    except SecurityError as error:
        show_startup_error(f"用户表加载失败：{error}")
        return 2

    if not table.password_hashes:
        show_startup_error(
            "用户表里没有任何账号配置了 password_hash，无法登录。\n"
            "请先在 data/users.json 里配置口令哈希后重试。"
        )
        return 2

    assistant, document_count = build_assistant(Path(args.knowledge), args.memory)

    root = tk.Tk()
    DesktopApp(root, assistant, table, args.tenant, document_count)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
