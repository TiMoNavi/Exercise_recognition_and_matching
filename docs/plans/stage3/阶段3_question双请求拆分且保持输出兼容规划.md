# 阶段3 question 双请求拆分且保持输出兼容规划

## 1. 目标

本规划只讨论 `stage3` 的 `question` 主转录链路。

目标不是“重写 stage3”，而是把当前单次重请求拆成两次内部请求，以降低大模型侧的单次任务负担，同时满足下面这个硬约束：

**对 `stage3` 下游消费方来说，最终产出的结果结构、字段语义、落盘时机和主流程行为必须与当前单请求版本保持兼容。**

也就是说，这次拆分只能改变：

- `phase_20_transcribe_question` 内部如何向模型发请求

不能改变：

- question checkpoint 的核心结构
- chunk 的写入结构
- `advance_outline` 的语义
- `figure_anchors` 的消费方式
- `carryover_tail` 的语义
- finalize / stage4 / 后续流程对产物的读取方式

## 2. 当前问题定位

当前 `question` 单请求在一次调用中同时承担：

1. 当前页正文转录
2. 公式 LaTeX 化
3. 当前页是否已进入下一目录的判断
4. `figure_anchors` 生成
5. 严格 JSON schema 输出

相关实现位置：

- prompt: `code/stage3/phase_20_transcribe_question/prompts.py`
- schema: `code/stage3/phase_20_transcribe_question/schemas.py`
- 执行入口: `code/stage3/phase_20_transcribe_question/service.py::_run_single_step`

这会导致模型侧的单次请求同时具备：

- 多模态输入
- 连续转录任务
- 结构理解
- 下一节切换判断
- 图文锚点提取
- 严格结构化输出

当前这类请求对模型推理侧来说偏重，和大图、VPN、代理超时叠加后，容易形成长时间卡顿或超时。

## 3. 本次拆分的边界

本次拆分只作用于：

- `phase_20_transcribe_question`

本次不动：

- `phase_30_transcribe_answer`
- `placement_review`
- `figure_localize`
- `phase_50_finalize`
- `stage4`

本次不改变任何对外暴露的主输出契约：

- `QUESTION_WINDOW_SCHEMA` 作为外部兼容概念仍然存在
- `question_checkpoint.json` 中已有字段保持可读、可恢复
- `question markdown` 的生成逻辑不改
- 下游仍然只看到：
  - `markdown_increment`
  - `advance_outline`
  - `carryover_tail`
  - `figure_anchors`
  - `warnings`

区别只在于：

- 这些字段改为由两个内部请求协同产生，而不是一个请求一次性产生

## 4. 兼容性硬约束

这是本方案最重要的部分，必须写死。

### 4.1 对下游输出字段保持一致

当前单请求返回的关键字段：

- `markdown_increment`
- `advance_outline`
- `carryover_tail`
- `figure_anchors`
- `warnings`

拆分后，这五个字段仍然必须在 `_run_single_step()` 的最终返回值里完整出现，并沿用原有语义：

- `markdown_increment`
  仍表示“本页应追加到 question markdown 的正文增量”
- `advance_outline`
  仍表示“当前页是否应立即挂到下一 outline”
- `carryover_tail`
  仍表示“供下一页继续理解的尾部延续文本”
- `figure_anchors`
  仍表示“当前页图片锚点候选”
- `warnings`
  仍是本页的模型警告列表

### 4.2 对 checkpoint 和日志结构保持兼容

以下结构必须保持兼容：

- `question_checkpoint.json`
- `question_steps.jsonl`
- `performance/question/page_steps.jsonl`

允许新增内部诊断字段，但不允许：

- 删除已有字段
- 重命名已有字段
- 改变已有字段的含义

### 4.3 对失败语义保持保守兼容

第一版拆分实现中，不允许因为“想提高可用性”而改掉失败语义。

为了保证和原单请求版本行为一致：

- 请求 A 失败：整页失败，不提交任何 page 结果
- 请求 B 失败：整页失败，不提交任何 page 结果

也就是说：

- 不允许“请求 A 成功但请求 B 失败时，只提交正文”
- 不允许“请求 B 失败时自动回退为默认 `advance_outline=false` 和空 anchors”

这些属于后续可选优化，不属于第一版。

第一版必须优先满足：

- 输出兼容
- 行为可预测
- 回归风险最小

