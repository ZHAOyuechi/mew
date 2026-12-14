# 第 2 章 · 让客服在对话中查数据

本稿记录设计决策和拟议接口。用户已选择重启可续聊的方案 B。Context7 配额恢复后才核验库接口、制定实现计划和动手开发，本文没有将未验证的上游行为当成实测结果。

## 目标与边界

顾客仍在原来的聊天页提问。后端通过 Function Calling 让模型在不查数据和五个业务工具之间选择，最多执行一个工具，用结果回答。可重启续聊，可在 MySQL 中按会话追溯调用申请、工具返回、客服回复和人工工单。

技术约束为 Python、FastAPI、SQLAlchemy、Docker MySQL、LangChain @tool 及现有 OpenAI 兼容直连配置。不引入第二套数据库、Agent Loop、向量检索或 RAG。单机单 worker 演示，无真实电商、物流、用户登录或人工处理系统。独立的售后字段提取接口不挂工具。聊天页只约定接口和验收行为，视觉与交互直接用 Vibe Coding 实现，不进入后端 TDD、设计讨论或代码评审。

## 方案比较

| 方案 | 收益 | 代价 |
| --- | --- | --- |
| A · 原 session_id 加进程内映射 | 客户端协议无需修改 | 服务重启丢失映射，旧对话不能继续 |
| B · 服务端签发可校验标识，用户已选 | 重启后复用标识即可从数据库取回上下文，无需修改 DDL | 需要稳定的本地签名密钥，并升级页面和 curl |

B 把浏览器持有的会话凭据与表中数字主键分开。下面的接口、超时和异常细节为实现建议。

## 数据和分层

- 以用户 2026-12-14 提供的四条 CREATE TABLE 为建表依据，不改字段、枚举、默认值、索引、外键、InnoDB 或 utf8mb4。依次创建 conversations、messages、faq、tickets。商品、订单、物流不建表。
- Docker Compose 只启动 MySQL，使用专用数据库、命名卷、回环端口和健康检查。首次空卷建表和写入固定示例。再次启动不删库、不重复灌数。提供独立测试库的初始化与运行说明，不清空开发数据。数据库与签名凭据只放本机配置。
- 种子包括退货政策和含「运费」的 FAQ，及关联的示例会话、消息流水、工单。FAQ 问题文本中不放「邮费」。提供样例事实供核对。使用 SQLAlchemy 映射表，一次短事务执行一组关联写入。模型生成和浏览器慢速接收期间不占用数据库事务。
- FastAPI 层只负责请求校验、依赖组装、错误映射与 SSE。会话服务负责验签与历史恢复，对话服务负责选择、执行、回灌和消息保存；工具模块负责业务与注册，数据访问层负责四张表。签名密钥在多次启动间保持一致。未配置或数据库不可用明确报错，不回退为内存演示。

## 会话与恢复

1. 首轮 `POST /chat/stream` 只传 `{"message":"订单 1001 的物流到哪了"}`。服务端为当前浏览器签发匿名访客 Cookie，将其中的随机用户标识写入 conversations.user_id，创建会话，返回首个 SSE 事件 `session`，数据为 `{"session_id":"<签名标识>"}`。同一浏览器新开对话复用匿名身份，各会话各自签发凭据。不把真实姓名、订单号当用户 ID。
2. 后续请求传 `{"session_id":"<首轮签发值>","message":"现在在哪个城市？"}`。将带版本的会话 ID 与匿名身份绑定，用稳定的服务端密钥做 HMAC 签名；验签后校验会话归属。拒绝未签名、伪造或不存在的会话，不自动另开会话。将凭据视作持有即授权，仅放在请求体或授权头，不能写日志或 URL。此机制仅限本地演示。
3. 客户端保留当前标签页签发的标识，服务重启后可继续追问。新对话不传旧标识。页面刷新时从 sessionStorage 取回当前标识，通过 `POST /chat/history` 携带 `session_id` 读取展示用历史，只返回用户问题、完整回答和工具名与状态，不返回原始工具参数和结果。关闭标签页后不提供账号级找回。curl 验收保留首帧签名标识即可，匿名访客 Cookie 用于新会话关联，不额外作为续聊必需凭据。
4. 按 messages.id 还原顺序，继续按最近 10 轮和配置的估算输入预算裁剪。按整轮保留用户、调用申请、工具结果和最终答复的关联。断流残留记录留作排查，不作为已完成回复送入下轮。预留工具说明和结果的预算，系统消息和当前问题超限时开流前返回 413。同会话并发返回 409，不同会话互不阻塞。
5. 无工具时正常写 user、assistant。调用时正常写 user、assistant（原协议 tool_calls）、tool（与申请相同的 tool_call_id）、assistant（最终正文）。工具参数和结果均为可审计数据。只保存可展示的完整终答，成功落库后才发送 done。中断时保留已完成的真实操作，不把半截回答记为完成。工单和对应工具结果在同一事务提交，避免已建单却查不到调用结果。
6. 会话初始「进行中」，成功建单后「已转人工」，本章不接人工工作台，不自动结束会话。对已转人工会话的追问仍可查数据，不能假装人工已处理。已结束会话只读，提示新开会话。落库的用户提问用于划分轮次，按下一条 user 或流水末尾判定轮次边界。

