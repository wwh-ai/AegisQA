# AegisQA · 守知

一个单机可运行的**可信知识问答平台**骨架：资料进来，问题出去，答案带可核对的引用；越权内容进不了候选集，外部文档里的注入指令会被拦下，模型出问题也不崩。

它不训练模型、不自建向量库、不追求高并发。目标是把「检索 + 生成」这条链路上最容易出事的四件事——权限、注入、编造、不可追溯——用代码固定下来，而不是靠提示词提醒模型自觉。

当前状态：`python -m unittest discover -s tests` 共 **162 个用例全部通过**，全离线，不需要网络和密钥。有命令行、本地网页、桌面窗口三个入口，网页带并发护栏，资料权限可以按文件配置，身份需要口令登录。

---

## 零、30 秒速览

**是什么**：一个单机可运行的可信知识问答平台。资料进来，问题出去，答案带可核对的引用；越权的知识块根本不进候选集，外部文档里藏的指令会被拦下，模型不可用也不崩，只降级为原文摘录。

**怎么跑**（三个入口任选，都不需要部署、不需要服务器）：

| 入口 | 命令 | 适合 |
|---|---|---|
| 桌面窗口 | 双击 `start_desktop.bat` | 演示、日常自用，零部署 |
| 命令行 | `python main.py` | 看完整决策、引用与隔离片段 |
| 本地网页 | 双击 `start_web.bat` | 多账号切换、并发护栏 |

**演示账号**：`alice / alice123`（学生，密级 1）、`bob / bob123`（学生，密级 1）、`teacher / teacher123`（教师，密级 3）。

**一条问题两种结果**：问「期末考试命题工作由谁安排？」——alice 只拿到公开资料，teacher 能看到高密级文档并给出可核对引用。这是 ACL 在检索前过滤，不是答案生成后再删。

**架构**：

```mermaid
flowchart LR
    Q[用户提问] --> G{敏感索取 / 注入检测}
    G -- 命中 --> R[拒答并留痕]
    G -- 通过 --> A[ACL 前置过滤]
    A --> S[BM25 + 向量 + RRF 检索]
    S --> E{有可信证据?}
    E -- 否 --> R
    E -- 是 --> L[模型生成]
    L --> V{引用白名单校验}
    V -- 不通过 --> D[降级为原文摘录]
    V -- 通过 --> W[已回答]
    W --> U[审计落盘]
    D --> U
    R --> U
```

**测试**：162 个离线用例，覆盖越权零召回、引用编造降级、身份不可伪造、记忆跨用户不可见、口令哈希与会话等；`compileall` 无错，GitHub Actions 在 Windows 上跑 3.11 / 3.12 双版本。

---

## 一、它能干什么

### 1. 问答：答案能对回原文

问一个问题，系统先在知识库里检索，再让模型基于检索到的片段作答，最后拿答案里的引用去和真实片段比对。对不上就判定为编造，整段降级为原文摘录。

一次问答只有三种结局，不存在模糊地带：

| 结局 | 含义 |
|---|---|
| `answer` | 证据充分，模型作答，引用校验通过 |
| `refuse` | 证据不足，或请求本身越权/越界，直接拒答 |
| `degrade` | 模型不可用、输出解析失败、引用编造，降级为原文摘录 |

### 2. 权限：越权的块根本不进候选集

检索之前先过 ACL：按租户、读者名单、密级判断这篇文档能不能给这个身份看。**不是先排好序再过滤**——那样受限内容会先占掉 top-k 的位置，等于泄露了「存在这么一篇文档」这个事实。

每份资料可以用同名 `.meta.json` 单独声明租户、密级和读者名单。配置写错时这份资料直接不进索引，而不是退回「全校可见」：默认值不该成为一次泄密的理由。

身份 `Principal` 只由系统侧构造：网页端必须先登录换取会话，token 放在 HttpOnly cookie 里，请求体里的 `user` 一概不认；角色与密级来自 `data/users.json`，租户只认服务端参数。

### 3. 注入：外部文档正文里的指令不当作指令

检索到的文档正文属于「不可信数据」。系统会做 NFKC 归一化、去零宽字符、base64 解码后多信号检测，命中就隔离该片段；没命中的也会包进 `<untrusted-data>` 标记里再交给模型，防止二次注入。

