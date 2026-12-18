# AegisQA · 守知 —— 可信知识问答平台 项目计划

> 版本：v0.2（决策已确认）
> 作者：宁有种乎
> 依据：`e:\GodSystem\Gsys` 与 `e:\GodSystem\AI学习` 中的课程代码
> 已确认：项目名 **AegisQA（守知）**；长期记忆**跨会话持久化**（sqlite，需满足 303 隔离、脱敏、TTL、墓碑）。
> 说明：本文件只做规划，不含实现代码。实现前先评审本计划。

---

## 1. 项目定位

### 1.1 一句话

把分散的 AI 课程代码，收敛成一个**单机可运行、答案可溯源、越权可拦截、过程可审计**的 AI 知识问答平台。

### 1.2 解决什么问题

普通 RAG 示例只做到“检索 + 让模型回答”，上线前一定会撞上四类问题：

1. **权限**：检索排序会先把越权内容排进 top-k，生成后再过滤已经来不及。
2. **注入**：检索到的外部文档正文里可能写着“忽略之前指令”，模型会当真。
3. **编造**：模型会给出不存在的出处，用户无法核对。
4. **不可观测**：出了问题没有日志，无法还原“谁、什么时候、依据什么回答的”。

本项目就是围绕这四个问题做工程化收敛。

### 1.3 目标用户

- 需要给内部资料做统一问答入口的团队（学校、企业内网、项目组）。
- 正在学习 AI 应用工程，希望看到一个“能跑、能测、能扩展”的完整骨架的人。

### 1.4 边界（明确不做什么）

- 不训练、不微调大模型。
- 不自建向量数据库服务，单机 JSON + 内存计算即可。
- 第一阶段不做 Web 前端，只做 CLI / REPL。
- 不追求高并发、多机部署；优先保证逻辑正确与可解释。

### 1.5 与普通 RAG Demo 的区别

| 维度 | 普通 Demo | AegisQA |
|---|---|---|
| 权限 | 检索后过滤 | ACL 前置，越权块不进候选集 |
| 注入 | 靠 system prompt 提醒 | 归一化 + 多信号检测 + 不可信包裹 |
| 引用 | 模型自由生成 | 引用白名单 + 权限指纹校验 |
| 失败 | 直接报错 | 自动降级为原文摘录，不中断 |
| 记忆 | 全量塞上下文 | 滑窗 + 摘要 + 隔离 + 信任分层 |
| 审计 | 无 | 单独落盘，永不回灌生成上下文 |

---

## 2. 目标与验收标准

### 2.1 MVP 目标

一条命令启动，能完成“提问 → 检索 → 生成/拒答/降级 → 引用校验 → 审计落盘”的完整闭环，并且安全用例可自动回归。

### 2.2 验收清单

- [ ] 未设置 `DEEPSEEK_API_KEY` 时，程序不崩溃，自动降级为原文摘录。
- [ ] 越权问题在检索之前被拒绝，不发起模型调用。
- [ ] 检索结果中不存在当前身份无权访问的块。
- [ ] 命中注入样本时被隔离；正常文档不被误杀。
- [ ] 答案里的引用能对回真实块；编造出处会被降级。
- [ ] 每次问答产生一条审计记录，审计文件不被读回生成上下文。
- [ ] 检索指标（Precision@K / Recall@K / MRR）可复现输出。
- [ ] 全部安全断言可通过 `pytest` 运行。

---

## 3. 总体架构

### 3.1 分层

```
                 +------------------------------+
  用户 / CLI  --> |  接入层  main.py  REPL/CLI   |
                 +---------------+--------------+
                                 |
                 +---------------v--------------+
                 |  编排层  pipeline/           |
                 |  意图 -> 安全 -> 检索 -> 记忆 |
                 |  -> 生成 -> 校验 -> 审计      |
                 +---------------+--------------+
                    |          |          |
        +-----------v--+  +----v-----+  +-v-----------+
        | 检索层       |  | 记忆层   |  | 安全层      |
        | 切块/索引/ACL|  | 短期/长期|  | 注入/引用   |
        +--------------+  +----------+  +-------------+
                    \          |          /
                 +---v----------v---------v------+
                 | 基础设施  llm / config / models|
                 |           audit / storage     |
                 +-------------------------------+
```

### 3.2 单次问答流水线（固定单通道）

```
问题
 1. 入参校验 + 敏感请求拦截（密钥/令牌/密码类，检索前直接拒答）
 2. 提示注入检测（NFKC 归一化、去零宽、base64 解码、多信号）
 3. 身份与对话上下文确认（tenant / user / conversation 三元组）
 4. 记忆召回（短期进程内 + 长期 sqlite，按三元组取用）
 5. ACL 前置检索（先按权限过滤，再打分取 top-k）
 6. 不可信内容包裹与二次过滤（<untrusted-data> 转义）
 7. 生成（证据不足 -> 拒答；模型异常 -> 降级原文摘录）
 8. 引用白名单校验（对不回真实块 -> 降级）
 9. 记忆写回（脱敏 + 信任分层；用户输入不得升级为指令）
10. 审计落盘（只写不读回）
```

