# 电商客服纯对话 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用 curl 验证流式回复、第二轮指代和三字段售后提取。

**Architecture:** 一个 FastAPI 工厂创建一个 ChatOpenAI 和一个进程内会话表。流式接口在发送响应前完成预算检查和会话占用。提取独立调用同一个模型的结构化接口。

**Tech Stack:** Python 3.12、FastAPI、Uvicorn、LangChain Core、langchain-openai、Pydantic Settings、pytest、HTTPX。

**Spec:** [已确认设计](../specs/2026-12-14-ch01-customer-service-design.md)

## Global Constraints

- 仅本地、单 worker。只用 OpenAI Chat Completions 协议，不调用工具、不引入 Agent 或数据库。
- .env 提供 OPENAI_BASE_URL、OPENAI_MODEL、OPENAI_API_KEY、STRUCTURED_OUTPUT_METHOD、INPUT_TOKEN_BUDGET。默认输入 4096 估算 token，最近 10 轮，100 个会话。
- 具体 API 经 Context7 核实，先跑失败用例再实现。纯 Prompt、数据用标注样例验证，测试结果区分模拟上游和真实模型。
- 每个任务结束立刻追记 dev-notes/ch01.md。以下命令在项目虚拟环境中运行，提交只暂存任务涉及的文件和本轮记录。

## Review Focus

1. 密钥被错误信息带出或落入版本库。任务 1 检查配置、任务 3 和 4 检查上游错误。
2. 历史裁剪留下半轮或挤掉当前问题。任务 2 钉住恰好够和只差 1 token 的边界。
3. 连接断开后会话残留忙状态或写入半条回答。任务 3 验证释放、再次请求及空白、截断。
4. 流式事件吞掉换行、忽略空格或等待结束才发出。任务 3 验证首段先于结束信号。
5. 提取误把运单号当订单号、丢前导零或被描述中的指令干扰。任务 4 加标注样例。

---

### Task 1 · 配置与模型连接

**Files:** 新建 `.gitignore`、`.env.example`、`requirements.txt`、`requirements-dev.txt`、`app/__init__.py`、`app/config.py`、`tests/test_config.py`。
**Interfaces:** `Settings()` 读取 .env，字段为上述变量的小写名，密钥用 SecretStr。`build_model(settings: Settings) -> ChatOpenAI`。

- [x] 在项目虚拟环境安装依赖，记录验证过的直接依赖版本，忽略 .env、虚拟环境和缓存。
- [x] 写配置测试，使用临时 .env 和测试密钥，隔离宿主变量。关键断言：

```python
def test_env(settings):
    assert settings.input_token_budget == 4096
    assert "test-secret" not in repr(settings)
    assert build_model(settings).model_name == "demo"
    assert build_model(settings).use_responses_api is False
```

- [x] 执行 `python -m pytest tests/test_config.py -q`，先确认缺少配置实现，随后逐项令空配置、非法模式、非正预算的测试失败。
- [x] 实现 Settings 和 build_model，模式只允许 json_mode、json_schema。配置验证异常隐藏输入值，模型地址、名称、密钥必填。给 .env.example 填写可替换的本地示例。
- [x] 原命令全部通过，`git check-ignore .env` 命中，提交 `feat: configure OpenAI-compatible chat model`。

### Task 2 · 会话和预算

**Files:** 新建 `app/history.py`、`tests/test_history.py`。
**Interfaces:** `count(messages: list[BaseMessage]) -> int`，`prepare(system: SystemMessage, user: HumanMessage, history: list[BaseMessage], budget: int) -> list[BaseMessage]`，`Sessions(budget: int, capacity: int = 100)` 提供 `with sessions.open(session_id) as history` 及 `sessions.save(session_id, user, answer)`，answer 为 AIMessage。异常为 InputTooLong、SessionBusy、AtCapacity。

- [x] 先写边界测试。为每项新增行为重复红绿循环。

```python
def test_whole_turn(system, user, pair):
    limit = count([system, *pair, user])
    assert prepare(system, user, pair, limit) == [system, *pair, user]
    assert prepare(system, user, pair, limit-1) == [system, user]
    with pytest.raises(InputTooLong):
        prepare(system, user, [], count([system, user])-1)
```

- [x] 运行 `python -m pytest tests/test_history.py -q` 观察预期失败。追加测试，断言第 11 轮后只剩最近 10 轮，两个 ID 的历史互不影响，同 ID 嵌套抛 SessionBusy，容量全忙抛 AtCapacity，闲置最久者先淘汰。
- [x] 在 history.py 用 LangChain count_tokens_approximately 估算，按最新连续整轮后缀裁剪。单事件循环中同步占用和释放，finally 清理，提交问答时同步限制保存量。
- [x] 重跑通过，提交 `feat: bound and isolate conversation history`。