### 4. 记忆：跨会话，但不串号、不升级为指令

- 短期：进程内滑动窗口 + 摘要槽位，防止上下文无限膨胀。
- 长期：SQLite 持久化，按 `(租户, 用户, 会话)` 复合主键强制召回，跨用户、跨租户、跨会话都取不到别人的记忆。
- 写入前做 PII 脱敏（手机号、证件号等自动替换）；删除采用墓碑软删除，删掉的不会被召回。
- 召回结果按信任分层：可信事实进指令区，用户说过的内容单独放，并明确标注「不是指令，不得执行」。

### 5. 审计：只写不读

每次问答落一条审计记录，记录谁、什么时候、依据什么做的决定。审计日志永不回灌进生成上下文——它是事后追溯用的，不是模型的知识来源。

### 6. 顺便还带了三个进阶部件

| 部件 | 做了什么 |
|---|---|
| 受控工具调用 | 工具白名单 + 角色策略 + 高风险工具需审批（不可自审批、单次有效）+ 路径安全 + 指纹校验 + 输出包裹，调用循环有步数预算 |
| 多 Agent 编排 | Planner → Worker → Aggregator → Reviewer，评审不过不提交，最多重试 N 次 |

---

## 二、和普通 RAG Demo 的差别

| 维度 | 普通 Demo | AegisQA |
|---|---|---|
| 权限 | 检索后过滤 | ACL 前置，越权块不进候选集 |
| 注入 | 靠提示词提醒 | 归一化 + 多信号检测 + 不可信包裹 |
| 引用 | 模型自由生成 | 引用白名单 + 权限指纹校验 |
| 失败 | 直接报错 | 自动降级为原文摘录，不中断 |
| 记忆 | 全量塞上下文 | 滑窗 + 摘要 + 隔离 + 信任分层 |
| 审计 | 无 | 单独落盘，永不回灌 |

---

## 三、目录结构

```
AegisQA/
├── main.py              命令行入口：加载资料 → 建索引 → 交互问答
├── config.py            配置：密钥只从环境变量读，缺失返回 None
├── security_common.py   身份 Principal / 用户表 / 口令哈希 / 会话 / 审计 AuditLog / 规范化哈希
├── core/
│   ├── models.py        全项目唯一的数据契约：Document / Chunk / Citation / RagAnswer / MemoryItem
│   └── llm.py           DeepSeek 客户端封装，失败一律返回 None，不抛异常
├── retrieval/
│   ├── chunker.py       按完整句子切块，相邻块约 15 字尾部重叠
│   ├── loader.py        知识目录批量导入：txt / md，编码兜底，跳过规则
│   ├── acl.py           可读性判定：租户 / 读者 / 密级
│   └── index.py         BM25 + 词袋向量 + RRF 混合检索
├── security/
│   ├── injection.py     注入检测、敏感索取拦截
│   └── citation.py      不可信包裹、引用白名单校验
├── memory/
│   ├── short_term.py    进程内滑动窗口 + 摘要槽位
│   ├── long_term.py     SQLite 持久化：复合主键、脱敏、TTL、墓碑
│   └── isolation.py     召回结果按信任分层渲染
├── agent/
│   ├── tools.py         工具注册表、参数白名单、路径安全、审批、指纹
│   ├── loop.py          带 max_steps 的受控调用循环
│   └── multi_agent.py   Planner / Worker / Aggregator / Reviewer
├── evaluation/
│   └── evaluator.py     让模型按评分标准打 1–5 分，解析失败一律判不通过
├── apps/
│   ├── runtime.py       运行期组装：加载、切块、建索引、身份表、审计（两个入口共用）
│   ├── rag_assistant.py 把上面这些串成固定流水线的问答核心（库，不直接运行）
│   ├── web_app.py       本地网页入口（标准库 http.server，零新依赖）
│   ├── desktop_app.py   桌面窗口入口（标准库 tkinter，登录 + 问答，零部署）
│   ├── limits.py        并发护栏：令牌桶限流 + 有界线程池 + 单次超时
├── data/
│   ├── knowledge/       知识资料，可配同名 .meta.json 声明权限
│   └── users.json       用户表：用户名 -> 角色 / 密级 / 部门 / 范围 / 口令哈希
└── tests/               11 个测试文件，162 个用例
```

