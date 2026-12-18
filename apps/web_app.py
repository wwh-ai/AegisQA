"""AegisQA · 守知 —— 本地网页入口。

只用标准库 http.server，不引入 flask / fastapi 等新依赖。
定位是「本机单人使用」：默认只绑 127.0.0.1。

安全约定（与整个项目一致）：
1. 身份必须登录换取会话 token，token 放在 HttpOnly Cookie 里，页面脚本读不到；
   请求体里的 user 不再决定身份，只认服务端会话——客户端伪造不了身份或租户；
2. 登录失败统一回同一个错误，且对未知用户也做一次等价耗时的口令校验，
   避免用文案或响应时间枚举账号；
3. 会话只在内存里，重启即失效；退出登录立即吊销；
4. 页面渲染全部走 textContent，不拼 innerHTML，避免检索到的文档内容
   反过来在浏览器里执行（二次注入的前端版本）；
5. 请求体有大小上限，问题有长度上限，超出直接 400；
6. 并发有护栏：按客户端限流、有界线程池、单次超时，宁可拒绝也不堆积。

用法（必须在项目根目录执行）：
    python -m apps.web_app
    python -m apps.web_app --port 9000 --memory
然后浏览器打开 http://127.0.0.1:8765/

身份与口令都来自 data/users.json：roles / clearance 决定能看什么，
password_hash 决定能不能登录成这个身份。
"""

from __future__ import annotations

import argparse
import json
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import config
from apps.limits import STATUS_TOO_MANY_REQUESTS, BoundedRunner, RateLimiter
from apps.rag_assistant import RagAssistant
from apps.runtime import DECISION_LABELS, build_assistant, build_user_table
from core.models import RagAnswer
from security_common import (
    Principal,
    RequestContext,
    SecurityError,
    SessionStore,
    UserTable,
    authenticate_user,
)

MAX_BODY_BYTES = 8 * 1024
MAX_QUESTION_CHARS = 1000
MAX_PASSWORD_CHARS = 200
API_PATH = "/api/ask"
IDENTITIES_PATH = "/api/identities"
LOGIN_PATH = "/api/login"
LOGOUT_PATH = "/api/logout"
SESSION_PATH = "/api/session"

# 会话只存在内存里，重启即失效；HttpOnly + SameSite=Strict 的 cookie 名。
SESSION_COOKIE = "aegis_session"
SESSION_TTL_SECONDS = 3600.0

# 并发护栏：单机本地使用，宁可拒绝也不让请求无限堆积。
MAX_WORKERS = 2
MAX_PENDING = 4
ASK_TIMEOUT_SECONDS = 35.0
RATE_CAPACITY = 5
RATE_REFILL_PER_SECOND = 0.5

# 登录单独限流：比提问更严，避免对着口令表暴力尝试。
LOGIN_RATE_CAPACITY = 5
LOGIN_RATE_REFILL_PER_SECOND = 0.2

