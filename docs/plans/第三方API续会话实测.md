# 第三方 API 续会话实测

记录日期：`2026-03-30`

测试目标：确认本地 `CLIProxyAPI` 是否支持把多轮上下文可靠托管在远端，尤其是 `previous_response_id` 能否稳定实现续会话。

测试环境：

- base URL: `http://127.0.0.1:8317/v1`
- API key: `local-client-key`
- model: `gpt-5.4`

## 结论

当前这套代理 **不支持作为可靠的远端续会话后端**。

已实测确认：

- `responses + previous_response_id` 在当前代理上不可靠，文本场景连续失败。
- 远端返回中 `store` 恒为 `false`，即使请求显式传 `store=true` 也不会变成 `true`。
- 远端返回中 `previous_response_id` 恒为 `null`，即使请求中显式传入有效 id。
- `GET /v1/responses/{id}` 当前返回 `404`。
- 传一个完全伪造的 `previous_response_id` 也不会报错，只会像普通新请求一样执行。

可工作的“伪会话”只有两类：

- `responses` + 手工重发历史
- `chat/completions` + 显式 `messages` history

这说明远端可以理解你重新发送过去的上下文，但当前没有证据表明它会替你在服务端保存并续接上下文。

## 实验 1：文本 token 续接对照

问题设计：

1. 第一轮让模型记住一个唯一 token，只回复 `STORED`
2. 第二轮问“刚才让你记住的 token 是什么，只回复 token”
3. 并排测试三种模式

### A. `responses + previous_response_id`

第一轮最小请求：

```json
{
  "model": "gpt-5.4",
  "temperature": 0,
  "input": "Remember this token exactly: ALPHA-12001. Reply with only STORED."
}
```

第二轮最小请求：

```json
{
  "model": "gpt-5.4",
  "temperature": 0,
  "previous_response_id": "resp_xxx",
  "input": "What token did I ask you to remember? Reply with only the token."
}
```

三轮批量结果：

| 方法 | token | 第二轮回答 | 是否成功 |
| --- | --- | --- | --- |
| `responses + previous_response_id` | `ALPHA-12001` | `I don't know.` | 否 |
| `responses + previous_response_id` | `BRAVO-12002` | `I don't know.` | 否 |
| `responses + previous_response_id` | `CHARLIE-12003` | `I don't know.` | 否 |

额外观察：

- 第一轮响应里的 `store=false`
- 第二轮响应里的 `previous_response_id=null`

### B. `responses + 手工历史`

最小请求：

```json
{
  "model": "gpt-5.4",
  "temperature": 0,
  "input": [
    {
      "role": "system",
      "content": [
        { "type": "input_text", "text": "You are a precise assistant. Reply with only the answer." }
      ]
    },
    {
      "role": "user",
      "content": [
        { "type": "input_text", "text": "Remember this token exactly: ALPHA-12001" }
      ]
    },
    {
      "role": "assistant",
      "content": [
        { "type": "output_text", "text": "STORED" }
      ]
    },
    {
      "role": "user",
      "content": [
        { "type": "input_text", "text": "What token did I ask you to remember? Reply with only the token." }
      ]
    }
  ]
}
```

三轮批量结果全部成功：

| 方法 | token | 第二轮回答 | 是否成功 |
| --- | --- | --- | --- |
| `responses + 手工历史` | `ALPHA-12001` | `ALPHA-12001` | 是 |
| `responses + 手工历史` | `BRAVO-12002` | `BRAVO-12002` | 是 |
| `responses + 手工历史` | `CHARLIE-12003` | `CHARLIE-12003` | 是 |

### C. `chat/completions + history`

最小请求：

```json
{
  "model": "gpt-5.4",
  "temperature": 0,
  "messages": [
    { "role": "system", "content": "You are a precise assistant. Reply with only the answer." },
    { "role": "user", "content": "Remember this token exactly: ALPHA-12001" },
    { "role": "assistant", "content": "STORED" },
    { "role": "user", "content": "What token did I ask you to remember? Reply with only the token." }
  ]
}
```

三轮批量结果全部成功：

| 方法 | token | 第二轮回答 | 是否成功 |
| --- | --- | --- | --- |
| `chat/completions + history` | `ALPHA-12001` | `ALPHA-12001` | 是 |
| `chat/completions + history` | `BRAVO-12002` | `BRAVO-12002` | 是 |
| `chat/completions + history` | `CHARLIE-12003` | `CHARLIE-12003` | 是 |

## 实验 2：语义理解续接对照

问题设计：

第一轮事实：

```text
Alice has a cat named Nori. Ben has a dog named Pika.
```

第二轮问题：

```text
Which pet belongs to Alice? Reply with only the pet name.
```

结果：

| 方法 | 第二轮回答 | 是否正确 |
| --- | --- | --- |
| `responses + previous_response_id` | `Cat` | 否 |
| `responses + 手工历史` | `Nori` | 是 |
| `chat/completions + history` | `Nori` | 是 |

这个实验说明失败的不只是“token 记忆”，而是远端并没有把第一轮语义上下文稳定续接到第二轮。

## 额外探测

### `store`

请求显式传：

```json
{
  "model": "gpt-5.4",
  "store": true,
  "input": "Remember this token exactly: MANGO-73155. Reply with only STORED."
}
```

实际返回仍然是：

```json
{
  "store": false
}
```

说明当前代理链路里，response storage 至少没有按请求暴露成可控能力。

### 伪造 `previous_response_id`

请求里传完全不存在的 id，不报错，返回像普通新请求一样成功执行。

这说明当前不能把“请求接受了 `previous_response_id` 字段”理解成“服务端真的按这个字段承接了会话”。

### `GET /v1/responses/{id}`

实测：

- `GET /v1/responses/resp_xxx` -> `404`

这进一步削弱了把该接口当成服务端持久响应对象来依赖的可行性。

## 工程建议

### 如果你要最稳的多轮文本对话

优先考虑：

- `POST /v1/chat/completions`
- 每轮完整重发 `messages`
- 本地维护裁剪、摘要、状态机

原因：

- 接口简单
- 多轮文本语义承接实测稳定
- 更符合“伪会话”的直接建模方式

### 如果你要 `responses` 的图片输入、工具或结构化输出能力

可继续使用：

- `POST /v1/responses`
- 但每轮必须手工重发必要上下文
- 不要依赖 `previous_response_id`
- 不要依赖 `store`
- 不要依赖远端自动续会话

推荐原则：

- 远端按“近似无状态”处理
- 本地保存历史、阶段状态、裁剪摘要和关键事实
- 每轮只发送当前任务所需的最小上下文窗口

## 对 `stage3` 的直接建议

在新的反证出现之前，`stage3` 应继续坚持：

- 不依赖 `previous_response_id`
- 不依赖 `context_management`
- 不依赖远端 response storage
- 使用本地状态机 + 手工重建上下文

如果后续要继续深挖，只值得做两件事：

1. 图文两轮场景下重复以上实验，确认图片输入也同样只能靠手工历史
2. 排查代理实现本身是否主动抹掉了 `store` 和 `previous_response_id`