## 单轮工具链

- 初次模型请求绑定五个工具，允许直接回答。由模型选择名称和参数，服务端不通过问句关键字代替模型路由。纯对话直接流式传递首个请求的答案；工具请求不把调用参数作为回答发出。上游不支持禁用并行调用时仍在后端校验数量，收到多个调用整体拒绝并明确提示用户一次问一个问题，不执行副作用。
- 只执行注册表中的工具，参数按严格 Schema 校验，拒绝未知工具、额外字段及空标识。会话 ID、数据库对象、工单号由服务端提供，不能由模型指定。每次尝试默认 5 秒，暂时性失败最多重试 1 次；校验、业务未命中和未知工具不重试。工单在一次申请内固定同一个工单号，重试时核对已落库的结果，避免重复建单。
- 工具执行前发送 `event: tool`，示例数据 `{"name":"query_logistics","status":"running"}`。结束时发送相同名称与 `success`、`empty` 或 `error`。只暴露工具轨迹，不公开内部参数、凭据或异常堆栈。浏览器同一气泡内更新同一个徽章，保留最终状态。
- 将工具申请和对应结果交回模型，收敛请求不再绑定工具，禁止再次执行。结果缺失或出错时说明情况，不编造事实，不自动转人工。正文使用现有 `token` 事件发送非空文本增量，最终 `done` 或 `error`，不在服务端拼完整段再切字。推理文本不下发。工具链以一次用户输入为界，后续用户追问可重新选择。

| 名称 | 模型参数 | 行为 |
| --- | --- | --- |
| query_order | order_id | 在工具内随机生成订单状态、金额等演示信息 |
| query_product | product | 按名称或编号随机生成商品价格、库存等演示信息 |
| query_logistics | order_id | 直接按订单号随机生成物流节点、运单号、进度，一次即可回答 |
| query_faq | keyword | 对 faq.question 做参数化 SQL LIKE 字面子串匹配，转义通配符，限制条数 |
| create_ticket | description、ticket_type | 用户明确要求人工或建单时创建，类型限售后、投诉、咨询，状态待处理，会话更新为已转人工，返回工单号 |

模拟查询明确提示演示数据。同一会话内同一对象的重复查询保持一致，例如用会话与实体标识派生可复现随机种子。工具描述约束 FAQ 只提取用户原文关键词，不扩写同义词。服务端校验该关键词来自原文，若模型改写则回到用户原文做字面查询，保留真实查询记录。未命中不回答具体价格、政策，不做兜底语义检索。

### 示例轨迹

以「订单 1001 的物流到哪了」为例，以下城市和状态仅为示例，最终措辞应以该次工具返回为准。

| 顺序 | 顾客侧可观察的事件 | 数据库记录 |
| --- | --- | --- |
| 1 | 新聊天先收到 session | 创建会话，写入 user 提问 |
| 2 | tool · query_logistics · running | 写入 assistant 调用申请及参数，保留调用 ID |
| 3 | tool · query_logistics · success | 写入 tool 结果，使用同一个调用 ID，例如「杭州转运中心，运输中」 |
| 4 | token · 「演示物流显示」…「杭州转运中心」 | 收到完整终答才写入 assistant 正文 |
| 5 | done | 本轮结束，可按该标识续聊 |

FAQ 样例用「退货政策是什么？」与「运费是多少？」两条不同问题。原词「运费」应能命中，近义词「邮费」应查不到。后者是正常查询的 empty 状态，不记为超时或系统错误。即使模型第一轮改写了关键词，也不能声称已经检索到了邮费政策。