PAGE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AegisQA · 守知</title>
<style>
  :root {
    --ink: #1f2328;
    --muted: #656d76;
    --line: #d8dee4;
    --bg: #f6f8fa;
    --card: #ffffff;
    --answer: #1a7f37;
    --refuse: #b35900;
    --degrade: #8250df;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    padding: 48px 20px 80px;
    background: var(--bg);
    color: var(--ink);
    font: 15px/1.7 -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
  }
  main { max-width: 760px; margin: 0 auto; }
  h1 { margin: 0 0 6px; font-size: 22px; letter-spacing: .5px; }
  .sub { margin: 0 0 20px; color: var(--muted); font-size: 14px; }
  .who {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 0 0 12px;
    color: var(--muted);
    font-size: 14px;
  }
  .who select {
    padding: 6px 10px;
    border: 1px solid var(--line);
    border-radius: 6px;
    background: var(--card);
    color: var(--ink);
    font-size: 14px;
  }
  .who .hint { font-size: 13px; }
  .who button { padding: 6px 12px; font-size: 14px; }
  #login-error { min-height: 1.2em; margin: 10px 0 0; }
  form { display: flex; gap: 10px; }
  input[type=text] {
    flex: 1;
    padding: 11px 14px;
    border: 1px solid var(--line);
    border-radius: 8px;
    background: var(--card);
    font-size: 15px;
    color: var(--ink);
  }
  input[type=text]:focus { outline: 2px solid #0969da33; border-color: #0969da; }
  button {
    padding: 11px 22px;
    border: 0;
    border-radius: 8px;
    background: #1f2328;
    color: #fff;
    font-size: 15px;
    cursor: pointer;
  }
  button:disabled { opacity: .55; cursor: default; }
  #result {
    margin-top: 28px;
    padding: 22px;
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 10px;
  }
  #badge {
    display: inline-block;
    margin-bottom: 12px;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 13px;
    background: var(--bg);
    border: 1px solid var(--line);
  }
  #badge.answer { color: var(--answer); border-color: #1a7f3755; }
  #badge.refuse { color: var(--refuse); border-color: #b3590055; }
  #badge.degrade { color: var(--degrade); border-color: #8250df55; }
  #answer { margin: 0 0 12px; white-space: pre-wrap; }
  #reason { margin: 0; color: var(--muted); font-size: 13px; }
  .citations { margin: 18px 0 0; padding: 0; list-style: none; }
  .citations li {
    margin-top: 10px;
    padding-top: 10px;
    border-top: 1px dashed var(--line);
    font-size: 14px;
  }
  .citations .meta { color: var(--muted); font-size: 13px; }
  .citations .quote { white-space: pre-wrap; }
  .error { color: #cf222e; }
</style>
</head>
<body>
<main>
  <h1>AegisQA · 守知</h1>
  <p class="sub">可信知识问答：答案带可核对引用，越权内容进不了候选集。</p>

  <section id="login-box">
    <div class="who">
      <label for="identity">身份</label>
      <select id="identity"></select>
      <span class="hint">选身份、输入密码后进入问答。</span>
    </div>

    <form id="login-form">
      <input id="password" type="password" placeholder="密码" autocomplete="current-password">
      <button id="login-submit" type="submit">登录</button>
    </form>
    <p id="login-error" class="error"></p>
  </section>

  <section id="ask-box" hidden>
    <div class="who">
      <span>当前身份：<b id="current-user"></b></span>
      <button id="logout" type="button">退出登录</button>
    </div>

    <form id="ask-form">
      <input id="question" type="text" placeholder="输入问题，例如：列表怎么追加元素？" autocomplete="off">
      <button id="submit" type="submit">提问</button>
    </form>

  <section id="result" hidden>
    <div id="badge"></div>
    <p id="answer"></p>
    <p id="reason"></p>
    <ul id="citations" class="citations"></ul>
  </section>
  </section>
</main>

<script>
  const loginBox = document.getElementById("login-box");
  const askBox = document.getElementById("ask-box");
  const loginForm = document.getElementById("login-form");
  const loginButton = document.getElementById("login-submit");
  const loginError = document.getElementById("login-error");
  const passwordInput = document.getElementById("password");
  const identitySelect = document.getElementById("identity");
  const currentUser = document.getElementById("current-user");
  const logoutButton = document.getElementById("logout");

  const form = document.getElementById("ask-form");
  const questionInput = document.getElementById("question");
  const submitButton = document.getElementById("submit");
  const resultBox = document.getElementById("result");
  const badge = document.getElementById("badge");
  const answerText = document.getElementById("answer");
  const reasonText = document.getElementById("reason");
  const citationList = document.getElementById("citations");

  function clearChildren(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  async function loadIdentities() {
    // 可选身份由服务端给出；这里只是登录下拉框，不代表已经登录。
    try {
      const response = await fetch("/api/identities");
      const data = await response.json();
      const names = data.identities || [];
      for (let index = 0; index < names.length; index += 1) {
        const option = document.createElement("option");
        option.value = names[index];
        option.textContent = names[index];
        identitySelect.appendChild(option);
      }
    } catch (error) {
      // 拉不到名单就留空，登录时会被服务端拒绝。
    }
  }

  function showLogin(message) {
    askBox.hidden = true;
    loginBox.hidden = false;
    loginError.textContent = message || "";
    passwordInput.value = "";
    passwordInput.focus();
  }

  function showAsk(user) {
    loginBox.hidden = true;
    askBox.hidden = false;
    currentUser.textContent = user;
    questionInput.focus();
  }

  function render(data) {
    resultBox.hidden = false;
    badge.className = data.decision;
    badge.textContent = data.decision_label;
    answerText.textContent = data.answer;
    reasonText.textContent = data.reason ? "原因：" + data.reason : "";

    clearChildren(citationList);
    const citations = data.citations || [];
    for (let index = 0; index < citations.length; index += 1) {
      const citation = citations[index];
      const item = document.createElement("li");

      const meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = "[" + citation.chunk_id + "] " + citation.title;

      const quote = document.createElement("div");
      quote.className = "quote";
      quote.textContent = citation.quote;

      item.appendChild(meta);
      item.appendChild(quote);
      citationList.appendChild(item);
    }
  }

  function showError(message) {
    resultBox.hidden = false;
    badge.className = "error";
    badge.textContent = "请求失败";
    answerText.textContent = message;
    reasonText.textContent = "";
    clearChildren(citationList);
  }

  async function checkSession() {
    // 会话在 HttpOnly cookie 里，脚本拿不到 token，只能问服务端“我是谁”。
    try {
      const response = await fetch("/api/session");
      if (!response.ok) {
        showLogin("");
        return;
      }
      const data = await response.json();
      showAsk(data.user);
    } catch (error) {
      showLogin("无法连接服务端：" + error.message);
    }
  }

  loginForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    loginError.textContent = "";
    loginButton.disabled = true;
    try {
      const response = await fetch("/api/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          user: identitySelect.value,
          password: passwordInput.value
        })
      });
      const data = await response.json();
      if (!response.ok) {
        showLogin(data.error || "登录失败");
        return;
      }
      loginError.textContent = "";
      passwordInput.value = "";
      showAsk(data.user);
    } catch (error) {
      showLogin("无法连接服务端：" + error.message);
    } finally {
      loginButton.disabled = false;
    }
  });

  logoutButton.addEventListener("click", async () => {
    try {
      await fetch("/api/logout", { method: "POST" });
    } catch (error) {
      // 即使请求失败也回到登录页，服务端会话会在过期后自然失效。
    }
    resultBox.hidden = true;
    showLogin("已退出登录");
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const question = questionInput.value.trim();
    if (!question) {
      return;
    }

    submitButton.disabled = true;
    try {
      // 身份来自会话，请求体只带问题，不带 user。
      const response = await fetch("/api/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: question })
      });
      if (response.status === 401) {
        showLogin("登录已失效，请重新登录");
        return;
      }
      const data = await response.json();
      if (!response.ok) {
        showError(data.error || "服务端返回错误");
        return;
      }
      render(data);
    } catch (error) {
      showError("无法连接服务端：" + error.message);
    } finally {
      submitButton.disabled = false;
    }
  });

  loadIdentities();
  checkSession();