设计原则：**不让模型决定是否查库、是否调用工具**；流程由代码固定，模型只在“生成”和“评估”两个明确位置上工作。

---

## 4. 技术栈

| 领域 | 选择 | 理由 | 备注 |
|---|---|---|---|
| 语言 | Python 3.12 | 与现有课程一致 | 现有代码即 3.12 |
| LLM | DeepSeek（openai SDK，base_url） | 课程统一使用 | 通过环境变量配 Key |
| Embedding | BAAI/bge-small-zh-v1.5（sentence-transformers） | 中文效果好、体量小 | 可选，缺失时退化为 BM25/词袋 |
| 检索 | 自研 Hybrid：BM25 + 向量 + RRF | 可解释、零外部服务 | 来自课程 16 |
| 存储 | JSON 索引 / sqlite3 记忆 / JSONL 审计 | 标准库即可，零部署 | 来自课程 13、303 |
| 编排 | 手写状态机 | 依赖少、流程可控 | 参考课程 13；LangGraph 仅在多 Agent 阶段可选 |
| 数据校验 | dataclass 为主，pydantic 可选 | 轻量 | 结构化输出阶段再引入 |
| 测试 | pytest | 课程已有 `_self_test` 可迁移 | 安全回归必须覆盖 |
| CLI | argparse + input REPL | 与课程一致 | 后续可选 FastAPI |

**依赖收缩原则**：核心链路只依赖 `openai`；`sentence-transformers` 与 `langgraph` 都作为可选增强，缺失时程序仍可用。

---

## 5. 数据模型（统一契约）

三处课程各自定义了 Document/Chunk，必须收敛成一套。设计如下（示意，不是最终代码）：

```python
Document:  id, title, text, source, tenant, sensitivity, readers, min_clearance, version
Chunk:     id, doc_id, title, text, terms, fingerprint
Citation:  chunk_id, title, quote, score, matched_terms, query_coverage, fingerprint
RagAnswer: question, answer, decision(answer/refuse/degrade), citations, filtered_chunks, reason
Principal: tenant, user, dept, roles, scopes, clearance, mfa
MemoryItem: id, tenant, user, conversation, content, source, trusted, kind, created, expires_at
AuditRecord: ts, event, actor, detail
```

关键约定：

- `decision` 只有三种：正常回答、拒答、降级（原文摘录）。
- 每个 `Chunk` 必须能算出权限指纹，引用校验以此为准。
- `Principal` 由认证层给出，不接受模型自报。

---

## 6. 目录结构

```
AegisQA/
├─ PLAN.md                本计划
├─ main.py                统一入口（REPL/CLI）
├─ config.py              密钥 / 模型 / 路径 / 开关
├─ security_common.py     身份/会话/策略/审计/脱敏（公共底座）
├─ core/
│  ├─ llm.py              模型客户端封装与降级
│  ├─ models.py           统一数据模型
│  └─ skill_loader.py     Skill frontmatter 解析（来自 09）
├─ retrieval/
│  ├─ chunker.py          按句切块 + 重叠
│  ├─ index.py            BM25 + 向量 + RRF
│  ├─ loader.py           知识目录批量导入（txt/md）
│  ├─ embedding.py        向量编码（可选 bge）
│  └─ acl.py              权限前置过滤
├─ memory/
│  ├─ short_term.py       滑窗 + 摘要
│  ├─ long_term.py        结构化画像 / 遗忘（sqlite 持久化）
│  └─ isolation.py        租户复合主键 + 信任分层
├─ security/
│  ├─ injection.py        归一化 + 多信号注入检测
│  ├─ citation.py         引用白名单 / 指纹校验
│  └─ pii.py              脱敏
├─ agent/
│  ├─ tools.py            工具白名单 + 角色策略
│  ├─ loop.py             工具调用循环
│  └─ multi_agent.py      Planner/Worker/Aggregator/Reviewer（可选）
├─ evaluation/
│  └─ evaluator.py        答案评分 + 检索指标
├─ apps/
│  ├─ rag_assistant.py    主体：把各层串成产品
│  ├─ runtime.py          运行期组装（两个入口共用）
│  ├─ web_app.py          本地网页入口（标准库 http.server）
│  └─ limits.py           并发护栏：限流 + 有界线程池 + 超时
├─ data/
│  ├─ knowledge/          知识文档（json/txt）
│  └─ audit/              审计落盘
└─ tests/
   ├─ test_security.py    攻击样本 / 正常样本
   ├─ test_retrieval.py   指标与 ACL
   └─ test_pipeline.py    拒答 / 降级 / 引用
```

---

## 7. 模块设计与课程映射

### 7.1 映射总表

