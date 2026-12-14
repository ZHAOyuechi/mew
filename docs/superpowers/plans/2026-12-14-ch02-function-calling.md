# 第 2 章 · 聊天内单轮工具调用 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在现有客服 SSE 对话中完成模型选工具、一次执行、结果回灌和重启续聊，保留「邮费」漏召回基线。

**Architecture:** FastAPI 负责校验、开流和错误映射。短事务仓储写 MySQL，会话服务验签并按整轮恢复记录。工具执行器限定注册表、校验与重试，对话服务只允许首个模型请求携带工具。

**Tech Stack:** Python 3.12、FastAPI 0.168.0、SQLAlchemy asyncio、aiomysql、Docker MySQL 8.0、langchain-core 1.9.4、langchain-openai 1.8.9、Pydantic 2.14.4。

**Spec:** [已批准设计及用户原始 DDL](../specs/2026-12-14-ch02-function-calling-design.md)

## Global Constraints

- 单机单 worker，OpenAI 兼容直连。原样建 conversations、messages、faq、tickets，不增加业务表、Agent Loop、向量检索或 RAG。售后提取独立。
- 当前轮最多执行一个工具。每次尝试默认 5 秒，暂时性失败最多重试 1 次。签名凭据仅在请求体和 session 帧传递。最近 10 轮和配置的估算输入预算同时生效。
- 优先 Context7，额度不足时查官方文档或源码，再核对安装版本。禁止输出密钥或写入 Git。测试命令均在项目 .venv 内执行。测试数据隔离，禁止清空开发库。
- 后端按红绿重构执行。纯 Prompt、数据按标注样例评测。每个阶段即时追记 dev-notes/ch02.md。页面按用户要求直接 Vibe Coding，独立于以下后端计划、测试和评审。

## Review Focus

- SQL 通配符 % 和 _ 只能匹配字面字符，「邮费」不能扩写命中「运费」。
- 工单提交后连接中断，重试必须只留下一个工单和一个相同 ID 的工具结果。
- 凭据被篡改、会话不存在或身份不符时拒绝读取和续聊，不自动另开会话。
- 流中断或历史预算不足时丢弃残轮，不能孤立回放工具消息。
- 分片参数、无效 JSON 或多项申请不能提前触发副作用，不能泄露原始参数或推理。

---

### Task 1: MySQL 与短事务仓储

**Files:**
- Create: `compose.yaml`, `db/init/01-schema.sql`, `db/init/02-seed.sql`, `app/db.py`, `app/repository.py`, `tests/test_mysql.py`
- Modify: `requirements.txt`, `.env.example`, `app/config.py`
- Test: `tests/test_mysql.py`

**Interfaces:**
- Consumes: 现有 Settings。新增独立 DatabaseSettings，读 MYSQL_DATABASE、MYSQL_USER、MYSQL_PASSWORD、MYSQL_PORT，应用连接 127.0.0.1。签名密钥 SESSION_SECRET 由会话层读取。
- Produces: `app.db` 提供四个映射 Conversation、Message、Faq、Ticket。`app.repository.Repository(settings: DatabaseSettings)` 的异步方法为 `create(user_id: str) -> int`、`get(cid: int) -> Conversation | None`、`messages(cid: int) -> list[Message]`、`append(cid: int, role: str, content: str | None, *, tool_calls: list[dict] | None = None, tool_call_id: str | None = None) -> None`、`faq(keyword: str) -> list[dict]`、`ticket(cid: int, call_id: str, number: str, description: str, ticket_type: str, result: str) -> None`、`close() -> None`。

- [x] **Step 1: 编写独立 MySQL 集成断言**

```python
# test_seed_and_like / test_ticket_replay_and_rollback
assert "7天" in (await repo.faq("退货政策"))[0]["answer"]
assert len(await repo.faq("运费")) == 1
assert not any([await repo.faq(k) for k in ("邮费", "%", "_")])
assert (await repo.get(cid)).status == "已转人工"
assert [m.tool_call_id for m in await repo.messages(cid) if m.role == "tool"] == [call_id]
```

