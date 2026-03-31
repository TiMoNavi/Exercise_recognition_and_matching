# Stage4 设计 v2

## 1. 这版 v2 要修正什么

这版 `stage4` 不再把重点放在“如何导出、如何入库”，而是先把最核心的问题定义清楚：

- 怎样以答案册为主推进双指针
- 怎样在习题册噪音很大的情况下稳定找配对
- 怎样把配对结果落成一份可靠的 `json`
- 怎样同步生成一份可直观看进度的预览 `md`

这版文档明确采用下面这个口径：

- “`1 个答案` 对 `1 个习题`”说的是**主循环当前处理单元的执行方式**
- 不是说原始习题册天然干净
- 也不是说习题册里没有例题、讲解、栏目、变式、杂题
- 更不是说可以从习题侧轻松反推答案

真正的现实前提是：

- 习题册噪音大，容易误识别
- 答案册相对干净，主要由答案与解析组成
- 所以 `stage4` 必须以答案册为主推进，而不是以习题册为主推进


## 2. 阶段目标

`stage4` 的目标是：

1. 读取 `stage3` 产出的两份完整长 Markdown
2. 以答案侧为主锚点，逐个形成“当前答案单元”
3. 围绕“当前答案单元”在习题侧滑窗中寻找真正被它回答的那道题
4. 增量产出结构化配对结果
5. 同步生成一份复制自习题册、且不断插入答案块的预览 Markdown
6. 从设计一开始就支持中断恢复

这版先**不讨论**：

- 数据库导出
- 最终训练数据导出
- 远端会话继承
- 模型侧图片输入

这版只先把“配对阶段本身”设计稳定。


## 3. 输入与输出

### 3.1 输入

输入来自：

- `<workspace>/<book_name>/03_transcription/`

至少需要：

- `stage3_record.json`
- `question_checkpoint.json`
- `answer_checkpoint.json`
- `<book_name>_习题_完整转录.md`
- `<book_name>_答案_完整转录.md`

可选读取但不是主流程硬依赖：

- `figure_assets.json`
- `performance/summary.json`

进入 `stage4` 前必须先校验：

- 输入文件存在
- `run_signature` 一致
- 习题和答案两侧都已经完成 `stage3`
- 两份完整 Markdown 均可读取

### 3.2 输出

`stage4` 先统一落到：

- `<workspace>/<book_name>/05_match/`

v2 最小产物约定：

```text
<workspace>/<book_name>/05_match/
  match_record.json
  match_checkpoint.json
  matched_pairs.json
  matched_preview.md
  match_steps.jsonl
```

各文件职责：

- `match_record.json`
  唯一 canonical source，保存当前全部状态和结果
- `match_checkpoint.json`
  统一断点恢复入口
- `matched_pairs.json`
  供后续使用的配对结果表
- `matched_preview.md`
  复制自习题册原文，并随着主循环推进不断插入答案块，方便整本书直观预览
- `match_steps.jsonl`
  每轮双指针推进、模型判断、异常策略和状态变化的轨迹日志


## 4. 核心原则

### 4.1 答案侧主推进，不反过来

主循环永远先处理答案侧：

1. 先确定“当前答案是什么”
2. 再让习题侧去找“它回答的是哪道题”

而不是：

1. 先在习题册里挑一题
2. 再去猜哪段答案属于它

原因很简单：

- 习题册包含大量噪音
- 习题册中的很多内容根本不是最终要配对的题目主体
- 从噪音更多的一侧主推进，误吸附风险更高

### 4.2 模型只判断当前局部关系

模型不负责：

- 自由全书搜索
- 自由移动双指针
- 维护全局状态
- 决定回退边界

模型只负责回答当前窗口里的局部问题：

- 当前答案窗口里，是否已经形成一个稳定答案单元
- 当前答案单元在当前习题窗口里，是否存在真正对应的题目
- 当前更像没找到、找过头、歧义、类型不对，还是上下文不足

双指针推进、回退、补偿、落盘、恢复，全部由本地状态机负责。

### 4.3 不把规则写死

