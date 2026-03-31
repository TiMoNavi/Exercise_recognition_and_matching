# Stage4 问题修复清单：主路径误用图片元数据、Pending 补偿、SSE 兼容

## 1. 问题定义

本次真实运行里，`answer_000004`、`answer_000005` 被落成了 `probable`。

表面现象是：

- 模型没有完全找不到候选
- 但它给出的主要证据来自图片锚文本、图片 alt、题目尾部残片
- 因此它不愿升级成 `exact`

这类现象**不是一个普通的“上下文不足”小波动**，而是一个设计违约问题：

- `stage4设计v2.md` 已明确规定：主路径模型输入只带文本，不带图片
- 但当前实现里，模型实际看到了 `03_transcription` 里用于本地保留的图片注释 JSON、图片 alt、图片路径
- 于是模型在判断“这是不是同一道题”时，偷偷借用了本不该进入主路径的图像元数据

因此，这个问题不能靠“在 prompt 里补一句忽略图注”来修。

原因很明确：

- 这会把修复变成新的僵硬规则
- 书一多，图注、图标、插图说明、图片标题的写法会高度不一致
- 今天写成“忽略图注”有效，换一本书叫“题图”“示意图”“第5题图”“附图”“甲图乙图”就会失效

正确修法只能是：

- **从输入合同层面切断模型对图片元数据的可见性**
- 而不是在提示词里继续追加“识别图注”的规则


## 2. 当前设计与实现的偏差

### 2.1 设计口径

`docs/plans/stage4/stage4设计v2.md` 已写清楚：

- `4.5 模型输入只带文本，不带图片`
- 图片只在最终结果里保留
- 图片信息只在本地作为元数据保存
- 不进入主路径 prompt

这意味着：

- 主路径模型应该只看到“可供阅读理解的正文文本”
- 不应该看到为了工程落盘而附加进去的 JSON 注释、图片路径、裁图锚点文本


### 2.2 当前实现

当前 `code/stage4` 里的主路径文本来源如下：

- `parser.py` 的 `parse_markdown_document()` 把每一行原始 Markdown 都保留下来
- `models.py` 的 `MarkdownDocument.numbered_window_text()` 直接输出原始 `line.text`
- `service.py` 在三个模型调用点都直接把这个原始窗口文本送进 prompt

具体是：

- `question_start_scan` 使用 `question_doc.numbered_window_text(...)`
- `answer_locate` 使用 `answer_doc.numbered_window_text(...)`
- `question_match` 使用 `question_doc.numbered_window_text(...)`

而原始 Markdown 行里目前包含：

- `<!-- {...} -->` 形式的页面/图片注释
- 图片锚点里的 `anchor_payload.nearby_text`
- 图片 `label`
- 图片 markdown 行 `![xxx](path)`

也就是说，当前模型看到的并不是“纯文本正文窗口”，而是：

- 正文
- 工程注释
- 图片元数据
- 图片路径

这与 v2 设计是直接冲突的。


## 3. 根因判断

根因不是：

- prompt 少写了一句“不要看图注”
- 模型不够聪明
- 书的格式不统一

根因是：

- **当前实现没有区分“原始 Markdown”与“模型可见文本”**

现在的 `stage4` 只有一份文本视图：

- 既拿它做源文定位
- 也拿它做最终结果渲染
- 也拿它直接送模型

这三种用途本来就不该共用同一种视图。

因为：

- 用于恢复与渲染的视图，必须保留完整原始信息
- 用于模型判断的视图，则必须剥离本地工程附加元数据

一旦不分层，模型就一定会“看到不该看到的东西”。


## 4. 修复目标

本次修复的目标不是“让这两个 probable 变 exact”这么窄。

真正目标是建立一个稳定合同：

1. `stage4` 主路径模型永远只看正文文本
2. 图片相关 JSON 注释永远不进入 prompt
3. 图片 alt、图片路径永远不进入 prompt
4. 本地仍保留完整原始 Markdown，用于：
   - `source_range`
   - `matched_preview.md`
   - `matched_pairs.json`
   - `figure_relpaths`
5. 修复方式不能依赖“识别某些固定图注词”


## 5. 修复原则

### 5.1 不在 prompt 里补“忽略图注”规则

这条必须明确。

不应该采用：