### 4.4 对主流程提交时机保持一致

当前逻辑是在 `_run_single_step()` 完整拿到模型结果后，才一次性：

- 写 chunk
- 写 pending figure job
- 更新 carryover
- 决定是否推进 outline

拆分后也必须保持这个提交边界：

- 请求 A 和请求 B 都成功后，才允许组装最终 page payload
- 组装完成后，再进入 checkpoint 写入逻辑

不能把一次页面处理拆成多次提交。

## 5. 推荐拆分方案

推荐只拆成两次请求，而且职责要非常干净。

## 5.1 请求 A：正文转录请求

请求 A 只做“文本转录”，不做章节切换判断，也不做 figure anchor 生成。

### 输入

- `current` 主图
- 当前已有的 `previous_page_markdown`
- 当前 `carryover_tail`
- `book_summary`
- `recent_topic_summary`
- 当前 outline 信息

为了避免模型负担过重，请求 A 不再携带：

- `next` 预览图
- figure anchor 说明
- `advance_outline` 判定说明

### 输出

请求 A 只返回：

- `markdown_increment`
- `carryover_tail`
- `warnings`

要求：

- `markdown_increment` 的语义和当前完全一致
- `carryover_tail` 规则和当前一致
- `warnings` 沿用当前风格

### 设计原则

- 请求 A 必须被视为“本页正文的唯一来源”
- 后续任何请求都不能改写它的正文

## 5.2 请求 B：结构判断与图锚点请求

请求 B 只做“结构判断 + 图锚点生成”。

### 输入

- `current` 主图
- `next` 预览图
- 请求 A 已经产出的 `markdown_increment`
- 当前 outline 信息
- 下一 outline 信息
- `previous_page_outline_path`

请求 B 不再负责重新转录正文，它只需要基于已有正文和页面图像做判断。

### 输出

请求 B 只返回：

- `advance_outline`
- `figure_anchors`
- `warnings`

### 设计原则

- 请求 B 不允许改写正文
- 请求 B 中的 `figure_anchors` 仍保持当前 payload 结构
- 请求 B 生成的 `warnings` 与请求 A 的 `warnings` 在最终组装时合并去重

## 5.3 最终组装结果

内部双请求完成后，由 `_run_single_step()` 本地组装出一个与旧版兼容的最终结果：

- `markdown_increment` 来自请求 A
- `carryover_tail` 来自请求 A
- `advance_outline` 来自请求 B
- `figure_anchors` 来自请求 B
- `warnings` = 请求 A 与请求 B 的 warnings 合并去重

然后其余逻辑保持不变：

- 根据 `advance_outline` 选择 `assigned_outline`
- 基于 `figure_anchors` 构造 `pending_figure_job`
- 写 chunk
- 更新 checkpoint

## 6. 为什么这套拆法最安全

### 6.1 正文只生成一次，避免文本漂移

如果两个请求都尝试转录正文，最容易出现：

- 同页文本内容不一致
- `carryover_tail` 语义漂移
- `figure_anchors.nearby_text` 与最终 markdown 对不上

因此正文必须只由请求 A 负责。

### 6.2 `advance_outline` 仍然保留 next-page 预览能力

当前 `advance_outline` 的核心价值，在于：

- 利用 `next` 页帮助判断当前页是否已经进入下一节

如果把 `next` 预览彻底去掉，会伤这一判断能力。

因此 `next` 页应保留在请求 B，而不是请求 A。

### 6.3 `figure_anchors` 更容易与正文对齐

请求 B 可以直接读取请求 A 的 `markdown_increment`，从而让：

- `nearby_text`
- 页面图像
- 最终正文

三者更容易一致。

### 6.4 风险集中在内部实现，不扩散到下游

这套拆法最大的优点是：

- 外部仍然看到“一页一次产出”
- 只有 `phase_20_transcribe_question` 内部知道自己拆成了两次请求

这能最大限度降低对 stage3 其余模块和 stage4 的影响。

## 7. 不推荐的拆法

### 7.1 不推荐拆成两个都会输出 markdown 的请求

这样做最容易导致：

- 文本冲突
- 章节归属不一致
- `carryover_tail` 不一致

### 7.2 不推荐第一版就引入失败降级回退

例如：

- B 失败就默认 `advance_outline=false`
- B 失败就保留空 anchors 继续跑

