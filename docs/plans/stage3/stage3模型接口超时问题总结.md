# Stage3 模型接口超时问题总结

## 1. 问题现象

在真实 `stage3` 跑批中，`phase_20_transcribe_question` 会出现：

```text
Provider request failed: timed out
```

表面上看像是“只发了一张图片和一小段上下文，不应该超时”，但结合当前代码和实际运行记录，这个判断并不成立。

当前更准确的描述是：

- `stage3` 单次请求并不是“1 张图”。
- 请求也不是“短上下文”。
- 默认 90 秒超时对当前本地 provider 链路偏紧。
- 把超时放宽到 300 秒后，任务已经真实推进到第 5 页，说明模型并非完全不可用，而是处理链路偏慢。

## 2. 已确认事实

### 2.1 实际不是 1 张图，而是滑窗多图

`stage3` 的窗口构造在 `code/stage3/sliding_window.py`：

- 第 1 页会发送 `current + next`
- 中间页会发送 `prev + current + next`

也就是：

- 首页通常是 2 张整页图
- 中间页通常是 3 张整页图

这和“只发了一张图”的理解不一致。

### 2.2 图片不是文件引用，而是整页 base64 内联

请求组装在 `code/GPT/client/request_builder.py`：

- `path_to_data_url()` 会直接读取整张图片文件
- 再转成 `data:image/...;base64,...`
- 最终把图片作为 `input_image` 内联放进 JSON 请求体

这意味着请求体会明显变大，开销不只是模型推理，还包括：

- 本地读图
- base64 编码
- JSON 组装
- 本地 provider 接收和解析大请求体

### 2.3 prompt 也不是“只有一小段上下文”

question phase 的 prompt 在 `code/stage3/phase_20_transcribe_question/prompts.py`，实际包含：

- `book_summary`
- `recent_topic_summary`
- `active_outline`
- `next_outline`
- `carryover_tail`
- 附图顺序说明
- 输出结构约束
- figure anchor 输出要求

所以这不是轻量级分类请求，而是：

- 多页多模态输入
- 带结构化 JSON 输出
- 要求正文转写 + 章节推进判断 + figure anchor 粗定位

### 2.4 默认超时只有 90 秒

provider 配置在 `code/GPT/config/providers.toml`：

- `request_timeout_seconds = 90.0`
- `reasoning_effort = "high"`
- `max_output_tokens = 1800`

HTTP 客户端在 `code/GPT/client/responses_client.py` 中直接使用这个 timeout。

另外 `code/common/settings.py` 支持环境变量覆盖：

- `PDFC_TIMEOUT_SECONDS`

## 3. 真实复现记录

### 3.1 第一次运行：默认 90 秒，第一页即超时

本次用于真实验证的输出目录：

- `workspace_test2/stage3_paddle_real10/`

第一次真实命令是跑 10 页 question + 1 页 answer，使用本地 provider：

```powershell
python code\app\run_stage3.py `
  --book-name "解题觉醒-生物" `
  --question-dir "D:\AI\AI+high school homework\PDF_conversition\workspace\解题觉醒-生物\00_cut_raw_image\解题觉醒-生物_习题" `
  --answer-dir "D:\AI\AI+high school homework\PDF_conversition\workspace\解题觉醒-生物\00_cut_raw_image\解题觉醒-生物_答案" `
  --skeleton-md "D:\AI\AI+high school homework\PDF_conversition\workspace_test2\stage3_paddle_real10\temp_stage3_skeleton.md" `
  --output-root "D:\AI\AI+high school homework\PDF_conversition\workspace_test2\stage3_paddle_real10" `
  --provider-profile stage0_primary `
  --max-question-pages 10 `
  --max-answer-pages 1 `
  --no-resume