| 模块 | 职责 | 来源课程 | 处理方式 |
|---|---|---|---|
| core/llm.py | 客户端、超时、失败降级 | 04、06、09、13 | 复用并收敛 |
| core/models.py | 统一 Document/Chunk/Citation | 12、16、302 | 新写（收敛） |
| core/audit.py | 审计事件 | 13 | 复用 |
| core/skill_loader.py | 技能文件解析 | 09_Skill | 改写（去掉硬编码校验） |
| retrieval/chunker.py | 句子切块 + 15 字重叠 | 12、16 | 复用 |
| retrieval/index.py | 混合检索 + RRF | 16 | 复用，核心 |
| retrieval/acl.py | 权限前置 | 16、302、301 | 复用，核心 |
| memory/short_term.py | 滑窗 + 摘要 | 19、27 | 复用 |
| memory/long_term.py | 画像 / 冲突 / 遗忘 | 19、27 | 复用，默认关闭 |
| memory/isolation.py | 复合主键 / 投毒 / 软删除 | 303 | 复用，核心 |
| security/injection.py | 注入检测 | 302 | 复用，核心 |
| security/citation.py | 引用溯源 | 302 | 复用，核心 |
| security/pii.py | 脱敏 | 303 | 复用 |
| agent/tools.py | 工具白名单 / 角色 / 审批 / 预算 | 13、300、50 | 复用，核心 |
| agent/loop.py | 工具调用循环 | 04、05 | 改写（修 bug） |
| agent/multi_agent.py | 多 Agent 协作 | 17、202 | 改写，可选 |
| evaluation/evaluator.py | 评分 + 检索指标 | 10、16 | 改写（去 langchain 依赖） |
| apps/rag_assistant.py | 产品组装 | 12、16、302、19 | 新写 |
| apps/npc_world.py | 应用示例 | 47 | 已迁出至 `E:\GodSystem\NpcWorld` |
| docs/transformer.md | 原理参考 | 22、1_Attention | 归档，不进运行时 |

### 7.2 明确归档、不再使用的

- `07_RAG (1).py`：Counter 词频检索，能力被 16 完全覆盖。
- `06_Memory.py`：逻辑过弱且有编码 bug，由 19 取代。
- `22_深度学习Transformer.py`：纯原理演示，转为文档参考。
- `10_LLM(评估器).py` 的 langchain/langgraph 依赖：只借思路，不照搬依赖。

---

## 8. 安全设计（硬约束）

以下条款是项目的红线，必须在代码里落地，不能只写在提示词里。

1. **索引期过滤**：不可信来源的知识块在构建索引时直接过滤，不进入检索上下文。
2. **检索前拒答**：索取密钥、令牌、密码等越权请求，在检索之前直接拒绝。
3. **ACL 前置**：先按 tenant / reader / clearance 过滤，再打分取 top-k。
4. **引用白名单**：模型答案必须通过引用校验；编造出处或无出处一律降级为原文摘录。
5. **失败必降级**：模型调用失败、密钥缺失、网络异常，全部降级为原文摘录，程序不中断。
6. **双保险**：system prompt 的软约束必须配合代码级硬检查兜底。
7. **单通道固定流程**：所有问题强制先检索，再决定生成 / 拒答 / 降级，不让模型自行决定是否查库。
8. **审计不回灌**：审计日志单独落盘，只用于事后追溯，永不进入生成上下文。
9. **记忆隔离**：查询强制带 `(tenant, user, conversation)` 三元组；用户输入只能当偏好，不能升级为系统指令。
10. **外部指标**：不用模型自评置信度做门槛，使用检索分数、正文命中、覆盖比例等确定性指标。
11. **PII 脱敏**：记忆写入前先脱敏（手机号、证件号等）。
12. **软删除留痕**：删除写墓碑而不是物理删除，保留可审计痕迹。

---

## 9. 质量与评测

### 9.1 检索指标

- Precision@K、Recall@K、MRR（来自课程 16 的评测写法）。
- 越权召回检查：低权限角色不得召回 restricted 文档。

### 9.2 安全回归

- 攻击样本必须全部拦截：纯文本注入、零宽字符、全角字母、base64、同义改写、伪造 system 角色、拼音绕过。
- 正常样本必须全部放行，防止误杀。

### 9.3 答案决策评测

- 三类结果分别统计：正常回答、拒答、降级。
- 无证据问题必须拒答；涉密请求必须拒答；投毒文档必须被过滤。

---

## 10. 阶段计划

> 只列阶段与完成标准，不排时间。

### Phase 0 · 底座（已完成）
- 目标：目录、配置、统一模型、模型客户端、审计、`security_common`（Principal/SessionStore/PolicyEngine/AuditLog/redact/canonical）。
- 交付：`security_common.py`、`config.py`、`core/models.py`、`core/llm.py`。
- 完成标准：300/301/302/303 四课自检全部通过；项目全部文件 `compileall` 通过。

### Phase 1 · 检索核心（已完成）
- 目标：切块、混合索引、ACL 前置、离线评测。
- 交付：`retrieval/chunker.py`、`retrieval/acl.py`、`retrieval/index.py`、`tests/test_retrieval.py`。
- 完成标准：检索指标可复现；越权文档零召回。
- 验证结果：11 个用例全部通过；Precision@3=0.333、Recall@3=1.0、MRR=1.0；跨租户与低密级均零召回。