- “遇到图注不要匹配”
- “如果看到示意图/图5-1-15 就降级”
- “如果候选主要来自图片标题就拒绝”

这些都属于把格式经验写死，和 v2 的设计原则冲突。


### 5.2 在代码层建立“模型可见文本合同”

应该采用：

- 本地保留完整原文
- 另外生成一份“模型可见文本”
- 所有模型调用只使用“模型可见文本”

也就是把问题从“提示词策略”改成“输入边界治理”。


### 5.3 `exact/probable` 必须建立在正文证据上

这条也要统一口径。

意思不是去识别“图注”这个词。

而是：

- 如果当前窗口在去掉工程元数据后，只剩下题目尾巴、结构残片、空洞占位
- 那么模型就不应给 `accept_exact`
- 也不应因为局部残片“很像”就给 `accept_probable`
- 正确动作应是 `need_more_question_context` 或 `no_match_yet`

这是对“证据完整性”的要求，不是对“某类词”的规则判断。


## 6. 具体修复方案

### 6.1 引入两套文本视图

在 `MarkdownDocument` 层明确区分：

- `raw_text`
  用于恢复、渲染、图像路径保留、source range 落盘
- `model_text`
  用于主路径 prompt

建议新增统一接口，而不是继续复用现有 `numbered_window_text()`：

- `numbered_model_window_text(start_line, end_line)`
- 或 `window_text(start_line, end_line, mode="model")`


### 6.2 `model_text` 的生成规则

这里强调的是**输入裁剪合同**，不是内容理解规则。

建议如下：

1. HTML JSON 注释行不进入 `model_text`
2. 图片 markdown 行不暴露 alt 和 path
3. 图片行是否保留占位，由实现决定，但只能是无语义的通用占位

例如可以是：

- 空行
- `【插图省略】`

但不能是：

- `![图5-1-15](...)`
- `![第5题题图](...)`
- `anchor_payload.nearby_text=...`

如果保留占位，必须满足：

- 占位不包含书本专有命名
- 占位不包含图片标题
- 占位不包含附近文本摘要
- 占位不能单独成为配对证据


### 6.3 页面与目录元数据继续保留在本地对象里

`page_no`、`outline_id`、`heading_path` 这些结构信息仍然需要保留。

但它们的用途是：

- 构建 `source_range`
- 输出结果
- 本地状态机与人工审阅

不是给模型直接看。

也就是说：

- `MarkdownLine` 可以继续保留 `comment_payload`
- 但 `comment_payload` 不能直接透传到 `prompt_text`


### 6.4 三个模型入口都要切换到 `model_text`

本问题不能只修 `question_match`。

因为当前三个入口都共用了原始窗口文本：

- `question_start_scan`
- `answer_locate`
- `question_match`

统一修法应该是：

- 三处都改为使用“净化后的模型文本窗口”

否则会出现：

- 前缀扫描还在看注释
- 答案边界还在看题图标签
- 习题匹配看的是另一套文本

这样合同仍然是不一致的。


### 6.5 `accept_probable` 的含义要收紧

当前 `accept_probable` 容易把“猜中但证据来自非正文残片”的情况也接住。

修复后应统一为：

- `accept_probable` 仍然允许存在
- 但它必须建立在“当前窗口内已有真实正文候选，只是区分度仍不足”之上

不应再包括：

- 主要证据来自图片元数据
- 主要证据来自工程注释
- 主要证据只剩题目尾部半截

对于这类情况，应该回到：

- `need_more_question_context`
- 或 `no_match_yet`


## 7. 代码落点建议

### 7.1 `code/stage4/models.py`

建议在 `MarkdownDocument` 上新增模型视图接口：

- 负责输出净化后的窗口文本
- 保持原始行号不变
- 不影响 `build_source_range()` 和 `raw_text()`


### 7.2 `code/stage4/parser.py`

这里不一定要大改解析结构。

当前保留 `comment_payload` 是合理的，因为本地仍需要这些元数据。

真正要改的是：

- 增加“这一行给模型看时该是什么文本”的派生逻辑

也就是说：

- `parser` 继续负责采集元数据
- 但不要再默认 `line.text == model_text`


### 7.3 `code/stage4/service.py`

需要替换三处 prompt 输入来源：

- `question_prefix_text`
- `window_text`
- `question_window_text`

统一改为模型视图，而不是原始 markdown 视图。