### Task 3 · 客服 Prompt 与 SSE

**Files:** 新建 `app/prompts.py`、`app/main.py`、`tests/test_chat.py`、`tests/conftest.py`、`evals/chat.json`。
**Interfaces:** 使用任务 1 和 2 的接口。`chat_system() -> SystemMessage`，`create_app(settings: Settings | None = None, model: ChatOpenAI | None = None) -> FastAPI`。测试向工厂注入可控模型。

- [x] 写接口测试，第一轮蓝色保温杯 A00123，第二轮问「订单号是多少？」，核对传给模型的角色和内容。关键断言：

```python
def test_two_turns(client, model):
    for message in ("蓝色保温杯 A00123", "订单号是多少？"):
        r = client.post("/chat/stream", json={"session_id":"demo-01", "message":message})
        assert r.headers["content-type"].startswith("text/event-stream")
        assert r.text.count("event: done") == 1
    assert [m.type for m in model.calls[-1]] == ["system","human","ai","human"]
    assert model.calls[-1][1].content == "蓝色保温杯 A00123"
```

- [x] 运行 `python -m pytest tests/test_chat.py -q` 确认红灯。逐项加断言并观察失败，覆盖空白、额外字段和非法 ID 返回 422，超限 413、同会话忙 409、全忙 503。上游分段含空格与换行时逐段保留，首段到达才放行下一段。取消后能重用 ID，异常、截断、空回复只有 error 且不污染历史或泄密。
- [x] 用 PromptTemplate 渲染角色和行为约束，对照 evals/chat.json 里的两轮指代、承诺退款和索要验证码场景核对模板。任务 4 运行全套样例。
- [x] 实现工厂和路由。用请求生命周期依赖在开流前检查预算和占用。异步迭代 astream，每段正文发送 token，响应正常结束才 save 并发 done。
- [x] 重跑通过，并用标注样例逐项检查渲染出的角色、上下文提示和行为约束。提交 `feat: stream customer support turns over SSE`。

### Task 4 · 售后提取与端到端验收

**Files:** 修改 `app/main.py`、`app/prompts.py`，新建 `app/extraction.py`、`tests/test_extraction.py`、`tests/test_protocol.py`、`evals/after_sales.json`、`evals/run.py`、`tests/demo_upstream.py`、`README.md`。
**Interfaces:** 复用任务 3 工厂和任务 2 预算。`AfterSales` 三个键必填且可空，订单和方案用字符串，类型为设计稿中的六种。`build_extractor(model: ChatOpenAI, method: str)` 返回支持 ainvoke 的结构化模型。`extraction_system() -> SystemMessage`。

- [x] 写售后测试及 HTTP 协议测试，运行 `python -m pytest tests/test_extraction.py tests/test_protocol.py -q` 确认失败，检查实际发送的请求体：

```python
def test_modes(outbound, method):
    assert "tools" not in outbound and "functions" not in outbound
    fmt = outbound["response_format"]
    assert fmt["type"] == ("json_object" if method == "json_mode" else "json_schema")
    if method == "json_schema":
        assert fmt["json_schema"]["strict"] is True
```

- [x] 对每个新增行为先验证测试失败。固定三个键、缺失值 null、前导零、非法枚举及异常 502、无原始错误泄漏、422 和 413、提取不改会话。用真实 ChatOpenAI 对接测试上游，检查 /chat/completions、模型名、流式标志及无工具调用。
- [x] 在 extraction.py 实现 with_structured_output 和 Pydantic 校验，在 main.py 注册 POST /after-sales/extract。独立 PromptTemplate 写入 JSON 示例和字段规范。
- [x] 标注换货、缺失、前导零、运单干扰、改口及指令干扰。在 tests/test_protocol.py 先让评估脚本对错答失效的测试变红，再实现 `python -m evals.run` 读取两套样例并请求运行中的应用，逐项对照字段与客服回复关键事实、禁语，失败退出非零。模拟上游只用于协议与评估程序自检。
- [x] README 记录四类上游地址和模式选择、单进程限制、预算估算、两轮对话和售后提取的 PowerShell 命令、测试及评估方法。
- [x] 用 `python -m pytest -q` 验证全绿。按 README 启动单进程应用和本地测试上游，用 curl -N 验证两轮及提取；有真实配置时单独跑模型评估，缺少则记明限制。提交 `feat: extract after-sales requests and verify chat protocol`。

## 完成条件

逐任务更新记录，进行全分支 code review，修复后重新跑全套测试、样例和 curl。按 Superpowers finish 流程处理分支并单独记录。交付 README、命令、验证结果和开发记录链接。