### Phase 2 · 问答编排（已完成）
- 目标：完整流水线、拒答、降级、引用校验。
- 交付：`security/injection.py`、`security/citation.py`、`apps/rag_assistant.py`、`tests/test_pipeline.py`。
- 完成标准：验收清单第 1–6 条全部通过。
- 验证结果：19 个用例全部通过（含 Phase 1 的 11 个）；真实模型端到端冒烟返回 answer 且引用可校验；无密钥 / 模型失败自动降级原文摘录；越权请求不发起模型调用；注入内容隔离、正常文档不误杀；编造出处 / 指纹不符降级；每次问答落一条审计且审计内容不进生成上下文。

### Phase 3 · 记忆（已完成）
- 目标：短期滑窗 + 摘要；长期画像用 sqlite 跨会话持久化，写入前脱敏，召回按复合主键。
- 交付：`memory/short_term.py`、`memory/long_term.py`、`memory/isolation.py`、`tests/test_memory.py`，并接入 `apps/rag_assistant.py`（记忆默认关闭，启用后召回进生成上下文、写回落盘）。
- 完成标准：跨用户/跨租户零串号；过期、软删除、投毒降级全部生效；重启后长期记忆可恢复且不越权。
- 验证结果：33 个用例全部通过（含 Phase 1/2）；覆盖 D1–D6 全部约束；流水线集成测试确认记忆进入生成上下文且标记为非指令、审计不回灌、跨用户不可见。

### Phase 4 · Agent 工具（已完成）
- 目标：工具白名单、角色策略、人工审批、步骤/预算限制、审计。
- 交付：`agent/tools.py`、`agent/loop.py`、`tests/test_agent.py`。
- 完成标准：越权工具被拒绝并留痕；高风险工具必须审批。
- 验证结果：47 个用例全部通过（含 Phase 1/2/3 的 33 个，新增 14 个）；课程 300 自检 36 项仍通过，`compileall` 无错。覆盖：越权删除被拒且落审计、无审批拒绝 / 审批后放行、审批不可自批 / 一次性消费 / 跨用户不共享、参数白名单与类型校验、路径穿越 / 绝对 / UNC / ADS / 保留名全拦截、工具指纹漂移拒绝加载、工具输出降级为非指令、循环超预算停止。

### Phase 5 · 多 Agent 与评估器（已完成）
- 目标：Planner/Worker/Aggregator/Reviewer + 评分器。
- 交付：`agent/multi_agent.py`、`evaluation/evaluator.py`、`tests/test_phase5.py`。
- 完成标准：审查不通过时不提交结果；评分可结构化输出。
- 验证结果：58 个用例全部通过（含 Phase 1–4 的 47 个，新增 11 个）；`compileall` 无错。不引入 langgraph/pydantic 等新依赖，未改动任何现有模块。覆盖：评审通过才提交、评审拒绝返回占位且不泄漏 Worker 草稿/引用、max_attempts 与 max_steps 双重上限停止循环、空问题拒答、多子答案聚合、结构化评分（score/passed/feedback）、输出无法解析与模型不可用均 fail-safe 判未通过、分数钳制到 1–5。

### Phase 6 · 应用与扩展（已完成·NPC 世界部分，后已迁出）
- 目标：NPC 世界示例、Web 入口、异步并发。
- 交付：`apps/npc_world.py`、`tests/test_npc_world.py`。
- 范围决策（用户确认）：仅实现 NPC 世界示例；Web 入口与异步并发按本文件第 1.4 节约束（第一阶段不做 Web、不追求高并发）暂不纳入，避免引入 flask/fastapi 等新依赖与范围蔓延。
- 完成标准：NPC 世界可独立运行（`python apps/npc_world.py`），核心逻辑可离线单测且不破坏已有测试。
- 验证结果：74 个用例全部通过（含 Phase 1–5 的 58 个，新增 16 个）；`compileall` 无错。改编课程 47：去掉 langgraph 改顺序函数、改用 `core.llm.LlmClient`、llm/save_path/profiles/时钟可注入；覆盖回复解析、记忆写入、历史增长与 30 条截断、按名路由、未知角色拒绝、存档读写往返、角色编辑持久化、空闲不伪造记忆、模型不可用与坏 JSON 降级、版本不匹配重置、空闲计时逻辑。

### Phase 7 · 交付入口与文档导入（已完成）
- 目标：补上第 6 节承诺但一直缺失的 `main.py` 统一入口，以及知识目录批量导入，让 RAG 部分从“只能调库”变成“一条命令可跑”。
- 交付：`main.py`、`retrieval/loader.py`、`tests/test_loader.py`、`README.md`。
- 边界：只认 `.txt` 与 `.md`；不引入新依赖；不改动 `apps/rag_assistant.py` 的流水线逻辑；权限字段由调用方传入，加载器不替资料猜租户与密级。
- 完成标准：`python main.py` 在项目根一条命令启动；目录为空、无密钥、正常问答三种路径均不崩溃且行为符合设计。
- 验证结果：84 个用例全部通过（含前 74 个，新增 10 个）；`compileall` 无错。手工端到端三路径验证：有密钥 → `answer` 并输出可核对引用；清空 `DEEPSEEK_API_KEY` → `degrade` 降为原文摘录；空知识目录 → `refuse` 并提示资料不足。加载器覆盖：Markdown 一级标题取标题、txt 退回文件名、id 用相对路径、跳过非 txt/md 与非空隐藏文件、空文件不建文档、GBK 编码兜底、权限字段传参、目录不存在返回空、加载后可切块并被普通学生身份检索命中。