下面这些都可以作为弱线索，但**不能写成僵硬规则**：

- 题号
- 标题
- 栏目名
- 分组名
- 页码标签
- “知识点”“能力点”之类局部标签

因为书很多，格式差异极大，任何单一本书里有效的规则，换一本书就可能失效。

因此本地代码不维护“固定打分表”，而是只维护：

- 窗口范围
- 状态机
- 顺序约束
- 回退和补偿机制

真正的“是不是同一道题”，由模型根据窗口内原始文本整体判断。

### 4.4 真正的判据不是“相似”，而是“在回答同一道题”

`stage4` 判断的不是：

- 两段文本是否相似
- 是否同一知识点
- 是否同一题型
- 是否选项相同

真正要判断的是：

- 这段答案/解析是不是本来就在回答当前窗口中的某一道具体题

最直接的可操作化标准是：

- 如果把这段答案直接插到某道题后面，人会不会自然觉得“这就是这题的答案”

如果多个候选都像，必须进一步做“解题校验”：

1. 暂时忽略给定答案
2. 独立概括候选题目的结论或关键推理
3. 再比较当前答案究竟更像在回答哪一道题

如果仍然不稳，就不能硬配。

### 4.5 模型输入只带文本，不带图片

`stage4` 的模型调用默认只带文本，不带图片。

原因：

- 每轮都带图成本太高
- 绝大部分轮次并不需要图像参与判断
- 配对主路径应尽量轻量

因此：

- 习题和答案中的图片只在最终结果里保留
- 图片信息在本地作为元数据保存
- 不进入主路径 prompt

### 4.6 最终结果中的图片路径必须是相对路径

最终输出结果如果引用图片，只能保留相对路径，不能写绝对路径。

路径约束：

- `matched_pairs.json` 中保存相对路径
- `matched_preview.md` 中插入的图片链接也必须是相对路径
- 路径基准以 `05_match/` 输出目录为准

例如：

- 若原图位于 `03_transcription/figures/answer/page_0152_0002.png`
- 那么 `05_match/matched_preview.md` 中应写成类似 `../03_transcription/figures/answer/page_0152_0002.png`

而不是：

- `D:\...`


## 5. 源文定位合同

这版 v2 不引入额外的 `block` 设计，也不要求预先把整本书切成固定 `QuestionSpan`。

因为当前输入就是两份完整 Markdown，`stage4` 必须直接在这个输入现实上工作。

因此，v2 采用“原始 Markdown 行区间 + 局部锚点摘要”的方式定位。

### 5.1 `source_range`

对答案和习题两侧，统一定义：

```json
{
  "source_md": "03_transcription/教材完全解读高中物理人教版必修2_习题_完整转录.md",
  "start_line": 120,
  "end_line": 134,
  "start_page_no": 18,
  "end_page_no": 18,
  "heading_path": ["第五章 抛体运动", "第1节 曲线运动", "A 基础训练"],
  "excerpt_head": "**2** 2020·深圳期末·知识点2",
  "excerpt_tail": "如图5-1-14所示..."
}
```

说明：

- `source_md` 使用相对路径
- `start_line/end_line` 以原始长 Markdown 为准
- `heading_path` 只允许使用 Markdown 中真实存在的 `H1/H2/H3/H4`
- `excerpt_head/excerpt_tail` 只用于人类审阅和恢复校验

### 5.2 为什么用“行区间 + 摘要”

因为 v2 的前提是：

- 不额外引入独立的块系统
- 不要求事先固化整本题目切片
- 仍然需要一个可恢复、可审阅、可插入答案的定位方式

所以行区间是当前最直接、最贴近输入现实的方案。

这要求一个前提：

- `stage4` 运行期间，`03_transcription` 下的原始 Markdown 被视为只读，不被原地改写

预览文档会改，原始源文不改。


## 6. 运行时核心对象

### 6.1 当前答案单元 `active_answer_unit`

主循环每次只处理一个当前答案单元。

建议结构：