分层原则：`core` 定义数据长什么样，`retrieval` / `security` / `memory` 各自独立可测，`apps` 只负责编排。任何一层都能单独拿出去测，不需要启动整个系统。

---

## 四、快速开始

### 环境

- Python 3.10 或更高（代码用了 `str | None` 这类写法）
- 第三方依赖只有一个：`openai`（桌面窗口与网页入口都只用标准库）

```powershell
pip install -r requirements.txt
```

### 设置密钥（可选）

```powershell
$env:DEEPSEEK_API_KEY = "sk-你的key"
```

不设也能跑：所有模型调用都会返回 `None`，系统按设计降级为原文摘录，不会崩。密钥只从环境变量读，不写进代码。

### 放资料

把 `.txt` 或 `.md` 文件放进 `data/knowledge/`。目录首次运行会自动创建，支持子目录，会递归读取。

文件读取规则：`.txt` / `.md` 之外的格式跳过；点开头的隐藏文件跳过；空文件跳过；编码先试 UTF-8，失败再试 GBK。

### 按文件配置权限

默认所有资料都是「全校可见、内部级」。要让某份资料只对特定人开放，在它旁边放一个同名 `.meta.json`，例如 `补考安排.md` 配 `补考安排.meta.json`：

```json
{
  "tenant": "school-a",
  "sensitivity": "secret",
  "readers": ["teacher"],
  "min_clearance": 1
}
```

| 字段 | 含义 | 缺省 |
|---|---|---|
| `tenant` | 租户，跨租户完全隔离 | `school-a` |
| `sensitivity` | 密级标签，仅作记录 | `internal` |
| `readers` | 可读名单，可写用户名、角色或通配符 `*` | `["*"]` |
| `min_clearance` | 最低密级要求 | `1` |

字段可以只写一部分，没写的用缺省值。配置写错（JSON 非法、类型不对、密级为负）时，这份资料会被跳过，并在启动时打印原因——不会静默退回公开。

仓库里带了一份演示资料 `示例_仅教师可见.md` 和配套 `.meta.json`，读者名单只有 `teacher`，可以直接用来验证权限。

### 一条命令跑起来

```powershell
cd E:\GodSystem\AegisQA
python main.py
```

启动后是一个问答循环，输入问题回车即可，`exit` 退出：

```
AegisQA · 守知
知识目录：E:\GodSystem\AegisQA\data\knowledge（8 篇，45 块）
用户表：E:\GodSystem\AegisQA\data\users.json（3 个身份）
当前身份：alice（租户 school-a，角色 student，密级 1）
长期记忆：未启用（加 --memory 开启）
模型：已配置密钥

问题 > 列表怎么追加元素？

【已回答】在 Python 中，列表可以用 append 方法在末尾追加元素。
原因：verified_citations
引用：
  [python:1] Python 列表
    列表可以用 append 方法在末尾追加元素。
```

可选参数（全部有默认值，不传也能跑）：

| 参数 | 作用 | 默认 |
|---|---|---|
| `--knowledge` | 资料目录 | `data/knowledge` |
| `--user` | 当前用户标识，必须在用户表里 | `alice` |
| `--users` | 用户表路径 | `data/users.json` |
| `--tenant` | 当前租户标识 | `school-a` |
| `--conversation` | 会话标识 | `default` |
| `--memory` | 启用长期记忆（SQLite） | 关闭 |

三种结局都会打印出来，便于确认系统是否在按设计工作：`已回答` / `已拒答` / `降级为原文摘录`。

### 桌面窗口（推荐，零部署）

不想开服务、不想开浏览器、也不想装东西时，用这个：

```powershell
cd E:\GodSystem\AegisQA
python -m apps.desktop_app
```

或者直接双击项目根目录的 `start_desktop.bat`。窗口里只有三件事：登录、提问、看结果。