## 验收与记录

- 使用真实模型和 Docker MySQL，在现有聊天页输入「订单 1001 的物流到哪了」。看到 query_logistics 徽章和逐字回答，核对数据库状态、调用 ID 和最终事实吻合；「退货政策是什么」由 query_faq 命中 FAQ 并按政策作答。
- 问「邮费是多少」时仍需模型选中 query_faq，核对 SQL 真正执行且返回零条。对照询问「运费是多少」应命中。记录原始关键词、实际查询词、结果条数和回复，将该漏召回作为第 3 章基线。不能通过硬编码空结果或禁止模型调用来达标。
- 验证五个工具、无工具直答、失败回灌、并行申请、超时重试、工单去重、验签、跨会话隔离、重启恢复、断流、历史裁剪，以及原有独立提取。单元测试隔离外部依赖，关系库集成使用真实 MySQL。
- 后端可测试代码先红后绿，纯提示词和种子用标注样例验证。各阶段追记 dev-notes/ch02.md，交付 Docker 启动、应用启动、浏览器与 curl 演示、测试及限制。具体文件名、驱动和依赖版本在资料核验后由实施者确定。

## 附录 · 用户提供的建表原文

以下 DDL 是本章数据库结构的依据。此处仅存档，尚未执行。

```sql
-- =============================================================
-- ch02 · Function Calling 工具链 · 建表 DDL
-- 本章新建:faq / conversations / messages / tickets 四张表
-- 商品、订单、物流走工具内 mock,不建表
-- 全库统一 ENGINE=InnoDB、CHARSET=utf8mb4
-- 建表顺序:先 conversations,再依赖它的 messages / tickets
-- =============================================================

-- 会话壳:一通对话的统一身份,messages / tickets 都引用它
CREATE TABLE conversations (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '会话主键',
  user_id     VARCHAR(64)     NOT NULL                COMMENT '用户标识',
  status      ENUM('进行中','已转人工','已结束') NOT NULL DEFAULT '进行中' COMMENT '处理状态',
  created_at  DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '开启时间',
  updated_at  DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (id),
  KEY idx_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='客服会话';

-- 消息流水:一通会话底下挂 N 条,role 对齐 Chat Completions 协议
CREATE TABLE messages (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '消息主键',
  conversation_id BIGINT UNSIGNED NOT NULL                COMMENT '所属会话',
  role            ENUM('user','assistant','tool') NOT NULL COMMENT '角色:用户/助手/工具结果',
  content         TEXT            NULL                     COMMENT '消息正文,assistant 纯工具调用时可为空',
  tool_calls      JSON            NULL                     COMMENT 'assistant 消息带的工具调用申请单',
  tool_call_id    VARCHAR(64)     NULL                     COMMENT 'tool 消息对应的申请单 id,回灌时对号入座',
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '产生时间',
  PRIMARY KEY (id),
  KEY idx_conversation_id (conversation_id),
  CONSTRAINT fk_messages_conversation FOREIGN KEY (conversation_id) REFERENCES conversations (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='会话消息流水';

-- FAQ 问答对:query_faq 的数据源;ch03 起检索改走向量库,这张表退居原始录入
CREATE TABLE faq (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT 'FAQ 主键',
  question    VARCHAR(512)    NOT NULL                COMMENT '问题',
  answer      TEXT            NOT NULL                COMMENT '答案',
  category    VARCHAR(64)     NOT NULL                COMMENT '分类',
  created_at  DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  updated_at  DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (id),
  KEY idx_category (category)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='常见问答';

-- 人工工单:create_ticket 落地,工单号当业务主键
CREATE TABLE tickets (
  ticket_no       VARCHAR(32)     NOT NULL                COMMENT '工单号,如 T20260701008',
  conversation_id BIGINT UNSIGNED NOT NULL                COMMENT '关联会话,可倒查当时聊了什么',
  description     TEXT            NOT NULL                COMMENT '问题描述',
  ticket_type     ENUM('售后','投诉','咨询') NOT NULL     COMMENT '工单类型',
  status          ENUM('待处理','已处理') NOT NULL DEFAULT '待处理' COMMENT '处理状态',
  created_at      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  PRIMARY KEY (ticket_no),
  KEY idx_conversation_id (conversation_id),
  CONSTRAINT fk_tickets_conversation FOREIGN KEY (conversation_id) REFERENCES conversations (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='人工工单';
```