```

第一次运行的核心现象：

- outline 准备阶段完成
- question 转写一开始就卡住
- 直接报 `Provider request failed: timed out`

### 3.2 第二次运行：把 timeout 提到 300 秒后，任务成功推进

第二次运行时通过环境变量临时覆盖 timeout：

```powershell
$env:PDFC_TIMEOUT_SECONDS = "300"
python code\app\run_stage3.py ... --resume
```

这次不是“仍然完全跑不动”，而是已经真实推进：

- `stage3_record.json` 仍显示 `phase_20_transcribe_question = running`
- `question_checkpoint.json` 当前 `next_page_index = 5`
- `question_steps.jsonl` 已经写入了 `page_0001` 到 `page_0005`
- `figure_counter = 7`

也就是说：

- 90 秒不够
- 300 秒后链路可以推进
- 问题更像“处理太慢 / 请求太重 / provider 端响应慢”，而不是“模型逻辑错误导致根本无法返回”

## 4. 当前证据支持的初步结论

### 4.1 最可能的问题不在业务 prompt 本身，而在整体请求重量

当前单次 `stage3` 请求的真实负载包括：

- 2 到 3 张整页图片
- 图片 base64 内联
- 较长 prompt
- 严格 JSON schema
- 多任务输出要求
- `reasoning_effort=high`

这明显不是一个“很轻的单次调用”。

### 4.2 “medium 也超时”不代表问题一定在模型推理本身

如果把 `high` 改成 `medium` 仍频繁超时，不能直接得出“模型不应该这么慢”的结论。

更合理的怀疑方向是：

- 请求体过大，provider 接收和解析就已经慢
- 本地 provider 自身有排队或串行瓶颈
- 多图输入导致视觉编码耗时高
- 响应 schema 严格，生成和校验更慢
- 90 秒 timeout 太紧，甚至 120 秒也可能仍不够

`medium` 只会影响推理深度，不会消除：

- 多图
- base64 大 payload
- 本地 provider 排队
- 大图视觉处理

所以“medium 也超时”并不能排除基础链路过重。

### 4.3 当前证据不支持“只发一张图也超时”

从代码实现看，当前 `stage3` 并没有在真实运行中只发一张图。

所以如果后续要做性能分析，必须先基于真实请求模型来排查，而不能基于“单图轻请求”的假设。

## 5. 给新窗口 AI 的排查重点

建议优先按下面顺序排：

### 5.1 先量化真实请求大小

建议直接记录每次请求的：

- 图片张数
- 每张图片原始文件大小
- base64 后 JSON payload 大小
- provider 接口耗时
- provider 是否存在排队

如果 payload 已经非常大，那么问题就不是单纯调 `reasoning_effort` 能解决的。

### 5.2 确认是否需要下采样后再送模型

当前送模的是整页原图。

需要验证：

- 是否可以先把送模图缩到较低分辨率
- 是否能显著降低接口耗时
- 是否仍能维持题目转写质量

这很可能是最值得先做的优化项。

### 5.3 检查是否必须发送三页窗口

现在中间页默认发送：

- `prev + current + next`

可以验证：

- 是否只发 `current + next`
- 或只发 `current`
- 是否能显著降低超时频率

这会直接影响视觉 token / 请求体大小。

### 5.4 检查本地 provider 服务本身

当前 provider 指向：

- `http://127.0.0.1:8317/v1/responses`

需要确认：

- provider 是什么实现
- 是否串行处理
- 是否有 worker 数量限制
- 是否有请求队列堆积
- 是否会因为大 payload 产生明显的 JSON 解析开销

### 5.5 timeout 应该先放宽再做对照

当前默认 `90s` 对这个场景明显偏紧。

建议至少先做这两组对照：

- `90s / 180s / 300s`
- `high / medium`

否则会把“超时阈值不够”误判成“模型完全跑不动”。

## 6. 当前可直接查看的运行证据

本轮真实运行输出目录：

- `D:\AI\AI+high school homework\PDF_conversition\workspace_test2\stage3_paddle_real10\`

关键文件：

- `workspace_test2/stage3_paddle_real10/解题觉醒-生物/03_transcription/stage3_record.json`
- `workspace_test2/stage3_paddle_real10/解题觉醒-生物/03_transcription/question_checkpoint.json`
- `workspace_test2/stage3_paddle_real10/解题觉醒-生物/03_transcription/question_steps.jsonl`

目前可确认：

- 任务已经推进到 `next_page_index = 5`
- 已经产出 7 个 `figure_assets`
- 说明图片链路和模型链路都不是完全阻塞，只是慢

## 7. 一句话结论

当前“模型接口频繁超时”的问题，最可能不是“单张图片任务过重得不合理”，而是：

- 实际请求比预期重得多
- 默认 timeout 偏小
- 本地 provider 对多图 base64 大请求的处理速度偏慢

因此，下一窗口 AI 应该优先从“真实请求体大小、送模图片分辨率、窗口图片张数、provider 排队/吞吐、timeout 配置”这几个方向排性能，而不是先假设模型本身异常。