### 7.4 测试

`tests/test_stage4.py` 至少应补三类测试：

1. 模型窗口文本不包含 HTML JSON 注释
2. 模型窗口文本不包含图片 alt/path/anchor 文本
3. 当窗口只剩图片元数据和题目残片时，匹配器应走 `need_more_question_context` 或 `no_match_yet` 路径，而不是靠这类证据落 `probable`


## 8. 这次问题修复后，预期会发生什么

修复后，`answer_000004`、`answer_000005` 这类样本不一定立刻都变成 `exact`。

这是正常的。

合理预期应该是：

- 模型不再引用图像锚文本当证据
- 如果当前窗口正文证据不足，它会更倾向于要更多上下文
- `probable` 的数量可能先下降
- `need_more_question_context` 可能短期上升

这不是退化，而是把“靠脏证据猜中”纠正为“基于正文证据再判断”。

之后如果要提高召回，应优先靠：

- 更好的窗口扩展策略
- 更合理的补偿区间
- 更清晰的正文证据要求

而不是把图片元数据偷偷送回模型。


## 9. 问题二：`overshot_suspected -> pending` 后没有真正补偿

### 9.1 设计口径

`stage4设计v2.md` 已明确写到：

- `overshot_suspected` 应把答案转入 `pending`
- `pending` 不是终态
- 后续锚点形成后，要在前后锚点之间做“区间补偿”
- 如果补偿成功，再把结果转回 `exact`

也就是说，`pending` 的设计含义是：

- 暂存
- 等后续锚点
- 在受限区间回补

不是“先挂着，跑完再说”。


### 9.2 当前实现

当前 `code/stage4/service.py` 里：

- `overshot_suspected` 会调用 `_move_active_answer_to_pending()`
- `_move_active_answer_to_pending()` 只是在 `record.pending` 里追加一个 `PendingAnswer`
- 主循环后续没有任何“读取 pending 再回补”的逻辑

当前 `PendingAnswer` 数据结构也只有：

- `answer_unit_id`
- `order_index`
- `pending_reason`
- `retry_count`

缺失了补偿真正需要的关键信息，例如：

- 左锚点
- 右锚点
- 待搜索区间
- 最近一次失败区间
- 上次回补决策

因此当前代码的真实语义不是“补偿中”，而是：

- **先挂起，但没有补偿执行器**


### 9.3 真实运行暴露出的风险

本次真跑里已经出现：

- `answer_000010`
- `answer_000011`

它们都在连续 `no_match_yet` 前扫之后进入了 `overshot_suspected -> pending`。

这说明：

- 当前主流程已经会产出 `pending`
- 但因为没有补偿闭环，`pending` 会直接变成系统残留
- 最终只能依赖人工检查，而不是自动恢复

这与 v2 设计不一致。


### 9.4 修复目标

需要把 `pending` 从“列表记录”升级为“可执行补偿任务”。

目标是：

1. `pending` 不是终态，而是等待受限回补的中间态
2. 一旦新的稳定锚点出现，系统要自动判断是否能缩出补偿区间
3. 有补偿区间时，必须触发一次独立的更严格匹配
4. 补偿成功则转 `exact`
5. 补偿失败才保留为 `probable` 或 `unresolved`


### 9.5 具体修复方案

建议分两层做。

第一层：补齐 `pending` 状态信息。

至少补充：

- `left_anchor_pair_id` 或 `left_anchor_order_index`
- `right_anchor_pair_id` 或 `right_anchor_order_index`
- `candidate_question_range`
- `last_retry_reason`
- `retry_count`
- `pending_status`

第二层：新增补偿执行阶段。

触发时机建议为：

1. 新产生一个 `exact` 锚点后
2. 或主循环结束前做一次集中补偿扫描

补偿流程建议：

1. 找出位于两个稳定锚点之间的 `pending`
2. 计算其允许搜索的最小受限区间
3. 用独立 prompt 在该区间做一次更严格匹配
4. 若命中唯一候选，则转 `exact`
5. 若仍不稳，再降到 `probable` 或 `unresolved`


### 9.6 `pending` 回补区间如何收缩

这部分需要明确写成状态机合同，而不是临时经验。

建议区间收缩原则如下：