```json
{
  "answer_unit_id": "answer_000123",
  "order_index": 123,
  "raw_label": "4",
  "answer_excerpt": "A，D",
  "analysis_excerpt": "人的实际运动为合运动...",
  "source_range": {},
  "figure_relpaths": [],
  "unit_confidence": 0.0,
  "boundary_confidence": 0.0
}
```

说明：

- `raw_label` 可以保留原始题号或标签
- `figure_relpaths` 只做结果保留，不进入模型输入
- `source_range` 指向答案原文中的行区间

### 6.2 当前习题窗口 `question_window`

习题窗口不是预切题库，只是当前局部滑窗。

建议结构：

```json
{
  "window_id": "qwin_000087",
  "source_md": "03_transcription/xxx_习题_完整转录.md",
  "start_line": 420,
  "end_line": 482,
  "page_no_hint": 37,
  "heading_path": ["第五章", "第1节", "A 基础训练"],
  "raw_text": "..."
}
```

### 6.3 已确认锚点 `confirmed_anchor`

每当形成一个稳定 `exact` 配对，就记一个锚点。

建议结构：

```json
{
  "answer_unit_id": "answer_000123",
  "question_match_id": "match_000123",
  "answer_order_index": 123,
  "question_source_range": {},
  "status": "exact"
}
```

### 6.4 未决答案 `pending_answers`

被怀疑找过头、或暂时无法稳定确认的答案，不立即丢弃，而是进入 `pending_answers`。

建议结构：

```json
{
  "answer_unit_id": "answer_000124",
  "order_index": 124,
  "pending_reason": "overshot_suspected",
  "left_anchor_answer_index": 123,
  "right_anchor_answer_index": null,
  "question_search_range": null,
  "retry_count": 1
}
```


## 7. 主状态机

### 7.1 需要维护的状态

至少维护：

- `run_signature`
- `answer_cursor`
- `question_cursor`
- `active_answer_unit_id`
- `active_answer_status`
- `answer_window_range`
- `question_window_range`
- `pending_answers`
- `confirmed_anchors`
- `pointer_history`
- `warnings`
- `started_at`
- `updated_at`
- `finished`

其中：

- `answer_cursor`
  当前答案册主指针位置
- `question_cursor`
  当前习题册探测指针位置
- `pointer_history`
  最近几步的停留位置，用于局部回退

### 7.2 主循环固定顺序

每轮按下面顺序执行：

1. 读取当前答案预选区域
2. 让答案侧模型判断是否已形成一个稳定的当前答案单元
3. 若未形成，则扩答案窗口
4. 若已形成，则把该答案单元作为唯一上游输入
5. 从当前习题指针开始拉取一段习题上下文
6. 让习题侧模型判断当前窗口里是否存在真正被该答案回答的题
7. 根据模型返回结果选择策略
8. 更新状态
9. 立即落盘


## 8. 双指针工作方式

### 8.1 答案指针是主指针

答案指针负责：

- 决定当前轮到底在处理哪一个答案
- 保证主循环始终围绕“当前答案”展开

在当前答案没有得到明确处理结果前，答案主指针不能随便跳到很后面。

### 8.2 习题指针是探测指针

习题指针负责：

- 从当前起点向前扫描局部上下文
- 围绕当前答案寻找真正被其回答的题

习题指针允许比答案指针更频繁地向前探测，但不允许脱离当前答案自由全书搜索。

### 8.3 为什么不反过来

因为习题册里有：

- 例题
- 变式
- 栏目说明
- 讲解段落
- 分组标题
- 各种非目标正文

从习题侧主推进，很容易先吸到假目标；而从答案侧主推进，至少主循环当前要找的东西更明确。


## 9. 单轮模型调用合同

### 9.1 答案侧判断

答案侧模型的任务只有一个：

- 从当前答案预选区域中，找出离当前答案指针最近、且边界足够稳定的一个答案单元

允许决策：

- `candidate_ready`
- `need_more_answer_context`
- `weak_boundary`
- `at_end`

建议输出：