</script>
</body>
</html>
"""


def answer_to_payload(answer: RagAnswer) -> dict:
    """把 RagAnswer 转成前端能直接用的字典。"""
    citations: list[dict] = []
    for citation in answer.citations:
        citations.append(
            {
                "chunk_id": citation.chunk_id,
                "title": citation.title,
                "quote": citation.quote,
                "score": round(citation.score, 4),
            }
        )

    payload = {
        "decision": answer.decision,
        "decision_label": DECISION_LABELS.get(answer.decision, answer.decision),
        "answer": answer.answer,
        "reason": answer.reason,
        "filtered_chunks": list(answer.filtered_chunks),
        "citations": citations,
    }
    return payload


def extract_question(raw_body: bytes) -> str:
    """从请求体里取出问题；不合法时抛 ValueError，由上层转成 400。

    只读 question 字段。身份由会话 cookie 单独决定，
    这里不碰 user / tenant / role，避免两处各读一半。
    """
    if len(raw_body) > MAX_BODY_BYTES:
        raise ValueError("请求体过大")

    try:
        text = raw_body.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("请求体必须是 UTF-8 编码")

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        raise ValueError("请求体必须是 JSON")

    if not isinstance(payload, dict):
        raise ValueError("请求体必须是 JSON 对象")

    question = payload.get("question")
    if not isinstance(question, str):
        raise ValueError("缺少 question 字段")

    question = question.strip()
    if not question:
        raise ValueError("问题不能为空")
    if len(question) > MAX_QUESTION_CHARS:
        raise ValueError(f"问题过长（上限 {MAX_QUESTION_CHARS} 字）")
    return question


def parse_login(raw_body: bytes) -> tuple[str, str]:
    """解析登录请求体，返回 (用户名, 口令)；不合法时抛 ValueError。

    口令不做 strip：首尾空格本来就是口令的一部分，替用户“猜意图”只会让人登不上。
    """
    if len(raw_body) > MAX_BODY_BYTES:
        raise ValueError("请求体过大")

    try:
        text = raw_body.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("请求体必须是 UTF-8 编码")

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        raise ValueError("请求体必须是 JSON")

    if not isinstance(payload, dict):
        raise ValueError("请求体必须是 JSON 对象")

    user = payload.get("user")
    if not isinstance(user, str) or not user.strip():
        raise ValueError("缺少用户名")

    password = payload.get("password")
    if not isinstance(password, str) or not password:
        raise ValueError("缺少密码")
    if len(password) > MAX_PASSWORD_CHARS:
        raise ValueError("密码过长")

    return user.strip(), password


def read_session_token(cookie_header: str | None) -> str:
    """从 Cookie 头里取出会话 token；没有或格式不对返回空串。"""
    if not cookie_header:
        return ""
    for piece in cookie_header.split(";"):
        key, separator, value = piece.partition("=")
        if separator and key.strip() == SESSION_COOKIE:
            return value.strip()
    return ""


def build_session_cookie(token: str, max_age: int) -> str:
    """生成会话 cookie。

    HttpOnly 让页面脚本读不到 token，SameSite=Strict 断掉跨站携带，
    本地是 http，所以不设 Secure（设了浏览器会直接不保存）。
    """
    return (
        f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; "
        f"Max-Age={max_age}"
    )


def build_cleared_cookie() -> str:
    """退出登录时让浏览器立刻丢掉 cookie。"""
    return (
        f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Strict; "
        "Max-Age=0"
    )


def resolve_session(
    sessions: SessionStore,
    cookie_header: str | None,
) -> tuple[Principal | None, str]:
    """用 cookie 里的 token 换取身份；拿不到时身份为 None 并给出原因。"""
    token = read_session_token(cookie_header)
    if not token:
        return None, "未登录"
    try:
        return sessions.authenticate(token), ""
    except SecurityError:
        return None, "登录已失效，请重新登录"


def emit_login_audit(
    assistant: RagAssistant,
    tenant: str,
    user: str,
    allowed: bool,
) -> None:
    """登录尝试也进审计：成功与失败都记，便于回溯撞库。"""
    if assistant.audit is None:
        return
    name = user if user else "unknown"
    principal = Principal(tenant=tenant, user=name)
    decision = "allow" if allowed else "refuse"
    reason = "password_ok" if allowed else "bad_credentials"
    assistant.audit.emit(RequestContext(principal=principal), "login", decision, reason)


def handle_ask(
    assistant: RagAssistant,
    principal: Principal,
    conversation: str,
    raw_body: bytes,
) -> tuple[int, dict]:
    """处理一次问答请求，返回状态码与响应体；不抛异常给调用方。"""
    try:
        question = extract_question(raw_body)
    except ValueError as error:
        return 400, {"error": str(error)}

    answer = assistant.ask(question, principal, conversation)
    return 200, answer_to_payload(answer)


def make_handler(
    assistant: RagAssistant,
    table: UserTable,
    sessions: SessionStore,
    tenant: str,
    conversation: str,
    runner: BoundedRunner | None = None,
    limiter: RateLimiter | None = None,
    login_limiter: RateLimiter | None = None,
) -> type[BaseHTTPRequestHandler]:
    """生成带问答能力的请求处理器类。

    runner / limiter 在类外创建并被闭包捕获，保证整个服务共用一套护栏，
    而不是每个请求各建一个线程池。身份只从会话 cookie 里解析，
    请求体里的 user 不参与身份判定，客户端也就伪造不了。
    """
    if runner is None:
        runner = BoundedRunner(MAX_WORKERS, MAX_PENDING, ASK_TIMEOUT_SECONDS)
    if limiter is None:
        limiter = RateLimiter(RATE_CAPACITY, RATE_REFILL_PER_SECOND)
    if login_limiter is None:
        login_limiter = RateLimiter(LOGIN_RATE_CAPACITY, LOGIN_RATE_REFILL_PER_SECOND)

    class AegisHandler(BaseHTTPRequestHandler):
        server_version = "AegisQA/0.2"

        def send_bytes(
            self,
            status: int,
            body: bytes,
            content_type: str,
            extra_headers: list[tuple[str, str]] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for name, value in extra_headers:
                    self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def send_json(
            self,
            status: int,
            payload: dict,
            extra_headers: list[tuple[str, str]] | None = None,
        ) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_bytes(
                status,
                body,
                "application/json; charset=utf-8",
                extra_headers,
            )

        def read_body(self) -> bytes | None:
            """读取请求体；不合法时已经回过 400，返回 None。"""
            raw_length = self.headers.get("Content-Length")
            try:
                length = int(raw_length or "0")
            except ValueError:
                self.send_json(400, {"error": "Content-Length 不合法"})
                return None

            if length <= 0:
                self.send_json(400, {"error": "请求体为空"})
                return None
            if length > MAX_BODY_BYTES:
                self.send_json(400, {"error": "请求体过大"})
                return None
            return self.rfile.read(length)

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                self.send_bytes(200, PAGE_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if self.path == IDENTITIES_PATH:
                # 只回名字，不回角色与密级；登录下拉框用它，但不代表已经登录。
                names: list[str] = []
                for name in sorted(table.principals.keys()):
                    names.append(name)
                self.send_json(200, {"identities": names})
                return
            if self.path == SESSION_PATH:
                principal, reason = resolve_session(sessions, self.headers.get("Cookie"))
                if principal is None:
                    self.send_json(401, {"error": reason})
                    return
                self.send_json(200, {"user": principal.user})
                return
            self.send_json(404, {"error": "未找到该路径"})

        def handle_login(self) -> None:
            """处理登录：校验口令、签发会话、写 HttpOnly cookie。"""
            client_key = self.client_address[0]
            if not login_limiter.allow(client_key):
                self.send_json(
                    STATUS_TOO_MANY_REQUESTS, {"error": "尝试过于频繁，请稍后再试"}
                )
                return

            raw_body = self.read_body()
            if raw_body is None:
                return

            try:
                user, password = parse_login(raw_body)
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
                return

            principal = authenticate_user(table, user, password)
            if principal is None:
                emit_login_audit(assistant, tenant, user, False)
                # 账号不存在与口令错误回同一句话，避免被用来枚举账号。
                self.send_json(401, {"error": "用户名或密码不正确"})
                return

            token = sessions.issue(principal)
            emit_login_audit(assistant, tenant, user, True)
            self.send_json(
                200,
                {"user": principal.user},
                [("Set-Cookie", build_session_cookie(token, int(SESSION_TTL_SECONDS)))],
            )

        def handle_logout(self) -> None:
            """退出登录：吊销服务端会话并立刻清掉 cookie。"""
            token = read_session_token(self.headers.get("Cookie"))
            if token:
                sessions.revoke(token)
            self.send_json(200, {"ok": True}, [("Set-Cookie", build_cleared_cookie())])

        def do_POST(self) -> None:
            if self.path == LOGIN_PATH:
                self.handle_login()
                return
            if self.path == LOGOUT_PATH:
                self.handle_logout()
                return
            if self.path != API_PATH:
                self.send_json(404, {"error": "未找到该路径"})
                return

            raw_body = self.read_body()
            if raw_body is None:
                return

            client_key = self.client_address[0]
            if not limiter.allow(client_key):
                self.send_json(
                    STATUS_TOO_MANY_REQUESTS, {"error": "请求过于频繁，请稍后再试"}
                )
                return

            # 身份只认会话；请求体里就算带了 user 也不看。
            principal, reason = resolve_session(sessions, self.headers.get("Cookie"))
            if principal is None:
                self.send_json(401, {"error": reason})
                return

            task = partial(handle_ask, assistant, principal, conversation, raw_body)
            try:
                status, payload = runner.run(task)
            except Exception:
                # 兜底：任何未预料的异常都回 500，不让连接直接断掉。
                self.send_json(500, {"error": "服务内部错误"})
                return
            self.send_json(status, payload)

        def log_message(self, format: str, *args) -> None:
            # 默认会把每条请求打到 stderr，本地单人使用时是噪音。
            return

    return AegisHandler


def create_server(
    host: str,
    port: int,
    assistant: RagAssistant,
    table: UserTable,
    sessions: SessionStore,
    tenant: str,
    conversation: str,
    runner: BoundedRunner | None = None,
    limiter: RateLimiter | None = None,
    login_limiter: RateLimiter | None = None,
) -> ThreadingHTTPServer:
    """创建 HTTP 服务；port 传 0 时由系统分配空闲端口。"""
    handler = make_handler(
        assistant,
        table,
        sessions,
        tenant,
        conversation,
        runner,
        limiter,
        login_limiter,
    )
    return ThreadingHTTPServer((host, port), handler)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数；全部有默认值。"""
    parser = argparse.ArgumentParser(
        prog="apps/web_app.py",
        description="AegisQA · 守知：本地网页问答入口",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=8765, help="监听端口，默认 8765")
    parser.add_argument(
        "--knowledge",
        default=str(config.KNOWLEDGE_DIR),
        help="知识资料目录，默认 data/knowledge",
    )
    parser.add_argument(
        "--user",
        action="append",
        default=None,
        help="没有用户表时的兜底身份名，可重复传；有用户表时忽略",
    )
    parser.add_argument(
        "--users",
        default=str(config.USERS_FILE),
        help="用户表路径，默认 data/users.json；账号与口令都从这里来",
    )
    parser.add_argument(
        "--tenant", default="school-a", help="当前租户标识，默认 school-a"
    )
    parser.add_argument(
        "--conversation", default="web", help="会话标识，默认 web"
    )
    parser.add_argument(
        "--memory", action="store_true", help="启用长期记忆（SQLite 持久化）"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """启动入口：组装问答、打印状态、进入服务循环。"""
    args = parse_args(argv)
    config.ensure_dirs()

    knowledge_dir = Path(args.knowledge)
    fallback_names = args.user if args.user else ["alice"]
    try:
        user_table, user_source = build_user_table(
            Path(args.users), args.tenant, fallback_names
        )
    except SecurityError as error:
        print(f"用户表加载失败：{error}")
        return 2

    names = list(user_table.principals.keys())

    assistant, document_count = build_assistant(knowledge_dir, args.memory)

    sessions = SessionStore(ttl=SESSION_TTL_SECONDS)
    runner = BoundedRunner(MAX_WORKERS, MAX_PENDING, ASK_TIMEOUT_SECONDS)
    limiter = RateLimiter(RATE_CAPACITY, RATE_REFILL_PER_SECOND)
    login_limiter = RateLimiter(LOGIN_RATE_CAPACITY, LOGIN_RATE_REFILL_PER_SECOND)
    server = create_server(
        args.host,
        args.port,
        assistant,
        user_table,
        sessions,
        args.tenant,
        args.conversation,
        runner,
        limiter,
        login_limiter,
    )
    bound_host, bound_port = server.server_address[0], server.server_address[1]

    print("AegisQA · 守知（网页入口，需登录）")
    print(f"知识目录：{knowledge_dir}（{document_count} 篇，{assistant.index.chunk_count} 块）")
    print(f"可用身份：{'、'.join(names)}（租户 {args.tenant}）")
    print(f"身份来源：{user_source}")
    # 角色与密级只打在服务端控制台，页面接口不返回，避免把权限结构暴露给客户端。
    details: list[str] = []
    for name in names:
        item = user_table.principals[name]
        can_login = "可登录" if user_table.has_password(name) else "未设密码，无法登录"
        details.append(
            f"{name}（角色 {'、'.join(sorted(item.roles))}，"
            f"密级 {item.clearance}，{can_login}）"
        )
    print("身份详情：" + "；".join(details))
    print(f"会话：内存存储，有效期 {int(SESSION_TTL_SECONDS)} 秒，重启即失效")
    print(f"长期记忆：{'已启用' if args.memory else '未启用（加 --memory 开启）'}")
    if assistant.llm.available():
        print("模型：已配置密钥")
    else:
        print("模型：未检测到 DEEPSEEK_API_KEY，将降级为原文摘录")
    if document_count == 0:
        print("提示：知识目录里没有可用资料，请放入 .txt 或 .md 文件后刷新页面。")
    if bound_host != "127.0.0.1":
        print("警告：已监听非本机地址，请确认这是你有意为之。")

    print(
        f"并发护栏：最多 {MAX_WORKERS} 个并发、{MAX_PENDING} 个在途，"
        f"单次超时 {ASK_TIMEOUT_SECONDS:g} 秒，单客户端限流 {RATE_CAPACITY} 次"
    )
    print(f"访问：http://{bound_host}:{bound_port}/")
    print("按 Ctrl+C 停止。")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()
        runner.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