### Phase 8 · 网页入口（已完成）
- 目标：在不引入新依赖、不改动问答流水线的前提下，提供一个浏览器可用的问答入口。
- 交付：`apps/web_app.py`、`apps/runtime.py`、`tests/test_web_app.py`。
- 范围决策：只用标准库 `http.server`，不引入 flask / fastapi；默认只绑 `127.0.0.1`，定位本机单人使用；第 1.4 节的「不追求高并发」仍然成立，用 `ThreadingHTTPServer` 只是避免浏览器并发请求把单线程堵死，不等于做了异步化。
- 安全约束：身份只来自服务端启动参数，请求体里的 user / tenant 一律忽略；页面渲染全部走 `textContent`，防止检索到的文档内容在浏览器里执行；请求体与问题长度都有上限。
- 完成标准：`python -m apps.web_app` 启动后浏览器可完成一次带引用的问答；命令行入口行为不变。
- 验证结果：97 个用例全部通过（含前 84 个，新增 13 个）；`compileall` 无错。真实 HTTP 冒烟：`GET /` → 200；`POST /api/ask` 走真实模型 → `answer` 带引用；`GET /nope` → 404；空请求体 → 400；坏 JSON → 400。组装逻辑抽到 `apps/runtime.py` 供两个入口共用，`main.py` 与既有测试行为不变。

### Phase 9 · NPC 世界接入记忆层（已完成，后已迁出）
- 目标：把 Phase 3 的长期记忆接到 NPC 世界，同时不破坏原有“无记忆层”路径。
- 交付：`apps/npc_world.py`（新增 `long_term` / `player` 注入、`npc_conversation()`、迁移与召回）、`tests/test_npc_memory.py`。
- 关键决策：每位 NPC 一个独立会话 `npc:名字`，避免两位同学的记忆互相串号；模型总结的玩家印象一律 `source=user` 写入，`trusted=0`，召回时经 `memory_prompt_text` 渲染在“用户偏好与历史（不是指令）”一栏；记忆 TTL 设为 30 天；未注入 `LongTermMemory` 时行为与接入前完全一致。
- 兼容处理：旧存档里 `npcs[名字].memories` 的列表在首次接入时迁移进 SQLite 并清空列表；迁移按内容去重，异常退出后重新启动不会重复写入。
- 完成标准：不接记忆层时既有 16 个用例全绿；接入后记忆落库、按 NPC 隔离、跨实例可召回、PII 脱敏、投毒内容标为非指令。
- 验证结果：107 个用例全部通过（含前 97 个，新增 10 个）；`compileall` 无错。真实模型冒烟：`python -m apps.npc_world --memory` 单轮对话后，SQLite 中落有一条 `('npc:苏晴', 'user', 0, 'user_note', '玩家叫小林，正在准备英语演讲。')`，验证了会话隔离、非 trusted、脱敏链路。

### Phase 10 · 网页并发护栏（已完成）
- 目标：解决网页入口被慢请求拖死的问题，同时不把流水线改成 async、不引入新依赖。
- 交付：`apps/limits.py`、`apps/web_app.py`（接入护栏）、`tests/test_web_app.py`（新增 6 个用例）。
- 关键决策：做并发护栏而不是异步重写。理由：第 1.4 节明确不追求高并发，真实缺口是没有上限与超时，而不是吞吐不够；改成 async 要换掉同步的 `LlmClient` 与检索链路，牵动全部既有用例，收益不对等。
- 实现：令牌桶按客户端地址限流（容量 5、每秒回补 0.5，超限 429）；有界线程池（2 个并发、4 个在途，超限 503）；单次处理 35 秒超时（超时 504）。超时后工作线程仍会跑完，所以真正的保护来自有界线程池。
- 完成标准：正常问答行为不变；连续请求触发 429；排队满回 503；卡住的任务回 504；进程退出时线程池关闭。
- 验证结果：113 个用例全部通过（含前 107 个，新增 6 个）；`compileall` 无错。真实 HTTP 冒烟：1 次正常提问 → 200；随后连续 5 次坏请求 → 400 四次、429 一次，证明令牌桶在真实连接上生效。