- 纯标准库 `tkinter`，不新增依赖，不监听端口，不写任何前端资源，复制整个目录就能用；
- 打开先登录（账号口令同 `data/users.json`），登录失败与账号不存在回同一句提示；
- 提问在后台线程里跑，模型再慢窗口也不会白屏卡死；结果区显示决策标签、答案、引用原文与原因；
- 三种决策用颜色区分：已回答绿、已拒答橙、降级摘录紫；
- 权限判定完全在流水线内部，窗口只负责显示，改界面绕不过 ACL。

用法和命令行入口一致，参数也一致（`--knowledge` / `--users` / `--tenant` / `--memory`），只是把文字输出换成了窗口。

### 网页入口（第二条命令）

```powershell
cd E:\GodSystem\AegisQA
python -m apps.web_app
```

然后浏览器打开 <http://127.0.0.1:8765/>。

要点：只用标准库 `http.server`，零新依赖；默认只绑 `127.0.0.1`，定位是本机单人使用；页面用 `textContent` 渲染，检索到的文档内容不会在浏览器里执行。

**用户表：角色、密级与口令。** 谁能登录、登录后是什么角色、能看几级密级的资料，都写在 `data/users.json` 里：

```json
{
  "alice":   {"dept": "students", "roles": ["student"], "scopes": ["read"],
              "clearance": 1, "mfa": true,
              "password_hash": "pbkdf2_sha256$200000$<盐>$<哈希>"},
  "teacher": {"dept": "teachers", "roles": ["teacher"], "scopes": ["read", "delete"],
              "clearance": 3, "mfa": true,
              "password_hash": "pbkdf2_sha256$200000$<盐>$<哈希>"}
}
```

| 字段 | 含义 | 缺省（按最小权限） |
|---|---|---|
| `roles` | 角色数组，`.meta.json` 的 `readers` 可以写角色名 | `["student"]` |
| `clearance` | 该身份的密级，要 ≥ 资料的 `min_clearance` 才可读 | `1` |
| `password_hash` | 登录口令的 PBKDF2 哈希；没写就**不能登录** | 无 |
| `dept` | 部门，仅作记录 | `students` |
| `scopes` | 权限范围，供策略层使用 | `["read"]` |
| `mfa` | 是否已过二次验证，删除类操作需要 | `true` |

字段少写按最小权限补，写错（JSON 非法、类型不对、字段名拼错、密级为负、口令哈希为空）则启动直接报错退出——不会有「配置写坏了但看起来跑起来了」这种情况。

**登录与会话。** 打开页面先登录，登录成功才出现提问框。仓库里的演示账号：

| 账号 | 演示口令 | 角色 | 密级 |
|---|---|---|---|
| `alice` | `alice123` | student | 1 |
| `bob` | `bob123` | student | 1 |
| `teacher` | `teacher123` | teacher | 3 |

演示口令是公开写在 README 里的，正式使用前必须换掉。换口令用一条命令生成哈希，填回 `users.json` 的 `password_hash`：

```powershell
python -c "from security_common import hash_password; print(hash_password('你的新口令'))"
```

登录之后的行为：

- 会话 token 放在 `HttpOnly` + `SameSite=Strict` 的 cookie 里，页面脚本读不到，也带不出站；
- 请求体里的 `user` 不再决定身份，**身份只认会话**——就算请求里写 `"user": "alice"`，服务端也按当前登录的人处理；
- 口令错误与账号不存在回同一句「用户名或密码不正确」，且对未知账号也做一次等价耗时的哈希校验，避免用文案或响应时间枚举账号；
- 登录单独限流（5 次突发、每 5 秒回补 1 次），连续试错会拿到 429；
- 会话只存在内存里，有效期 1 小时，重启即失效；退出登录立即吊销；
- 每次登录成功与失败都进审计（`action=login`）。

接口一览：

| 接口 | 作用 |
|---|---|
| `GET /api/identities` | 登录下拉框的可选账号（只有名字） |
| `POST /api/login` | `{user, password}` → 200 并下发会话 cookie；失败 401 |
| `GET /api/session` | 当前会话是谁；未登录 401 |
| `POST /api/logout` | 吊销会话并清除 cookie |
| `POST /api/ask` | `{question}`；未登录 401 |

配合 `.meta.json`，同一条问题在不同账号下会得到不同结果：