```json
{
  "decision": "candidate_ready",
  "candidate": {
    "raw_label": "4",
    "answer_excerpt": "A，D",
    "analysis_excerpt": "人的实际运动为合运动...",
    "source_range": {},
    "unit_confidence": 0.93,
    "boundary_confidence": 0.88
  },
  "consumed_range": {},
  "reason": "",
  "warnings": []
}
```

### 9.2 习题侧判断

习题侧模型只判断当前答案和当前习题窗口之间的关系。

允许决策：

- `accept_exact`
- `accept_probable`
- `no_match_yet`
- `overshot_suspected`
- `wrong_candidate_kind`
- `ambiguous`
- `need_more_question_context`

建议输出：

```json
{
  "decision": "accept_exact",
  "matched_range": {},
  "candidate_kind": "exercise",
  "confidence": 0.91,
  "score_gap": 0.22,
  "reason": "",
  "evidence": [],
  "suspicion_flags": []
}
```

这里必须强调：

- `reason` 不能写成“题号相同，所以匹配”
- `reason` 也不能写成“属于同一知识点，所以匹配”
- 如果是依靠“解题校验”区分开的，要明确说明独立概括出的题目结论为何与当前答案对应


## 10. 异常策略

### 10.1 正常命中

触发条件：

- 当前窗口存在唯一最佳候选
- 置信度和分差达到自动接受阈值
- 不违反当前顺序

动作：

- 生成 `exact`
- 写入 `matched_pairs.json`
- 更新 `match_record.json`
- 在 `matched_preview.md` 中插入答案块
- 推进答案指针
- 推进习题指针

### 10.2 当前窗口没找到

触发条件：

- 习题侧返回 `no_match_yet`

动作：

- 保持当前答案不变
- 前移习题指针
- 继续取下一段习题上下文

### 10.3 答案上下文不够

触发条件：

- 答案侧返回 `need_more_answer_context` 或 `weak_boundary`

动作：

- 扩答案窗口
- 暂不进入习题匹配

### 10.4 习题上下文不够

触发条件：

- 习题侧返回 `need_more_question_context`

动作：

- 扩习题窗口
- 不推进答案主指针

### 10.5 找错了或误吸附了噪音

触发条件：

- 返回 `wrong_candidate_kind`
- 或后续锚点证明当前窗口里的命中破坏了整体顺序

动作：

- 不接受当前命中
- 记录到步骤日志
- 继续前扫或触发局部回退

### 10.6 找过头了

触发条件：

- 习题侧返回 `overshot_suspected`

动作：

- 将当前答案转入 `pending_answers`
- 允许答案主循环继续处理下一个答案
- 等待后续锚点形成后再回补

### 10.7 多个候选都像

触发条件：

- 习题侧返回 `ambiguous`
- 或 `accept_probable`

动作：

- 不直接纳入 `exact`
- 先进入低置信状态
- 等后续锚点或补偿区间再次判断


## 11. 回退与补偿机制

### 11.1 回退机制

回退不是默认行为，而是异常情况下的局部修复行为。

需要维护：

- 最近几步的指针位置
- 最近几次窗口范围
- 最近几个未封口结果

回退触发场景：

- 找错了
- 误把例题或讲解当成目标习题
- 后续高置信锚点与前面结果冲突

回退原则：

- 只在开放区间内回退
- 不全书回滚
- 不推翻已封口的稳定区间

### 11.2 补偿机制

补偿机制是 `stage4` 的关键。

原理：

- 配对整体是有序的
- 如果 `答案3` 和 `答案5` 的位置已经稳定
- 那么中间丢失的 `答案4`，其真正对应题目一定落在两者之间的受限区间内

因此必须有“区间补偿”：

1. 当某个答案进入 `pending`
2. 后面又形成新的稳定锚点
3. 则把该 `pending answer` 的搜索区间强制收缩到前后锚点之间
4. 在这个受限区间里重新做一次更严格的匹配

补偿后：

- 若找到唯一最佳配对，则转成 `exact`
- 若仍不稳定，则保留为 `probable` 或 `unresolved`

这一步非常重要，因为它能救回那些在正常前扫流程里被错过的中间答案。


## 12. 结果文件设计

