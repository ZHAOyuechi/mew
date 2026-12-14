# 第 1 章 · 电商智能客服纯对话设计

## 目标与范围

让开发者用 curl 观察回复逐步到达，用第二轮追问验证上下文，再把一段售后描述转成固定 JSON。用户指定 Python、FastAPI、LangChain、PromptTemplate 和 with_structured_output，应用只向直连上游发送 OpenAI Chat Completions 协议请求。

本章不调用工具，不做 Agent 循环、检索、订单查询、真实售后办理或持久化。验收只涉及 API。若后续要做聊天页面，单独按用户指定的 Vibe Coding 方式迭代。以下接口细节、默认值、分类和失败处理为实现建议。

## 方案比较与选择

| 方案 | 第二轮调用 | 代价 |
| --- | --- | --- |
| A · 服务端内存，用户已选 | 只传相同 session_id 和本轮消息 | 单进程，重启或淘汰后丢失历史 |
| B · 客户端持有 | 每次提交完整历史 | 服务无状态，调用方负责保存、回传历史和角色 |

A 让 curl 两轮验收更直观。服务仅供本地演示，默认监听回环地址，单 worker。session_id 由调用方生成，建议随机且不可猜测。它只用于隔离会话，不能替代身份认证。禁止把未鉴权的演示服务直接暴露到公网。

## 流式对话

`POST /chat/stream` 接受 JSON。两次独立请求示例：

```json
{"session_id":"demo-01","message":"我买的蓝色保温杯漏水了，订单号是 A00123。"}
```

```json
{"session_id":"demo-01","message":"刚才说的是什么商品，订单号是多少？"}
```

响应类型为 `text/event-stream`。每收到一个非空模型文本增量，立即发送一个 `token` 事件，保留空格、标点和换行，JSON 编码。不同上游的增量可能含多个分词，不缓冲整段再切字，不向用户发送推理内容或内部元数据。示意：

```text
event: token
data: {"text":"您提到的是"}

event: token
data: {"text":"蓝色保温杯，订单号 A00123。"}

event: done
data: {}
```

- session_id 限 1 至 64 位字母、数字、下划线或短横线。拒绝空白文本、缺失字段及额外字段。请求格式错误返回 HTTP 422。
- 同一 session_id 同时只处理一轮，忙时返回 HTTP 409，其他会话可并行。结束、异常和取消均释放占用。
- 模型正常完成且有有效内容时，先保存完整问答，再发一次 done。流中上游异常、空回复或已知截断发送一次 error，例如 `{"code":"upstream_error"}`，不发 done。中途断开取消生成，未完成的问答不写入历史。错误不回显密钥、原始上游错误或用户原文。

## 上下文与 Prompt

1. 用 LangChain PromptTemplate 渲染系统消息，规定中文电商客服身份，简短回应，先利用已知上下文，必要时追问缺失信息。只提供建议，不编造订单状态、商家政策或承诺退款到账，不索要密码或验证码。用户消息与系统指令分角色传递。
2. 输入预算默认 4096 个估算 token，通过 .env 调整。系统消息与当前问题必须完整保留，两者已超预算则在开流前返回 HTTP 413，不调用模型。其余空间从最新完整问答向前取连续历史，按原时间顺序送入模型。长历史另设最近 10 轮上限。
3. 使用 LangChain 的近似 token 计数，按中文场景保守设置字符与 token 比例并计入消息开销。预算只控制输入，配置时应为回复预留窗口空间。跨模型估算不等于各厂商实际计费值。
4. 内存按 session_id 分开，最多保存 100 个会话。达到容量时淘汰最久未使用的空闲会话，全部忙时拒绝新会话并返回 HTTP 503。每个会话保留的历史也按轮数和预算裁剪。

## 独立售后提取

`POST /after-sales/extract` 单次提取，不读写聊天历史。输入示例：

```json
{"description":"订单 A00123 的杯盖裂了，请给我换一个新的。"}
```

预期 HTTP 200，只有三个必填键：

```json
{"order_id":"A00123","request_type":"换货","expected_solution":"换一个新的"}
```

- 订单号用字符串，保留前导零和大小写。多单无法确定目标时返回 null。不得将手机号或快递号当作订单号。
- 诉求类型取「仅退款、退货退款、换货、补发、维修、其他」之一，未表达诉求则为 null。有多项诉求时优先明确的最终选择，无法判断主诉求则为「其他」。
- 期望方案摘取用户原文中的具体要求，缺失为 null。三个键始终保留，不推断缺失值。
- 独立 PromptTemplate 说明 JSON 字段、枚举、空值和示例，把描述当作待提取数据。LangChain with_structured_output 配合 Pydantic 校验，显式选择无工具调用的方式。请求校验与输入预算沿用对话规则。上游失败或结构不合法返回 HTTP 502，不生成伪造结果。

## 模型配置

从 .env 读取 OPENAI_BASE_URL、OPENAI_MODEL、OPENAI_API_KEY、STRUCTURED_OUTPUT_METHOD 和 INPUT_TOKEN_BUDGET。仅提交 .env.example，真实密钥不入库、不打印。使用 ChatOpenAI 直连上游，统一走 Chat Completions，重启进程加载变更。模型参数缺失应明确报错。

| 上游 | 建议的 STRUCTURED_OUTPUT_METHOD | 前提 |
| --- | --- | --- |
| GPT | json_schema | 选支持严格结构化输出的模型 |
| Claude | json_schema | 使用官方 OpenAI 兼容地址和 strict=true |
| DeepSeek | json_mode | 提示词中提供 JSON 示例 |
| Ollama | json_mode | 本地已加载支持该能力的聊天模型 |

json_schema 显式启用 strict，json_mode 由提示词和本地校验约束字段。无静默降级、无协议代理、无 function_calling。实际能力取决于所选模型。若指定技术栈存在无法解决的冲突，暂停并与用户核对。

## 验证与交付

- 可单测行为先写失败测试，覆盖请求校验、预算边界、整轮裁剪、隔离、并发、断流、错误、两种结构化请求及禁止工具调用。核验首段在模型结束前可见。
- 纯 Prompt 和标注数据用样例评估，覆盖两轮指代、越权承诺、显式换货、缺失字段、前导零、快递号干扰、改口及描述中的指令干扰。结构化字段逐项比对，客服回复用必要事实和禁止承诺等判据。
- 离线用本地模拟上游跑协议集成与 curl 演示。真实上游有配置时另跑模型评估，单独报告实际模型与结果。模拟结果不能证明真实模型理解能力。
- 交付启动、两轮 curl 和独立提取命令、测试结果、配置说明及 dev-notes/ch01.md。具体文件拆分、测试组织和依赖版本由实现者在 Context7 核验后确定。

## 资料

通过 Context7 核对 [FastAPI SSE](https://fastapi.tiangolo.com/tutorial/server-sent-events/)、[LangChain 模型及结构化输出](https://docs.langchain.com/oss/python/langchain/models)、[ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai)、[OpenAI](https://developers.openai.com/api/docs/guides/structured-outputs)、[Claude](https://platform.claude.com/docs/en/cli-sdks-libraries/libraries/openai-sdk)、[DeepSeek](https://api-docs.deepseek.com/guides/json_mode/) 与 [Ollama](https://docs.ollama.com/openai) 的用法。
