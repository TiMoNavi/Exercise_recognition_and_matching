# CLIProxyAPI 真实能力边界探测

本文档只回答当前这套本地 `CLIProxyAPI` 的真实能力边界，不讨论理想情况。

测试环境：

- 代理地址：`http://127.0.0.1:8317/v1`
- 接口认证码：`local-client-key`
- 管理面板：`http://127.0.0.1:5173`
- 测试日期：`2026-03-29`

## 最短结论

这套服务不是官方 OpenAI 平台 API，本质上是一个 **OpenAI 兼容代理**。

它的真实定位是：

- 常见 GPT 风格接口能用一部分
- 不是官方 GPT API 全量等价物
- 某些字段可用，某些字段会被忽略、改写或拒绝
- 图片输入识别可以
- 图片生成不可以
- 手工控制上下文可以
- 自动续上下文不能完全依赖

## 能用的接口

以下能力已经实测通过：

| 接口 / 能力 | 结果 | 说明 |
| --- | --- | --- |
| `GET /v1/models` | 可用 | 返回模型列表 |
| `POST /v1/responses` | 可用 | 最小请求成功，返回 `object=response` |
| `POST /v1/chat/completions` | 可用 | 返回 `200` |
| `POST /v1/completions` | 可用 | 返回 `200` |
| `POST /v1/responses` + `stream=true` | 可用 | 返回 `text/event-stream` |
| 图片输入识别 | 可用 | 实测 `chat/completions + image_url` 成功识图 |
| 手工重发历史控制上下文 | 可用 | 实测手工传完整历史后模型能记住前文 |

## 不能用的接口

以下接口当前实测直接返回 `404`：

| 接口 | 结果 |
| --- | --- |
| `POST /v1/embeddings` | 不可用 |
| `POST /v1/images/generations` | 不可用 |
| `POST /v1/audio/transcriptions` | 不可用 |
| `GET /v1/files` | 不可用 |
| `GET /v1/batches` | 不可用 |
| `GET /v1/assistants` | 不可用 |
| `GET /v1/vector_stores` | 不可用 |

所以这套服务 **不能** 当作完整官方 OpenAI 平台替身来用。

## Responses API 字段兼容性

以下是对 `POST /v1/responses` 的真实探测结果：

| 字段 / 能力 | 结果 | 说明 |
| --- | --- | --- |
| `instructions` | 可用 | 实测严格遵循，输出 `HELLO` |
| `reasoning.effort` | 可用 | 请求成功，响应中带 `reasoning` |
| `text.verbosity` | 不可用 | 当前直接 `400 Bad Request` |
| `max_output_tokens` | 不可靠 | 请求成功，但当前实测没有明显按限制截断 |
| `text.format.type=json_schema` | 可用 | 实测返回 `{"pong":true}` |
| `tools` 函数工具 | 可用 | 返回 `function_call` |
| `stream=true` | 可用 | 返回 SSE 流 |
| `previous_response_id` 自动续上下文 | 当前不可依赖 | 实测第二轮没有正确承接上一轮语义 |
| `context_management` | 当前不可依赖 | 代理层会为 Codex upstream 移除该参数 |

## 图片相关结论

### 1. 图片输入识别

可以。

已经实测通过：

- 使用 `POST /v1/chat/completions`
- 在用户消息中传 `image_url`
- 图片以 `data:image/jpeg;base64,...` 形式传入

实测返回内容：

- 对本地 `logo.jpg` 成功给出了图片描述

这说明当前这套代理可以做：

- 看图
- 识图
- 结合文本问图

### 2. 图片生成

不可以。

`POST /v1/images/generations` 当前返回 `404`，所以不能生成图片。

### 3. 最终判断

图片这块的结论是：

- 图片输入识别：可以
- 图片生成：不可以

## 上下文控制结论

上下文控制要分成两种。

### 1. 手工控制上下文

可以，而且这是当前最稳的方式。

做法是：

- 每次请求都自己把历史消息一并带上
- 用 `chat/completions` 的 `messages`
- 或者用 `responses` 自己拼完整输入历史

已经实测通过：

- 手工传三条历史
- 模型正确记住了密钥词 `BANANA`

这说明只要你自己管理历史，当前这套代理可以稳定做多轮上下文。