- [x] **Step 2: 验红** 运行 `python -m pytest tests/test_mysql.py -q` 确认仓储缺失。仅显式 MEW_TEST_MYSQL=1 时连固定测试库 mew_test，端口 13307。
- [x] **Step 3: 配置依赖与 Compose** 固定 SQLAlchemy[asyncio]、aiomysql 和 PyMySQL[rsa] 已核实版本。开发服务 mysql 使用 13306 和 mew，测试服务 mysql-test 使用独立 profile test、卷与端口。限制回环地址，TCP 健康检查，只传数据库环境变量。
- [x] **Step 4: 录入数据** 从设计附录复制四条 DDL，空卷初始化。写入「退货政策是什么？」和「运费是多少？」及一条已有会话与关联的完整消息、工单，核对标注样例。执行 `docker compose --profile test up -d --wait`。
- [x] **Step 5: 实现仓储** 每次操作使用独立短事务，按消息 id 排序。FAQ 仅查 question，参数化转义 LIKE 并限 3 条。建单事务锁定会话，校验已存在的同号工单，原子写工单、会话状态和工具结果。
- [x] **Step 6: 验绿** 启用 MEW_TEST_MYSQL 后重跑 Step 2，验证重试、回滚、外键、四表和两次启动种子数量不变，原套件保持通过。
- [x] **Step 7: 提交** `git commit -m "feat: persist support activity with isolated Docker MySQL stores"`

### Task 2: 五个工具与执行保护

**Files:**
- Create: `app/tools.py`, `tests/test_tools.py`
- Test: `tests/test_tools.py`, `tests/test_mysql.py`

**Interfaces:**
- Consumes: Task 1 的 Repository、FAQ 返回 question、answer、category，ticket 负责写入成功结果。
- Produces: `Toolbox(repo: Repository, cid: int, question: str)`。属性 `tools: list[BaseTool]` 供绑定，`async execute(name: str, args: dict, call_id: str) -> dict` 负责持久化一次结果。结果含 status 和 data，错误返回安全 code，FAQ data 含 keyword 和 matches。

- [x] **Step 1: 编写执行器测试**

```python
# test_registry_and_strict_args / test_original_keyword / test_retry_same_ticket
assert {t.name for t in box.tools} == {"query_order", "query_logistics", "query_product", "query_faq", "create_ticket"}
assert result["status"] == "empty" and result["data"]["matches"] == []
assert len(attempts) == 2 and attempts[0] == attempts[1]
assert len(saved_results) == 1
```

- [x] **Step 2: 验红** `python -m pytest tests/test_tools.py -q` 报缺少 Toolbox。
- [x] **Step 3: 实现注册与参数** 用 @tool、严格 Schema、禁止额外字段和空白，订单及物流接 order_id，商品接 product，FAQ 接 keyword，工单接 description、ticket_type 枚举售后/投诉/咨询。敏感上下文经闭包注入。模拟结果显式标记并按会话和实体稳定随机。改写关键词回退完整原问执行查询。
- [x] **Step 4: 实现执行保护** 单次 5 秒，暂时性异常至多重试 1 次，工单号在尝试前固定，提交不确定时先核实。未知工具、非法参数、未命中不重试。除建单成功外通过 append 写 tool 行。取消继续传播。
- [x] **Step 5: 验绿** 重跑 Step 2 和 MySQL 用例，核对模拟稳定性、原文关键词、超时、永久失败、异常脱敏和同工单重试。
- [x] **Step 6: 提交** `git commit -m "feat: register five strict support tools with bounded execution"`

### Task 3: 签名续聊与完整轮次恢复

**Files:**
- Create: `app/conversations.py`, `tests/test_conversations.py`
- Modify: `app/history.py`, `tests/test_history.py`
- Test: `tests/test_conversations.py`, `tests/test_history.py`

**Interfaces:**
- Consumes: Task 1 的 Repository 和 Message，Task 2 的 JSON 结果。
- Produces: `Conversations(repo: Repository, secret: str)` 的 `open(session_id: str | None, visitor: str | None)` 返回异步上下文管理器，产出含 cid、session_id、visitor、history 的 Turn。异步 `history(session_id: str) -> dict` 返回 `{"turns":[{"question":"…","answer":"…","tool":{"name":"query_faq","status":"success"}}],"closed":false}`，无工具时 tool 为 null。异常 InvalidSession、ClosedSession、SessionBusy。沿用 `prepare(system, user, history, budget) -> list[BaseMessage]`，预算已扣本次额外开销。

- [x] **Step 1: 编写会话、历史测试**

```python
# test_resume_after_restart / test_ownership / test_trim_whole_call
assert recovered.cid == original.cid
assert [m.type for m in recovered.history] == ["human", "ai", "tool", "ai"]
assert prepare(system, user, recovered.history, limit - 1) == [system, user]
assert "tool_call_id" not in json.dumps(display)
with pytest.raises(InvalidSession):
    await conversations.history(tampered)
```

