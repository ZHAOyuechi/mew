# 第 1 章 · 电商客服纯对话

在浏览器里与小喵连续对话，或用 PowerShell 查看逐段返回的中文回复和独立的售后提取结果。应用使用 FastAPI 和 LangChain，直连 OpenAI Chat Completions 兼容上游。它只提供建议，不调用工具、查询订单或办理售后。

## 安装

在仓库根目录使用 Python 3.12 和支持 `--json` 的 curl.exe。

```powershell
py -3.12 -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
.venv/Scripts/python.exe -m pytest -q
```

## 启动方式任选一种

**离线演示**不需要密钥。分别在两个终端运行下列命令，保留两个进程。模拟上游按标注回放固定答案，只支持示例请求。离线应用显式指定本机地址并跳过读取 `.env`。

```powershell
# 终端 1
.venv/Scripts/python.exe -m uvicorn tests.demo_upstream:upstream --host 127.0.0.1 --port 18001
```

```powershell
# 终端 2
.venv/Scripts/python.exe -m uvicorn tests.demo_upstream:offline --factory --host 127.0.0.1 --port 18000
```

**真实模型**会把请求内容交给所选上游，可能产生费用。仅在尚无 `.env` 时从模板创建，填写 `OPENAI_MODEL`、`OPENAI_API_KEY` 以及下表两项。不要提交密钥。进程环境变量优先于文件，修改配置后重启。

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

| 上游与官方说明 | OPENAI_BASE_URL | STRUCTURED_OUTPUT_METHOD | 选择条件 |
| --- | --- | --- | --- |
| [OpenAI GPT](https://developers.openai.com/api/docs/guides/structured-outputs) | `https://api.openai.com/v1` | `json_schema` | 选支持严格结构化输出的聊天模型 |
| [Claude](https://platform.claude.com/docs/en/cli-sdks-libraries/libraries/openai-sdk) | `https://api.anthropic.com/v1` | `json_schema` | 兼容接口要求严格模式 |
| [DeepSeek](https://api-docs.deepseek.com/guides/json_mode/) | `https://api.deepseek.com` | `json_mode` | 可按模型设置 `CHAT_THINKING=disabled`，切换上游时移除此项 |
| [Ollama](https://docs.ollama.com/api/openai-compatibility) | `http://127.0.0.1:11434/v1` | `json_mode` | 本机已安装支持 JSON 的聊天模型，无鉴权时填非空占位密钥 |

地址不含 `/chat/completions`。提取使用 `with_structured_output`。应用为 `json_schema` 启用 `strict=true`，为 `json_mode` 发送 `json_object`，两者均检查原始 JSON 和 Pydantic 类型。若模式不兼容，选用上游支持的模型和模式后重启。应用不会自动切换到工具调用。

```powershell
.venv/Scripts/python.exe -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

仅限本机单 worker。任一终端可用 Ctrl+C 停止服务。会话按 `session_id` 在内存中隔离，重启清空。最多 100 个会话，满时淘汰最久未使用的空闲会话。建议使用随机 ID，服务没有身份认证，请勿暴露到公网。

## 在浏览器里聊天

启动真实模型服务后，打开 [小喵客服](http://127.0.0.1:8000/)。页面和接口共用同一个服务。离线回放的入口为 [本地演示](http://127.0.0.1:18000/)，仅按预设样例回答。

输入「我的紫色咖啡杯裂了，订单号 M20261214，怎么办？」，按 Enter 发送，观察客服气泡逐字显示。继续问「刚才说的是什么商品，订单号是多少？」。Shift + Enter 可以换行。浏览器开启减少动态效果时，页面直接显示收到的文本增量。

「新对话」会启用新的会话 ID。「历史对话」可以切回当前页面中聊过的会话。刷新或关闭页面会清空浏览器里的记录，服务端仍按上文的内存规则保留历史。请勿输入密码、验证码等敏感信息。

## 运行三次请求

在新的 PowerShell 终端选择已启动的应用地址。真实模型请把端口改为 8000。

```powershell
$api = 'http://127.0.0.1:18000'
$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

'{"session_id":"demo-01","message":"我买的蓝色保温杯漏水了，订单号是 A00123。"}' | curl.exe --noproxy '*' -sS -N "$api/chat/stream" --json '@-'

'{"session_id":"demo-01","message":"刚才说的是什么商品，订单号是多少？"}' | curl.exe --noproxy '*' -sS -N "$api/chat/stream" --json '@-'

'{"description":"订单 A00123 的杯盖裂了，请给我换一个新的。"}' | curl.exe --noproxy '*' -sS "$api/after-sales/extract" --json '@-'
```

前两次请求使用同一个 ID。SSE 的每个 `token` 事件携带一个文本增量，可能包含多个字。第二轮应复述蓝色保温杯和 A00123。正常结束收到 `done`，流中上游失败收到 `error`。未完成的问答不保存。

最后一次请求独立于聊天。三个键始终保留，缺失值为 `null`。订单号使用字符串，诉求类型可取仅退款、退货退款、换货、补发、维修或其他。预期结果如下。

```json
{"order_id":"A00123","request_type":"换货","expected_solution":"换一个新的"}
```

`INPUT_TOKEN_BUDGET` 默认 4096。按每个字符约一个 token 加消息开销估算输入，需为模型回复预留空间。先保留完整系统提示和当前消息，再从最近 10 轮中取放得下的连续完整问答。估算值与实际计费可能不同。

| HTTP 状态 | 含义 |
| --- | --- |
| 422 | 字段缺失、多余、内容为空或格式错误。会话 ID 限 1 至 64 个英文字母、数字、下划线或短横线 |
| 413 | 系统提示和本次输入已超预算 |
| 409 / 503 | 同一会话正在回复，或会话容量已满且全部繁忙 |
| 502 | 提取上游失败、输出不完整或不符合结构 |

## 跑标注样例

在运行 curl 的终端执行。请分别记录模拟上游和真实模型的结果。

```powershell
$env:EVAL_BASE_URL = $api
.venv/Scripts/python.exe -m evals.run
$LASTEXITCODE
```

评估程序向运行中的应用发请求，按 [聊天标注](evals/chat.json) 检查末轮必要事实和禁语，按 [售后标注](evals/after_sales.json) 逐字段精确比对。失败返回非零退出码，输出样例 ID 和不符项。禁语匹配只做简单否定句排除，语义仍需结合标注中的 `criteria` 人工复核。离线通过只证明协议和评估流程可运行，真实模型可能随请求产生不同结果。