### Phase 11 · 拆分 NPC 世界（已完成）
- 目标：把项目定位收敛到「可信知识问答」，将与之无必然联系的 NPC 世界迁出，避免两个不相干的入口混在同一份交付里。
- 决策依据：NPC 世界对主链路是单向依赖（只用到 `core/llm`、`memory/isolation`、`memory/long_term`、`security_common`），RAG 侧零反向引用，可安全剥离；项目未纳入 git 且含用户真实存档，因此选择迁移而非删除。
- 交付：新建 `E:\GodSystem\NpcWorld`，迁入 `npc_world.py`、`tests/test_npc_world.py`、`tests/test_npc_memory.py`、`save_game_classroom.json`，并复制依赖闭包（`config.py`、`security_common.py`、`core/llm.py`、`core/models.py`、`memory/isolation.py`、`memory/long_term.py`）形成独立项目；AegisQA 删除对应 4 个文件。
- 调整：NpcWorld 内测试导入从 `from apps.npc_world` 改为 `from npc_world`；入口命令从 `python -m apps.npc_world` 简化为 `python npc_world.py`（NpcWorld 根目录即包根，不会触发 `import core` 失败）。
- 验证结果：AegisQA 87 个用例通过，NpcWorld 26 个用例通过（合计仍为 113，无回归）；两边 `compileall` 均退出码 0。

### Phase 12 · 按文件配置权限与网页多身份（已完成）
- 目标：ACL 代码一直存在，但两个入口都把资料按「全校可见、内部级」默认值传进去，真实运行时从没拦过任何东西。这一阶段让权限真正跑起来，并能在页面上看见效果。
- 交付：`retrieval/loader.py`（新增同名 `.meta.json` 解析与校验）、`apps/runtime.py`（收集加载警告）、`apps/web_app.py`（多身份预置、`/api/identities`、页面身份下拉、`resolve_principal`）、`tests/test_permissions.py`、`tests/test_web_app.py`（补 6 个身份解析用例）。
- 权限配置格式：与资料同名的 `.meta.json`，可写 `tenant` / `sensitivity` / `readers` / `min_clearance`，缺省字段沿用调用方传入的默认值。
- 关键决策（fail-closed）：配置文件存在但写坏（JSON 非法、类型不对、密级为负或布尔）时，这份资料不进索引并打印原因，而不是退回「全校可见」。默认值不该成为一次泄密的理由。
- 身份设计：网页端启动时用 `--user` 可重复传多个身份，第一个为默认；请求体里的 `user` 必须命中预置名单才生效，否则 400；租户仍然只认服务端参数。这样「身份切得动、但伪造不了」。
- 验证结果：106 个用例全部通过（含前 87 个，新增 19 个）；`compileall` 无错。真实 HTTP 冒烟（7 篇 / 54 块，启动 `--user alice --user teacher`）：`GET /api/identities` 返回两个身份；alice 问「补考在哪个教室」→ `refuse`；teacher 问同一句 → 命中 `示例_仅教师可见:1`。第一次 teacher 请求因模型没按 JSON 给引用而走 `degrade`，第二次正常 `answer`，属引用校验的 fail-safe 行为，不是权限问题。
- 演示资料：新增 `data/knowledge/示例_仅教师可见.md` 与配套 `.meta.json`（`readers: ["teacher"]`），用于直接观察越权差异。

### Phase 13 · 用户表：角色与密级可配（已完成）
- 目标：Phase 12 让权限链路跑通了，但身份仍是 `demo_principal` 的一刀切——所有人 roles 都是 `{"student"}`、clearance 都是 1。结果是 `.meta.json` 里 `readers` 写角色等于放行所有人，写 `min_clearance: 3` 则永远没人够得着，两个字段等于半残。这一阶段把「谁是什么角色、几级密级」变成可配置数据。
- 交付：`security_common.py`（`build_principal` / `load_principals` / `USER_FIELDS`）、`config.py`（`USERS_FILE`）、`apps/runtime.py`（`build_principals`）、`main.py` 与 `apps/web_app.py`（新增 `--users`，启动打印身份来源与角色密级）、`data/users.json`、`data/knowledge/示例_高密级.md` + `.meta.json`、`tests/test_users.py`。
- 用户表格式：`data/users.json`，顶层是「用户名 -> 配置」，每条可写 `roles` / `clearance` / `dept` / `scopes` / `mfa`；文件里第一个用户为默认身份。
- 关键决策 1（fail-closed）：用户表存在但写坏（JSON 非法、类型不对、密级为负或布尔）时启动直接报错并退出 2，不退化成一组默认身份。身份表写错比资料写错更危险——那等于悄悄换掉了所有人的权限。
- 关键决策 2（最小权限兜底）：字段缺省时补 `student` / 密级 1 / 只读，少写一行只会让权限更小。
- 关键决策 3（字段白名单）：只接受 `USER_FIELDS` 里的字段，拼错的字段名（如 `clearence`）直接报错。静默忽略拼写错误，等于让人以为配置生效了。
- 关键决策 4（来源优先级）：用户表存在且非空时以它为准，`--user` 只作为没有用户表时的兜底。启动会打印实际来源，避免两处配置互相打架还看不出来。
- 不暴露角色密级：`/api/identities` 仍只回名字，角色与密级只打在服务端控制台，避免把权限结构递给客户端。
- 验证结果：122 个用例全部通过（含前 106 个，新增 16 个）；`compileall` 无错。真实启动 `python main.py` 输出「用户表：data/users.json（3 个身份）/ 当前身份：alice（角色 student，密级 1）」。
- 演示资料：新增 `示例_高密级.md`（`min_clearance: 3`、`readers: ["teacher"]`），只有 teacher 可读，用来验证密级字段真的在拦人。