1. 下界由最近一个已确认 `exact` 的前锚点决定
2. 上界由下一个已确认 `exact` 的后锚点决定
3. 如果只有左锚点，没有右锚点，则上界最多到当前 question cursor 已探索边界
4. 如果只有右锚点，没有左锚点，则下界最多到上一个已确认问题结束位置
5. 如果左右锚点都没有，则不进入补偿，只保留 `pending`

补偿区间内仍然不能全书自由搜索。

必须继续遵守 v2 的约束：

- 不全书回滚
- 不推翻已封口稳定区间
- 只在开放区间内局部重判


### 9.7 验收标准

补偿机制完成后，至少要满足：

1. 出现 `overshot_suspected` 后，不会永远停留在 `pending`
2. 一旦后续锚点形成，系统会自动尝试回补
3. 回补不会破坏已确认 `exact`
4. `match_steps.jsonl` 中能看到独立的补偿轨迹
5. `pending` 数量会随着补偿推进而收敛，而不是只增不减


## 10. 问题三：provider SSE 响应导致 stage4 中断

### 10.1 问题定义

本次真实运行不是因为状态机死循环而终止。

真正的终止原因是：

- provider 成功返回了 SSE 事件流文本
- 客户端把它当成普通 JSON 响应解析
- 抛出 `ResponsesAPIError`
- stage4 进程直接退出

这类问题的危险性很高，因为它会伪装成：

- “偶发模型异常”
- “偶发 provider 波动”

但对长流程来说，本质上属于：

- **稳定性缺陷**


### 10.2 当前运行暴露的现象

本次 stderr 日志中已经出现：

- 成功响应内容是 `event: response.created`
- 后面跟着 `data: {...}`
- 客户端原先直接走 `response.json()`
- 于是 JSON 解码失败

这说明 stage4 对 provider 响应格式的容错还不够稳。


### 10.3 修复目标

需要把“成功响应兼容”从偶发补丁提升为正式合同。

目标是：

1. provider 返回普通 JSON 时，照常解析
2. provider 返回 SSE 文本流时，也能提取最终 payload
3. 只要响应语义上是成功的，就不能让 stage4 因解析方式不同而退出
4. 即使响应格式异常，也要把上下文和错误写清楚，保证可恢复


### 10.4 当前代码状态

当前 `code/GPT/client/responses_client.py` 已经开始引入：

- `_parse_success_payload()`
- `_parse_sse_payload()`

这说明兼容方向已经是对的。

但从修复文档角度，仍应把它正式列为 stage4 的稳定性要求，因为：

- 这不是某一次跑数的临时例外
- 以后任何长流程阶段都可能再次遇到
- 没有测试和验收标准，兼容逻辑很容易回退


### 10.5 建议要求

1. `ResponsesClient` 必须统一接受两类成功响应：
   - 标准 JSON
   - SSE 文本流
2. 当 SSE 中出现多个事件时，应优先抽取最终可解析的完成态 payload
3. 如果只有中间态事件，没有完成态，也要给出明确错误，而不是笼统 JSONDecodeError
4. `last_call_metrics` 里应保留足够上下文，便于定位 provider 兼容问题
5. stage4 使用 `resume` 时，不应因为一次成功响应格式变化而导致整次任务废掉


### 10.6 测试与验收

至少补两类测试：

1. provider 返回普通 JSON，结构化解析正常
2. provider 返回 SSE 文本流，结构化解析同样正常

最好再补一类异常测试：

3. provider 只返回中间态 SSE，没有最终可解析 payload，客户端报错信息要明确


## 11. 本文最终要解决的三件事

本文不再只解决一个问题，而是统一收敛三条修复线：

1. 主路径模型输入误用了图片元数据
2. `overshot_suspected -> pending` 之后缺少真正补偿闭环
3. provider SSE 成功响应会导致长流程中断

三者虽然层级不同，但都直接影响 stage4 的可信运行：

- 第一条影响匹配判据是否干净
- 第二条影响错过题目的可恢复性
- 第三条影响整轮任务能否稳定跑完


## 12. 一句话结论

这次 `stage4` 的修复方向不应只盯着 prompt，而应同时完成三件事：

- **把图片注释、图片标题、图片路径、锚点摘要彻底移出主路径 prompt**
- **把 `pending` 从“挂起列表”升级成真正可执行的区间补偿机制**
- **把 provider SSE 成功响应兼容纳入正式客户端合同，避免长流程中断**