- [x] **Step 2: 验红** `python -m pytest tests/test_conversations.py tests/test_history.py -q` 缺少 Conversations。
- [x] **Step 3: 实现验签及并发保护** 版本、会话 ID 和随机访客身份用 HMAC-SHA256 绑定，恒时比较并核对归属。Cookie 只用于新会话复用匿名身份。已结束仍可查历史，禁止写入。同一 cid 并发拒绝，取消后释放。
- [x] **Step 4: 恢复历史** 按 user 划分轮次，校验请求与工具结果 ID 匹配，将完整两行或四行还原为 LangChain 消息。展示层剔除参数、原始结果。模型只取预算内容纳的最新连续 10 轮。暂保留旧入口必需代码至下一任务。
- [x] **Step 5: 验绿** 重跑 Step 2，覆盖跨实例、篡改、缺失、不同访客、结束、并发、断流、裁剪，保持原测试通过。
- [x] **Step 6: 提交** `git commit -m "feat: sign sessions and replay complete chat turns"`

### Task 4: 现有 SSE 聊天串联、评估与运行说明

**Files:**
- Create: `app/chat.py`, `tests/test_tool_chat.py`, `evals/tools.json`
- Modify: `app/main.py`, `app/config.py`, `app/prompts.py`, `app/history.py`, `tests/conftest.py`, `tests/test_history.py`, `tests/test_chat.py`, `tests/test_protocol.py`, `tests/test_mysql.py`, `evals/run.py`, `README.md`
- Test: `tests/test_tool_chat.py`, `tests/test_protocol.py`, `tests/test_chat.py`, `tests/test_mysql.py`

**Interfaces:**
- Consumes: 前述 Repository、Toolbox、Conversations、prepare。
- Produces: `create_app(settings=None, model=None, repo=None) -> FastAPI`，`POST /chat/stream` 收 message 和可选 session_id，`POST /chat/history` 收 session_id。内部 `stream_turn(model, repo, turn, question, budget)` 异步产出 (event, data) 元组。售后接口保持原协议。

- [x] **Step 1: 编写流与协议测试** 使用可注入仓储和分片模型，保留旧的断流、预算、隔离和真实协议测试，淘汰仅针对内存淘汰策略的断言。

```python
# test_single_call_stream / test_multi_and_invalid / test_direct_and_extract
assert events[:3] == ["session", "tool", "tool"] and events[-1] == "done"
assert statuses == ["running", "success"]
assert [m.role for m in rows] == ["user", "assistant", "tool", "assistant"]
assert len(requests[0]["tools"]) == 5 and "tools" not in requests[1]
assert rows[1].tool_calls[0]["id"] == rows[2].tool_call_id
assert rejected_side_effects == []
```

- [x] **Step 2: 验红** `python -m pytest tests/test_tool_chat.py tests/test_protocol.py tests/test_chat.py -q` 原入口不接受新会话协议。
- [x] **Step 3: 接入会话** 组装数据库和稳定签名密钥，服务关闭释放连接。首轮签发 HttpOnly Cookie 和 session 帧，拒绝无效凭据 403、冲突和已结束 409、超预算 413、存储故障 503。移除内存会话。按工具说明与结果预留预算，回灌时按实际申请和结果重算。
- [x] **Step 4: 接入模型** 首次 bind_tools，流式合并申请，严格验证完整原始 JSON 和调用数，多项整批拒绝并提醒一次问一个问题。按原 Chat Completions 结构存申请。发 running，执行并回灌 ToolMessage，再发起一次无工具请求。直答或终答即时转发非空正文增量，完整 stop 并落库后才 done，其余脱敏 error。验证二次调用、异常和断流。
- [x] **Step 5: 验绿** 启用 MEW_TEST_MYSQL 后运行 `python -m pytest -q`，验证跨应用实例的真实 SQL 流水和独立提取。另跑不连库单测。
- [x] **Step 6: 评估提示词和交付说明** 标注物流、订单、商品、明确建单、FAQ 命中和漏召回。更新评估读取签名和轨迹。用 `python -m evals.run` 验证旧样例与新轨迹，逐项核对数据库事实。README 给出本地配置、启动、签名续聊、历史、curl、测试与限制。
- [x] **Step 7: 提交** `git commit -m "feat: stream a single model-selected tool round through support chat"`

---

后端全分支独立评审后，直接改现有聊天页，浏览器验证首问、徽章、续聊、刷新、重启及新对话。记录两种费用问法的实际检索词、行数、回答，完成验证后走分支收尾。
