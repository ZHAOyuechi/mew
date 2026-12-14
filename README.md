# Mew · 电商客服

打开聊天页就能查订单、商品、物流、FAQ 和登记工单。模型通过 OpenAI 兼容 Chat Completions 选工具，每轮最多执行一次，再用结果流式作答。前三种查询是按会话和对象稳定生成的演示数据。FAQ 和工单使用 Docker MySQL，工单不会提交到真实客服系统。

## 启动

需要 Python 3.12、运行中的 Docker Desktop 和支持流式工具调用的模型。下列命令在仓库根目录的 PowerShell 7 执行。

```powershell
if (-not (Test-Path .venv)) { py -3.12 -m venv .venv }
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

在本机 `.env` 中填写模型地址、模型名、API 密钥和结构化输出模式。数据库默认使用 mew、mew_app 和 13306。为 MYSQL_PASSWORD、MYSQL_ROOT_PASSWORD、SESSION_SECRET 分别生成不同的随机值，签名密钥至少 32 字符。可在 Python 中用 `secrets.token_hex(32)` 各生成一次。不要上传这些值或每次启动时重新生成。

| 上游与官方说明 | OPENAI_BASE_URL | STRUCTURED_OUTPUT_METHOD | 选择条件 |
| --- | --- | --- | --- |
| [OpenAI GPT](https://developers.openai.com/api/docs/guides/structured-outputs) | `https://api.openai.com/v1` | `json_schema` | 选支持严格结构化输出的聊天模型 |
| [Claude](https://platform.claude.com/docs/en/cli-sdks-libraries/libraries/openai-sdk) | `https://api.anthropic.com/v1` | `json_schema` | 兼容接口要求严格模式 |
| [DeepSeek](https://api-docs.deepseek.com/guides/json_mode/) | `https://api.deepseek.com` | `json_mode` | 可按模型设置 `CHAT_THINKING=disabled`，切换上游时移除此项 |
| [Ollama](https://docs.ollama.com/api/openai-compatibility) | `http://127.0.0.1:11434/v1` | `json_mode` | 本机已安装支持 JSON 的聊天模型，无鉴权时填非空占位密钥 |

地址不含 `/chat/completions`。模型须同时支持工具分片和所选的提取模式。独立售后提取用 with_structured_output，json_schema 使用严格模式，json_mode 返回 JSON 对象后本地再校验。上表是配置参考，具体兼容性以选定模型为准。

```powershell
docker compose up -d --wait mysql
.venv/Scripts/python.exe -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8002
```

访问 [本机聊天页](http://127.0.0.1:8002/)，按下列顺序试用。每个气泡显示调用名称和状态。真实模型会接收问题、保留的历史和必要工具结果，可能产生费用，请使用模拟资料。

| 提问 | 预期轨迹和结果 |
| --- | --- |
| 订单 1001 的物流到哪了 | query_logistics 成功，回复与演示物流节点相符 |
| 刚才的订单号是多少 | 能说出 1001，刷新或服务重启后也能继续 |
| 退货政策是什么 | query_faq 成功，签收后7天内，未使用、包装配件齐全，定制商品除外 |
| 邮费是多少 | query_faq 未命中，答复说明未查到 |
| 运费是多少 | query_faq 命中普通配送 8 元，实付满 99 元免运费 |
| 帮我给破损的杯盖建售后工单 | create_ticket 成功，返回本地待处理工单号 |

「邮费」是刻意保留的漏召回基线。数据库只有含「运费」的问句。只查 faq.question 的 LIKE 字面子串，若模型给出原问之外的词，服务端会用完整原问查询。实际查询词和 matches 都在工具结果中。没有向量检索、同义词词典或 Agent Loop。

## curl 和续聊

在另一个 PowerShell 7 终端执行。第一条命令显示 SSE 帧并在变量里保存续聊凭据。切勿将包含凭据的终端记录分享给他人。

```powershell
$api = 'http://127.0.0.1:8002'
curl.exe -sSN --json '{"message":"订单 1001 的物流到哪了"}' "$api/chat/stream" | Tee-Object -Variable frames
$sid = (($frames | Where-Object { $_ -like 'data:*session_id*' } | Select-Object -First 1).Substring(6) | ConvertFrom-Json).session_id
$body = @{session_id=$sid; message='刚才的订单号是多少？'} | ConvertTo-Json -Compress
curl.exe -sSN --json $body "$api/chat/stream"
curl.exe -sS --json (@{session_id=$sid} | ConvertTo-Json -Compress) "$api/chat/history"
curl.exe -sS --json '{"description":"订单 A00123 的杯盖裂了，请给我换一个新的。"}' "$api/after-sales/extract"
```

- 首次请求省略 session_id，首帧为 session。继续同一会话只传回签发的值和 message。工具帧 tool 从 running 变成 success、empty 或 error，正文为 token，完整保存后发 done。流内失败发 error。多个工具申请会整体拒绝。
- session_id 是持有即授权的签名凭据。当前标签页通过 sessionStorage 保存，匿名 Cookie 只关联新会话。关闭标签页无账号级找回。密钥变更将使旧凭据失效。不要将凭据放到 URL 或日志。
- 伪造或失效的凭据返回 403，并发或结束的会话返回 409，超预算返回 413，开流前存储不可用返回 503。已结束会话可读。模型输入最多保留最近 10 个完整轮次，并按 INPUT_TOKEN_BUDGET 裁剪。默认 4096，工具定义和回灌分别计入估算。断流后不回放残轮，已提交的工单仍保留。
- 服务仅用于本机单 worker。MySQL 首次启动空卷时执行 [DDL](db/init/01-schema.sql) 与 [种子](db/init/02-seed.sql)。已有卷不会重灌数据或重设密码。停止服务可用 Ctrl+C 和 `docker compose --profile test stop`，保留数据卷。

## 测试与评估

```powershell
.venv/Scripts/python.exe -m pytest -q
docker compose --profile test up -d --wait mysql-test
$env:MEW_TEST_MYSQL = '1'
.venv/Scripts/python.exe -m pytest -q
Remove-Item Env:MEW_TEST_MYSQL
$env:EVAL_BASE_URL = 'http://127.0.0.1:8002'
.venv/Scripts/python.exe -m evals.run
```

不设置 MEW_TEST_MYSQL 时跳过真实库集成测试。启用后只访问独立卷 mew_test（13307）。评估命令需要正在运行的真实服务，会产生模拟对话和一条本地工单。它检查标注关键词、禁用语和工具轨迹，随机物流节点、金额和工单号还需与流水核对。用 [开发记录](dev-notes/ch02.md) 查看本章实测。

上一章的 `tests.demo_upstream` 仍可配合 `tests.demo_upstream:offline` 演示固定答复与提取，不支持本章工具验收。