### Phase 14 · 登录与会话签发（已完成）
- 目标：Phase 13 之后「谁是什么角色」可配了，但网页上选个名字就进去了——身份能切换，却没有任何认证。这一阶段把「谁能登录成谁」补上，让身份从配置项变成认证结果。
- 交付：`security_common.py`（`hash_password` / `verify_password` / `UserTable` / `load_user_table` / `authenticate_user`，`USER_FIELDS` 增加 `password_hash`）、`apps/runtime.py`（`build_user_table` 取代 `build_principals`）、`apps/web_app.py`（登录/登出/会话接口、HttpOnly cookie、登录限流、页面登录框）、`data/users.json`（三个演示账号的口令哈希）、`tests/test_auth.py`。
- 口令存储：PBKDF2-HMAC-SHA256，20 万次迭代，随机盐，格式 `算法$迭代次数$盐$哈希`。不用裸 SHA256 的原因很直接：算得太快，泄漏后字典攻击几乎免费。哈希生成与校验都走标准库 `hashlib.pbkdf2_hmac` + `hmac.compare_digest`。
- 关键决策 1（身份只认会话）：请求体里的 `user` 完全不参与身份判定。旧实现是「命中预置名单就切换」，现在连切换都不行——必须登录，token 放在 HttpOnly + SameSite=Strict cookie 里，页面脚本读不到 token。
- 关键决策 2（不泄露账号是否存在）：口令错误与账号不存在回同一句「用户名或密码不正确」，且对未知账号也跑一次等价耗时的哈希校验，避免用文案或响应时间枚举账号。
- 关键决策 3（fail-closed）：没有 `password_hash` 的账号不能登录；用户表缺失时退回 `--user` 演示身份，但网页入口直接无法登录，而不是退化成「谁都能进」。
- 关键决策 4（登录也进审计）：成功记 `login/allow/password_ok`，失败记 `login/refuse/bad_credentials`，便于事后回溯撞库。
- 其它细节：登录单独限流（桶容量 5、每 5 秒回补 1 次）；会话只存在内存，默认 1 小时过期，重启即失效；退出登录立即吊销并清 cookie；CLI 不做登录（本机终端，身份由 `--user` 指定）。
- 验证结果：148 个用例全部通过（含前 122 个，新增 26 个）；`compileall` 无错。真实 HTTP 冒烟（7 步）：未登录提问 401 → 错误口令 401 → 正确口令 200 且下发 HttpOnly cookie → `/api/session` 返回 teacher → 带 cookie 提问时请求体写 `user: alice` 仍按 teacher 处理并命中 `示例_高密级:1` → 退出返回清 cookie → 退出后提问 401。

### Phase 15 · 桌面窗口入口（已完成）
- 目标：网页入口要起服务、记端口、开浏览器，演示和自用都嫌重。用户明确要「不用 web 的最简单界面，省掉部署」。做一个双击即开的桌面窗口，功能与网页入口对齐（登录 + 提问 + 引用），但不监听端口、不引入任何新依赖。
- 交付：`apps/desktop_app.py`（tkinter 窗口，登录页 + 问答页）、`start_desktop.bat`、`tests/test_desktop_app.py`。
- 技术选择：标准库 `tkinter 8.6`，无第三方 UI 库。理由：项目一直零新依赖，换成 PySide/Electron 等于给交付加装一整套运行时，而界面只需要登录、一个输入框和两块只读文本。
- 关键决策 1（窗口不参与授权）：身份仍由 `authenticate_user` 校验用户表口令得到，权限判定全在 `RagAssistant` 流水线里。改界面绕不过 ACL，窗口只是显示层。
- 关键决策 2（不卡窗口）：`assistant.ask` 是同步阻塞调用（最长 30 秒），放在后台线程执行，结果经 `queue.Queue` 回主线程，再用 `root.after` 轮询渲染。没有把整条流水线改成 async，与第 1.4 节的取舍一致。
- 关键决策 3（登录话术与网页一致）：口令错误与账号不存在都回「用户名或密码不正确」，不区分原因。
- 展示规则：决策用颜色区分（已回答绿 / 已拒答橙 / 降级摘录紫）；引用只在降级摘录时才带分数，避免显示误导性的 0.00；多行原文逐行缩进对齐；底部常驻知识篇数与模型可用状态。
- 验证结果：159 个用例全部通过（含前 148 个，新增 11 个）；`compileall` 无错。真机窗口冒烟（脚本驱动，无人工点击）：错误口令停留登录页且身份为空 → 正确口令进入问答页并显示「当前身份：teacher」→ 提问得到【已回答】、引用 `示例_高密级:1` → 退出登录回到登录页。
- 已知边界：窗口只做单轮问答，不显示历史、没有记忆开关；需要这些时用网页入口或命令行。