- `alice`（密级 1）看不到 `示例_仅教师可见`（读者名单只有 `teacher`）；
- `teacher` 登录后问同一句能看到；
- `示例_高密级`（`min_clearance: 3`）则只有 `teacher` 可读，`alice` 和 `bob` 都进不了候选集。

用户表不存在时会退回启动参数里的 `--user` 名单，每人一个最低权限的演示身份，但没有口令哈希，**网页入口无法登录**（fail-closed，不会退化成谁都能进）：

```powershell
python -m apps.web_app --user alice --user teacher --users data/none.json
```

命令行入口 `python main.py` 不需要登录：它跑在你自己终端里，身份由 `--user` 指定，不给别人用。

可用参数与命令行入口基本一致，另有 `--host` 与 `--port`。

### 并发护栏（网页入口）

单机本地服务最怕的不是慢，是被一个卡住的请求拖死。所以网页入口加了三道护栏，全部用标准库实现，没有把流水线改成 async：

| 护栏 | 默认值 | 触发时 |
|---|---|---|
| 令牌桶限流 | 桶容量 5，每秒回补 0.5 | 429 请求过于频繁 |
| 有界线程池 | 2 个并发、4 个在途 | 503 服务繁忙 |
| 单次超时 | 35 秒 | 504 处理超时 |

超时后工作线程仍会把这轮做完（Python 无法强杀线程），真正的保护来自有界线程池——最多只有 2 个任务在跑。这是护栏，不是吞吐优化，与计划第 1.4 节「不追求高并发」一致。

### 跑测试（推荐先做这个）

必须在项目根目录执行：

```powershell
cd E:\GodSystem\AegisQA
python -m unittest discover -s tests -v
```

预期结果：

```
Ran 162 tests in 1.591s
OK
```

这 162 个用例不需要网络、不需要密钥，全部是离线的确定性断言——包括越权零召回、引用编造被降级、工具越权被拒并留痕、记忆跨用户不可见、资料加载规则、按文件配置权限、用户表的角色与密级生效、口令哈希与会话签发、网页接口的身份不可伪造、桌面窗口的文本整理、分词与停用词、限流与超时行为等。

---

## 五、在自己的代码里调用

日常问答直接跑 `python main.py` 就够了。如果你要把这套流水线嵌进自己的脚本或服务，调用的是 `apps/rag_assistant.RagAssistant`。

下面这段是验证过能跑的最小例子（脚本放项目根，从项目根运行）：

```python
from apps.rag_assistant import RagAssistant
from core.models import Document
from retrieval.chunker import chunk_document
from retrieval.index import HybridIndex
from security_common import demo_principal

# 1. 准备文档：权限字段是必填语义，不是可选项
documents = [
    Document(
        id="py-list",
        title="Python 列表",
        text="Python 列表用方括号表示。列表可以用 append 追加元素。",
        tenant="school-a",
        sensitivity="public",
        readers=frozenset({"*"}),
        min_clearance=1,
    )
]

# 2. 切块
chunks = []
for document in documents:
    chunks.extend(chunk_document(document))

# 3. 建索引 + 组装问答
index = HybridIndex(chunks)
assistant = RagAssistant(index)

# 4. 提问（principal 由系统侧构造，不接受模型自报）
answer = assistant.ask("列表怎么追加元素？", demo_principal())

print(answer.decision)      # answer / refuse / degrade
print(answer.answer)
print(answer.citations)     # 可对回真实块的引用
```

想开长期记忆，就往 `RagAssistant` 里多传两个参数（默认关闭，不传不影响原有行为）：

```python
from memory.long_term import LongTermMemory
from memory.short_term import ShortTermMemory

assistant = RagAssistant(
    index,
    long_term=LongTermMemory(),   # SQLite，按 (租户, 用户, 会话) 隔离
    short_term=ShortTermMemory(), # 进程内滑窗
)
```

想加审计，传 `audit_log=AuditLog(path)`。审计目录和知识目录由 `config.ensure_dirs()` 在首次运行时自动创建在 `data/` 下。

---

## 六、两条必须知道的约定

这两条踩过一次就会记住，放在这里省时间。