### 12.1 `matched_pairs.json`

这是后续最关键的配对结果表。

建议结构：

```json
[
  {
    "pair_id": "pair_000123",
    "order_index": 123,
    "status": "exact",
    "answer": {
      "answer_unit_id": "answer_000123",
      "raw_label": "4",
      "answer_excerpt": "A，D",
      "analysis_excerpt": "人的实际运动为合运动...",
      "source_range": {},
      "figure_relpaths": [
        "../03_transcription/figures/answer/page_0152_0002.png"
      ]
    },
    "question": {
      "source_range": {},
      "question_excerpt": "**4** 2020·九江检测·能力点2 ...",
      "figure_relpaths": [
        "../03_transcription/figures/question/page_0037_0001.png"
      ]
    },
    "match": {
      "confidence": 0.91,
      "score_gap": 0.22,
      "decision": "accept_exact",
      "reason": "",
      "evidence": []
    }
  }
]
```

约束：

- 图片只保留相对路径
- `source_range` 使用行区间和标题路径
- `status` 至少支持 `exact`、`probable`、`unresolved`

### 12.2 `matched_preview.md`

它不是 canonical source。

它只是为了让人可以直接翻整本书，看双指针推进到了哪里。

生成方式：

1. 复制习题原始 Markdown 的结构
2. 在命中的题目位置插入答案块
3. 每次根据 `match_record.json` 重建写回

不能采用：

- 命中一个就简单拼接追加

因为：

- 后续可能回退
- 可能补偿
- 可能撤销低置信结果

建议插入块形态：

```md
<!-- stage4_match: {"pair_id":"pair_000123","status":"exact","confidence":0.91} -->
> [答案匹配]
> 状态：exact
> 题号：4
> 答案：A，D
> 解析摘要：人的实际运动为合运动...
> 图片：
> ![第5题题图](../03_transcription/figures/answer/page_0152_0002.png)
```


## 13. 断点续接

### 13.1 统一 checkpoint

只保留一个统一断点文件：

- `match_checkpoint.json`

### 13.2 最小恢复字段

至少包括：

- `run_signature`
- `answer_cursor`
- `question_cursor`
- `active_answer_unit_id`
- `active_answer_status`
- `answer_window_range`
- `question_window_range`
- `pending_answers`
- `confirmed_anchors`
- `pointer_history`
- `updated_at`
- `finished`

### 13.3 恢复规则

恢复时按固定顺序：

1. 校验 `run_signature`
2. 读取 `match_record.json`
3. 读取 `match_checkpoint.json`
4. 恢复答案窗口、习题窗口和当前活动答案
5. 从最近稳定状态继续，而不是从头重跑

### 13.4 落盘规则

必须遵守：

- 每次稳定状态变化后立即落盘
- 先写临时文件，再原子替换
- `match_record.json` 和 `match_checkpoint.json` 保持一致
- `matched_preview.md` 始终由当前 `match_record.json` 重建


## 14. v2 的最终定稿结论

这版 `stage4` 应以以下原则定稿：

1. 主循环以答案册为主推进，不以习题册为主推进。
2. “1答案对1习题”是当前执行单元的处理口径，不是对原始数据纯净度的误判。
3. 习题册噪音大，所以习题侧只作为围绕当前答案的局部探测窗口。
4. 本地不写死题号、目录、分组等规则，只维护窗口、顺序、回退和补偿。
5. 真正判据不是“相似”，而是“这段答案是否真的在回答这道题”。
6. 主路径模型输入只带文本，不带图片。
7. 图片只在最终结果中保留，而且只允许相对路径。
8. 这版先只产出 `json` 配对表和预览 `md`，先不展开导出与入库。
9. `match_record.json` 是唯一真相源，`matched_preview.md` 只是派生产物。
10. 整个阶段从一开始就支持断点续接、局部回退和区间补偿。

如果这版方向确认，后续再继续细化：

- prompt 文本合同
- 自动接受阈值
- 回退边界
- `probable` 与 `unresolved` 的具体转移规则
- 结果文件的最终字段冻结