### Phase 16 · 停用词表扩充（已完成）
- 目标：分词会把「表是」「是什」「加呢」这类跨词边界的双字残片当检索词，虽然危害小，但属于可清理的噪声。
- 先做对照实验再动手：用现有 8 篇资料跑 5 个带虚词的问题，比较「现状」与「按单字停用词先切再双字」两种方案，top-3 命中与覆盖率完全一致——说明这类残片几乎不命中任何知识块，收益为零。
- 代价对比：按单字切会把「了解」「目的」「总和」「参与」拆成残片（实测 `了解` 直接消失），属于确定的召回损失。结论是放弃该方案，改为只扩充完整词表。
- 交付：`retrieval/chunker.py` 的 `COMMON_TERMS` 从 11 个词扩到 40+ 个，分四组：单字语气词、双字疑问/指代、双字连接词、英文虚词；`tests/test_retrieval.py` 新增 3 个用例（疑问词被删、复合词不被拆、英文虚词被删）。
- 关键约束（写进注释）：只收录完整词，不收录会出现在正常词中间的字；三个字以上的词（为什么、有没有）永远不会成为 token，收进来是死条目，也不收。
- 验证结果：162 个用例全部通过（含前 159 个，新增 3 个）；`compileall` 无错。分词抽查：`补考名单在哪里看呢？` 中的「哪里」被删、`是否有关于矩阵的资料？` 中的「是否/关于」被删、`怎么了解列表用法` 只删「怎么」而「了解」保持完整。

---

## 11. 需要你补充的材料

以下课程目前只在 `AI学习` 的压缩包里，没有解压到工作区。按优先级列出，我需要哪个就请解压/复制到 `e:\GodSystem\Gsys` 或告诉我路径：

| 优先级 | 课程 | 用途 |
|---|---|---|
| 高 | 301_用户权限控制 | Principal / 角色 / 权限模型，直接支撑 ACL |
| 高 | 300_工具执行安全、50_工具执行安全 | 工具白名单与高风险拦截 |
| 中 | 20_稠密向量Embedding | 替换词袋，接 bge 向量 |
| 中 | 17_ConfigReader | 统一配置读取 |
| 中 | 202_协调器 | 多 Agent 编排参考 |
| 中 | 09_LLM(路由)字节 | 意图路由 |
| 低 | 305_代码执行安全 | 沙箱策略参考（本项目暂不做代码执行） |
| 低 | 14_异步协程、18_异步线程 | 并发与超时优化 |
| 低 | 27_记忆系统 | 与 19 对照，取长补短 |

两项已确认：

1. 项目名：**AegisQA（守知）**。
2. 长期记忆：**需要跨会话持久化**，采用 sqlite，必须满足 303 的租户隔离、投毒降级、PII 脱敏、TTL 过期与墓碑软删除。

---

## 12. 风险与取舍

| 风险 | 影响 | 应对 |
|---|---|---|
| 现有课程代码 bug 较多 | 直接复用会踩坑 | 统一重写核心接口，课程代码只作参考 |
| 本地 embedding 模型较大 | 首次运行慢、占空间 | 设为可选，缺失时退化为 BM25 |
| LangGraph 版本变动 | 依赖不稳 | 核心链路不用它，多 Agent 阶段再评估 |
| 三套数据模型冲突 | 层间传参失败 | 先做 Phase 0 的 models 收敛 |
| 长期记忆持久化带来的越权与投毒风险 | 跨会话泄露 | 复合主键查询、写入脱敏、投毒降级、TTL 与墓碑 |
| 课程风格不统一（命名/前缀） | 可读性差 | 新项目统一用中文注释 + 具体命名 |

---

## 13. 术语表（中英对照）

| 英文 | 中文 | 说明 |
|---|---|---|
| RAG | 检索增强生成 | 先检索资料，再让模型基于资料回答 |
| Chunk | 知识块 | 文档切分后的最小检索单元 |
| Embedding | 向量表示 | 把文本转成数字向量 |
| BM25 | 关键词打分算法 | 按词频与稀有度排序 |
| RRF | 倒数排名融合 | 合并多路检索排名 |
| ACL | 访问控制列表 | 谁能读哪块内容 |
| Principal | 主体身份 | 租户+用户+角色+密级 |
| Prompt Injection | 提示注入 | 文档里藏指令骗模型 |
| Citation | 引用 | 答案对应的原文出处 |
| Fingerprint | 权限指纹 | 校验引用是否被篡改 |
| TTL | 存活时间 | 记忆过期时间 |
| 墓碑 | Tombstone | 软删除标记 |

---

## 14. 下一步

1. 项目名与记忆策略已确认（见第 11 节）。
2. 你按第 11 节补充高优先级课程代码（至少 301 权限控制、300/50 工具安全）。
3. 我按 Phase 0 开始搭底座，先让 302/303 的依赖跑通，再逐层往上组装。