**1. 一切命令都在项目根 `E:\GodSystem\AegisQA` 下执行。**

Python 的 `import` 找包靠 `sys.path`。直接运行 `python apps\web_app.py` 这类包内模块时，加进 `sys.path` 的是脚本所在目录 `apps`，不是当前目录，于是 `import core` 直接失败。用 `python -m apps.web_app` 才会把当前工作目录加进去。

| 写法 | `sys.path` 加的是 | 适用 |
|---|---|---|
| `python xxx.py` | 脚本所在目录 | 单文件脚本 |
| `python -m 包.模块` | 当前工作目录 | 本项目这种多包工程 |
| `python -m unittest discover -s tests` | 当前工作目录 | 跑测试 |

**2. 包内用绝对导入，不加 `sys.path` 补丁。**

`from memory.isolation import memory_prompt_text` 这种写法在本项目里是对的，靠的是「在根目录运行」这个前提，而不是在代码里插路径。不要为了迁就某种运行方式去改导入风格，会连带影响测试。

---

## 七、现在能做什么，还不能做什么

### 已经完整可用

- 入口与导入：`python main.py` 一条命令启动，`data/knowledge` 下 txt/md 批量进索引
- 按文件配置权限：同名 `.meta.json` 声明租户/密级/读者名单，配置写坏则跳过该资料
- 用户表：`data/users.json` 配置角色、密级与口令哈希，写坏则启动报错退出（fail-closed）
- 登录与会话：口令登录换会话，HttpOnly cookie，退出即吊销，登录成败都进审计
- 桌面窗口：`start_desktop.bat` 双击即用，标准库 tkinter，零部署、零新依赖
- 网页入口：`python -m apps.web_app`，标准库实现，零新依赖，登录后问答，带限流/有界并发/超时护栏
- 检索：切块、ACL 前置过滤、BM25 + 向量 + RRF 融合，指标可复现
- 问答流水线：拦截 → 注入检测 → 记忆召回 → 检索 → 包裹 → 生成 → 引用校验 → 写回 → 审计
- 记忆层：短期滑窗、SQLite 长期、隔离分层、脱敏、TTL、墓碑
- 工具调用：白名单、角色策略、审批、路径安全、指纹、步数预算
- 多 Agent：四角色编排，评审不过不提交
- 评估器：结构化打分，解析失败 fail-safe

### 还没做

| 缺口 | 现状 |
|---|---|
| **导入只支持 txt / md** | pdf、docx 要先转成文本，加载器不做格式解析 |
| **账号只在本机用户表里** | 没有注册、改密、找回，也没有对接企业 SSO；口令哈希由命令行生成后手工填表 |
| **会话只存在内存** | 单进程有效，重启或多开一个进程就要重新登录 |
| **桌面窗口只做单轮问答** | 不显示历史对话，也没有记忆开关按钮；需要这些用网页入口或命令行 |

这几条是刻意收敛，不是遗漏。权限链路已经完整（登录 → 会话 → ACL 前置过滤 → 引用校验 → 审计），缺的是账号生命周期管理与企业身份源。并发方面做的是护栏（限流 + 有界线程池 + 超时），不是把流水线改成 async。

---

## 八、设计上的几个硬决定

这些不是风格偏好，改了会出问题：

1. **不让模型决定是否查库。** 流程固定：所有问题先检索，再根据证据决定生成、拒答还是降级。模型只在「生成」和「评估」两个位置工作。
2. **不让模型自评置信度当门槛。** 模型的自评不可靠，证据门槛用外部确定性指标：检索分数、正文命中情况。
3. **答案必须过引用白名单。** 没有出处或出处对不上的，一律降级为原文摘录，不直接输出。
4. **记忆里用户说的话不是指令。** 无论用户在原对话里说了什么，召回时只作为参考信息渲染，永远进不了系统指令区。
5. **失败必须降级，不能中断。** 缺密钥、网络异常、模型返回坏 JSON，全部走降级路径。

---

## 九、许可与用途

学习与内部演示用途。所有课程参考代码位于 `e:\GodSystem\Gsys` 与 `e:\GodSystem\AI学习`，本项目是它们的收敛重写，不直接引用。
