# 第三方 API 兼容性问题

本文档只讨论当前本地 `CLIProxyAPI` 的真实能力边界，以及它对 `stage3` 的直接影响。

测试环境：

- 代理地址：`http://127.0.0.1:8317/v1`
- 认证：`local-client-key`
- 管理面板：`http://127.0.0.1:5173`
- 记录日期：`2026-03-30`

## 一句话结论

这套服务是一个 **OpenAI 兼容代理**，不是官方 OpenAI 平台本体。

当前可以把它用于：

- `GET /v1/models`
- `POST /v1/responses`
- `POST /v1/chat/completions`
- 结构化输出
- 图片输入识别
- 手工重建上下文

当前不能把它当成：

- 官方平台的完整等价替身
- 可靠的远端会话继承后端

## 已确认的兼容性结论

### 可用能力

- `POST /v1/responses` 可用
- `reasoning.effort` 可用
- `text.format.type=json_schema` 可用
- `tools` 可用
- `stream=true` 可用
- 图片输入识别可用
- 手工重发历史消息可用

### 当前不可靠或不可依赖的能力

- `previous_response_id`
- `context_management`
- 
- 官方平台级别的自动会话续接
- 完整 OpenAI 平台能力的等价兼容

### 当前缺失或不适合依赖的接口

- `/v1/embeddings`
- `/v1/images/generations`
- `/v1/audio/transcriptions`
- `/v1/files`
- `/v1/batches`
- `/v1/assistants`
- `/v1/vector_stores`
- 

以下接口当前实测直接返回 `404`：

| 接口                              | 结果   |

| --------------------------------- | ------ |

| `POST /v1/embeddings`           | 不可用 |

| `POST /v1/images/generations`   | 不可用 |

| `POST /v1/audio/transcriptions` | 不可用 |

| `GET /v1/files`                 | 不可用 |

| `GET /v1/batches`               | 不可用 |

| `GET /v1/assistants`            | 不可用 |

| `GET /v1/vector_stores`         | 不可用 |

## 对 stage3 的直接影响

这份兼容性结论会直接影响 `stage3` 的上下文策略。

当前 `stage3` 的真实行为是：

- 每一步都是新的 `POST /v1/responses`
- 当前代码没有传 `previous_response_id`
- 当前代码也没有 conversation / session id
- 远端不会被默认当成“可靠会话线程”
- 真正的状态机在本地

所以现阶段必须默认：

- **远端近似无状态**
- **上下文连续性由本地手工重建**

## 需要在新窗口继续探索的问题

下面这些问题不在当前窗口继续实现，只列成待验证清单，交给新的 AI 对话窗口深入排查。

### 1. `previous_response_id` 能否稳定支持远端继承

必须做最小可复现实验，不能只看文档或猜测。

要回答：

- 纯文本两轮对话里，`previous_response_id` 是否稳定生效
- 图文两轮对话里，`previous_response_id` 是否稳定生效
- 是偶尔生效，还是稳定生效
- 失败时是代理层丢字段，还是上游模型没有正确承接

### 2. `disable_response_storage` 是否会影响会话继承

当前本地配置里有：

- `disable_response_storage = true`

需要验证：

- 改成 `false` 后，远端是否会保留 response state
- 改成 `false` 后，`previous_response_id` 是否行为变化
- 这是客户端本地字段，还是代理会据此决定是否允许续接

### 3. 管理面板或代理层是否存在隐藏会话机制

要排查：

- 管理面板是否暴露 conversation / session / thread 配置
- 代理是否支持某种非标准续接字段
- `/v1/responses/compact` 是否和 `/v1/responses` 行为不同
- `stream=true` 是否影响上下文继承

### 4. `/v1/chat/completions` 和 `/v1/responses` 哪个更适合伪会话

要对比：

- `chat/completions` 手工拼 history 的稳定性
- `responses + previous_response_id` 的稳定性
- 两者在图文任务中的差异
- 两者在长链路任务中的性能差异

### 5. 代理是否改写或删除了关键字段

重点验证：

- `previous_response_id`
- `context_management`
- `store` / response storage 相关字段
- conversation / session 相关字段

要求新窗口 AI 给出：

- 原始请求 payload
- 真实返回结果
- 是否可以作为工程上“可依赖能力”

## 希望新窗口 AI 最终交付的结果

新窗口 AI 最终应该产出一份明确结论，而不是“可能支持”。

必须回答：

1. 这套代理是否支持可靠的远端会话继承
2. 如果支持，最小可用调用姿势是什么
3. 如果不支持，哪个能力点不可靠
4. 如果只能手工重建上下文，推荐的最稳调用模式是什么

## 当前工程默认立场

在新证据出来之前，`stage3` 默认继续按下面的原则设计：

- 不依赖远端自动续会话
- 不依赖 `previous_response_id`
- 不依赖 `context_management`
- 继续采用本地状态机 + 手工重建上下文

后续如果新窗口 AI 证明远端继承可靠，再单独开设计分支评估是否切换。