虽然这看起来更稳，但它会改变当前行为语义。

在“必须保持原输出兼容”的要求下，第一版不应该这样做。

### 7.3 不推荐同步改 prompt 和请求切分策略过多

第一版拆分时，不建议同时：

- 大幅改文字提示词
- 大幅改 schema
- 再引入额外图片裁剪逻辑

否则一旦结果变化，就很难判断是：

- 拆请求导致的
- prompt 修改导致的
- 其他变量导致的

## 8. 实现改动规划

## 8.1 新增两个内部 schema

建议新增两个内部 schema 文件或等价常量：

- `QUESTION_TRANSCRIPTION_SCHEMA`
- `QUESTION_STRUCTURE_REVIEW_SCHEMA`

语义如下：

### `QUESTION_TRANSCRIPTION_SCHEMA`

字段：

- `markdown_increment`
- `carryover_tail`
- `warnings`

### `QUESTION_STRUCTURE_REVIEW_SCHEMA`

字段：

- `advance_outline`
- `figure_anchors`
- `warnings`

注意：

- 旧的 `QUESTION_WINDOW_SCHEMA` 可以保留，用于兼容说明或过渡期
- 但 `_run_single_step()` 内部实际调用改为两次内部 schema

## 8.2 新增两个内部 prompt 渲染函数

建议把当前 question prompt 拆成两个函数：

- `render_transcription_prompt(...)`
- `render_structure_review_prompt(...)`

要求：

- 两个 prompt 各自只包含自己职责需要的说明
- 不要共享一个过重的大 prompt 再只换 schema

## 8.3 `_run_single_step()` 内部改为两段执行

执行顺序固定为：

1. 构造请求 A 输入
2. 调用请求 A
3. 校验并提取 `markdown_increment`、`carryover_tail`、`warnings`
4. 构造请求 B 输入，其中显式包含请求 A 的 `markdown_increment`
5. 调用请求 B
6. 校验并提取 `advance_outline`、`figure_anchors`、`warnings`
7. 本地合并为旧版兼容 payload
8. 继续走原本 chunk / checkpoint / pending figure job 逻辑

## 8.4 请求日志和性能统计要同步增强

拆成两个请求后，性能日志必须区分：

- question_transcription_request
- question_structure_review_request

否则后续又会失去可观测性。

要求：

- `model_requests.jsonl` 能区分两种任务名
- `page_steps.jsonl` 能记录两次调用的耗时
- summary 中能分别统计两类请求

## 9. 回归测试要求

这是本方案的核心验收标准。

## 9.1 输出兼容性测试

对同一批输入页，比较旧版单请求与新版双请求，要求重点检查：

- question markdown 是否结构一致
- 每页 chunk 的 outline 归属是否一致
- `advance_outline` 的行为是否一致
- `figure_anchors` 数量和结构是否一致或接近
- `carryover_tail` 是否保持稳定

### 兼容性优先级

优先级从高到低：

1. markdown 结构与内容稳定
2. outline 推进一致
3. `carryover_tail` 语义稳定
4. figure anchor 稳定
5. warning 列表可接受差异

## 9.2 失败语义测试

需要专门验证：

- A 失败时，整页仍然失败，不写入部分结果
- B 失败时，整页仍然失败，不写入部分结果
- checkpoint 不会处于“正文已提交但结构未提交”的半完成状态

## 9.3 性能对照测试

至少选三类样本：

- 大图超时样本
- 小图仍超时样本
- 中等负载样本

观察：

- 双请求后单页总耗时是否下降
- 超时率是否下降
- 是否把原来一个超大请求变成了两个更稳定的请求

## 10. 一期实现的默认决策

为了避免实现时再次引入隐含决策，本期默认值写死如下：

- 只拆 `question`
- `answer` 暂不拆
- 请求 A 负责正文
- 请求 B 负责 `advance_outline + figure_anchors`
- B 读取 A 的 `markdown_increment`
- 第一版不改失败语义
- 第一版不引入降级回退
- 第一版不改变对下游输出契约

## 11. 一句话结论

`stage3 question` 可以拆成两次内部请求，而且这是当前最有希望降低模型侧单次推理负担的改法之一；但第一版实现必须严格遵守“内部拆分、外部兼容”的原则，只允许改变内部调用结构，不允许改变最终产物契约和失败语义，否则会影响后续流程稳定性。