### 2. 自动续上下文

当前不能完全依赖。

#### `previous_response_id`

我已经实测过两轮 `responses`：

- 第一轮让模型记住一个词
- 第二轮只传 `previous_response_id` 去追问

结果：

- 第二轮没有正确继承上下文
- 返回的是 `Unknown`

所以当前这套环境里，`previous_response_id` 不能当成稳定的自动会话承接机制。

#### `context_management`

从代码和实测都能看出：

- 这个参数当前不能作为可靠能力来用
- 对 Codex upstream，代理层会主动删除它

原因在后端代码里已经写明：

- Codex `/responses` 当前不接受 `context_management`
- 代理为兼容它，会把这个字段删掉再转发

所以如果你想“手动压缩上下文”或“显式控制上下文管理”，当前不能依赖这个字段。

### 3. 最终判断

上下文这块的结论是：

- 手工控制上下文：可以
- `previous_response_id` 自动续上下文：当前不可依赖
- `context_management` 手动控制上下文：当前不可依赖

## 和普通官方 GPT API 的区别

下面这些差异最关键。

### 1. 不是官方平台本体

官方 GPT API 通常意味着：

- 官方域名
- 官方付费 API key
- 官方计费、限流、配额和模型权限

你现在这套不是这个体系，而是：

- 本地代理
- 通过认证文件 / OAuth 凭据代理到上游
- 再对外提供 OpenAI 兼容接口

所以调用方式像官方，不代表能力边界和官方完全一致。

### 2. 实际模型可能和请求名不完全一致

当前实测里，请求：

- `gpt-5-codex-mini`

实际返回模型：

- `gpt-5.1-codex-mini`

说明代理层可能做：

- 模型映射
- 别名转换
- 可用上游替换

官方 API 一般不会这样悄悄换成另一个模型名。

### 3. 不是所有官方端点都有

当前可用主路由主要是：

- `GET /v1/models`
- `POST /v1/chat/completions`
- `POST /v1/completions`
- `POST /v1/responses`
- `POST /v1/responses/compact`

缺失的官方平台常见能力包括：

- embeddings
- images
- audio
- files
- batches
- assistants
- vector stores

### 4. 不是所有字段都和官方行为一致

当前已经确认的例子：

- `instructions`：可用
- `reasoning.effort`：可用
- `json_schema`：可用
- `tools`：可用
- `stream`：可用
- `text.verbosity`：不可用
- `max_output_tokens`：当前不可靠
- `previous_response_id`：当前不可靠
- `context_management`：当前不能依赖

### 5. 某些字段会被代理层兼容处理

当前代码里已经能明确看到的代理层行为包括：

- `context_management` 会被删除后再转发
- 部分工具类型会被归一化
- `parallel_tool_calls` 会被处理或补齐
- 某些字段在不同模式下会保留或丢弃

所以你发出去的请求，不等于原样到达上游。

## 当前这套最适合拿来做什么

适合：

- 给支持 OpenAI Base URL + API Key 的客户端接入
- 用 `models`
- 用 `chat/completions`
- 用基础 `responses`
- 做工具调用
- 做部分结构化输出
- 做图片输入识别
- 自己手工管理多轮上下文

不适合：

- 指望它当完整官方 OpenAI 平台
- 依赖 embeddings
- 依赖 images 生成
- 依赖 audio
- 依赖 files / assistants / vector stores / batches
- 指望 `previous_response_id` 做稳定自动续上下文
- 指望 `context_management` 做稳定上下文控制

## 给第三方客户端怎么填

如果第三方客户端支持 OpenAI 兼容接口，填写：

- Base URL: `http://127.0.0.1:8317/v1`
- API Key: `local-client-key`

如果那个客户端主要依赖的是：

- `/v1/models`
- `/v1/chat/completions`
- `/v1/responses`

通常就能接。

如果那个客户端必须依赖：

- `embeddings`
- `images/generations`
- `assistants`
- `files`
- `vector stores`

那当前这套大概率不适合。

## 最终结论

最终可以把这套服务理解成：

- 一个适合聊天、Responses、工具调用、图片输入识别的 OpenAI 兼容代理
- 不是完整官方 GPT API
- 能力够做很多第三方客户端接入
- 但不能把它当成官方平台全能力替代品
