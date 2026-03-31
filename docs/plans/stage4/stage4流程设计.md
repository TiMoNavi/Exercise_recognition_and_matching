这一阶段的目的，是把两本书的长md文档，一本习题册文档，一本答案册文档，一一对应匹配，产出习题——答案解析的有序对

输入：我们得到了整本转出来的长习题册md文档，答案册md文档

核心思路：

我们需要明确一个前提：不管目录多复杂，大模型识别图片丢失的信息多随机，教辅的结构和文本如何变化，有两个关键内容是不变的：

1.习题册和答案是一一对应的

2.习题册和答案是有序的

因此我们可以设计出一套形如“滑窗”的工作流

和双指针的对应方式

什么是双指针：

一个指针指向答案册，一个指针指向习题册，大模型就像在两本书直接之间对照阅读一样，移动指针

其中答案册为主指针，因为答案册通常更“干净”，习题册混杂着大量的讲解例题等，但是答案册是“干净”的，答案册必然能在习题册中找到对应，但是习题册不能保证在答案册中找到对应

为简化操作，方便人类观察, 我们复制一个新习题册文档， 匹配到的习题的答案，直接打上记号，插入习题md文档中，这样我们就能得到一个习题册里面直接出现答案的整本书（仅供我预览）

方便入数据库：

执行过程中直接把习题——答案对取出来，入库，不用等到全部转录完一次性入库

我们使用滑窗机制：

固定少量的提示词，让文章上下文先进先出，增量产出匹配的有序对。

固定上下文：系统提示词

变化上下文：

滑窗上下文：当前指针位置附近的转录文本

每轮执行操作：

到了精彩的部分，双指针移动对应，用于把答案和习题匹配

流程是这样的：

正常流程：

答案页指向第一题，习题页寻找这个答案对应的习题，直到找到，大模型执行插入操作

答案页指针移动到下一题，习题页从上一题为起点寻找下一题，直到找到，大模型执行插入操作

以此类推，直到对应出所有习题和答案

异常流程1：因为判断失误错过了

答案页指向第三题，习题页因为判断失误，错过了，一直没找到，向后走

到达一定上限，回退。跳过

答案页指向第四题，同理判断失误错过向后走

上限回退

答案页指向第五题，习题页从第三题判断失误的地方开始遍历，找到了

这说明3 4在这之间，开始在这之间加推理强度重点二次检查

如果没找到，丢弃

找到了采用

异常流程2：错误把无关内容当成习题判断对了

无关内容在真实习题前：

无关内容在真实习题后：

异常流程3：错误把之后其他习题当成这个题判断对了

其他习题在真实习题前：

其他习题在真实习题后：

异常流程4：

类似的，无异常扫完一本书的时间复杂度仅为O（2n)，并且高效利用上下文， 大模型调用小

第四轮，对带了习题-答案匹配标记的md文档进行导出，结合目录层级，入数据库

# Stage4 流程设计

## 1. 阶段目标

`stage4` 的目标不是“先把答案整本切完，再去习题侧做一次性匹配”，也不是“直接拿两份长 Markdown 全书自由搜索硬对”。


stage4的输入，形如：

D:\AI\AI+high school homework\PDF_conversition\workspace_stage3_demo10\教材完全解读高中物理人教版必修2\03_transcription\教材完全解读高中物理人教版必修2_习题_完整转录.md  D:\AI\AI+high school homework\PDF_conversition\workspace_stage3_demo10\教材完全解读高中物理人教版必修2\03_transcription\教材完全解读高中物理人教版必修2_答案_完整转录.md


这一阶段的正确定位是：

1. 它是 `stage3` 之后的后处理批处理阶段。
2. 它直接消费两份完整长 Markdown 和已有 checkpoint/record。
3. 它以答案侧为主锚点，驱动双侧滑窗联动匹配。
4. 它把结构化匹配结果落到 `<workspace>/<book_name>/05_match/`。
5. 它从设计开始就支持突然中断后的断点续接。

这一阶段最终要解决的是：

- 在答案册相对更干净、习题册噪音更多的前提下，优先确定“当前答案是什么”。
- 再围绕当前答案，在习题原始 Markdown 的局部窗口里探测唯一最佳匹配。
- 对没找到、找过头、找错、候选类型不对、多候选歧义等异常情况，给出可回退、可撤销、可恢复的本地策略。
- 让 `match_record.json` 成为唯一真相源，同时持续生成可审阅的 `matched_preview.md`。

## 2. 核心原则

### 2.1 答案侧是主锚点

`stage4` 的主指针在答案侧。

原因不是“答案一定不会错”，而是相较于习题册中大量的例题、讲解、变式、栏目标题和噪音段，答案册通常更接近实际需要匹配的目标对象。

因此主循环必须遵守：

- 先确认当前答案窗口里是否已经形成一个可用的答案单元。
- 再拿这个当前答案单元去习题窗口探测。
- 习题侧不能反过来主导全局推进。

### 2.2 双侧都采用滑窗

答案侧和习题侧都不是一次性全量解析完成后再使用，而是在主循环中按当前状态缓慢推进，类似双指针

- 答案窗口负责确认当前活动答案单元。
- 习题窗口负责围绕当前答案做局部探测。
- 两侧都允许扩窗、停住、回看和在受限区间内回退。

### 2.3 模型只判断当前窗口关系

模型不负责自由移动双指针，也不负责决定全书搜索路径。

模型只负责回答当前窗口里的局部问题，例如：

- 当前答案窗口里是否已经形成一个稳定答案单元。
- 当前答案在当前习题窗口里是否有唯一最佳匹配。
- 当前更像没找到、找过头、候选类型不对，还是多个候选都像。

所有指针推进、异常处理、回退和断点续接都由本地状态机驱动。

### 2.4 宁可漏配，不可错配

自动接受的前提必须足够严格：

- 必须满足局部唯一最佳。
- 必须满足足够的置信度和分差。
- 必须不破坏当前单调顺序。
- 必须不与已封口区间冲突。

否则只能降级成 `probable` 或 `unresolved`，不能硬塞进 `exact`。

### 2.5 结果增量落盘，支持恢复

这一阶段不能等整本书跑完再一次性写结果。

每次稳定状态变化后，都要立即刷新：

- `match_record.json`
- `match_checkpoint.json`
- `matched_preview.md`
- `probable_matches.md`
- `unresolved_answers.md`
- `matched_pairs.jsonl`

这样任务中断后才能真正恢复，而不是回到起点。

### 2.6 关键定义词典

这一部分必须在文档里明确写死，避免后续不同模块、不同提示词、不同实现人对同一概念理解不一致。

- `answer_window`
  当前答案长 Markdown 中送给模型判断的一段连续窗口文本。它是运行时窗口，不是完整答案集。
- `question_window`
  当前习题长 Markdown 中送给模型探测的一段连续窗口文本。它是运行时窗口，不是全书预切候选集。
- `active_answer_unit`
  当前主循环正在处理的答案单元。它是习题侧匹配的唯一上游对象。
- `candidate_ready`
  指答案窗口中已经形成一个可以进入习题匹配的答案单元，不代表这个答案已经匹配成功。
- `matched_range`
  当前命中或可疑命中的习题原文范围，用于插入答案、撤销重算和断点恢复。
- `exact`
  满足唯一最佳、置信度充足、分差充足、顺序不冲突、范围未复用的自动接受匹配。
- `probable`
  有一定匹配可能，但不足以自动接受，必须进入人工复核或等待后续锚点再判断。
- `unresolved`
  经过扩窗、前扫、回补和回退后仍无法稳定确定的答案或匹配结果。
- `confirmed_anchor`
  高置信且已稳定的 `exact` 匹配点，用于限定后续回补和封口边界。
- `unsealed_interval`
  当前允许撤销、回补、重算的开放区间。已封口区间默认不能被普通前扫逻辑回滚。
- `pending_answers`
  暂时无法确定、需要等待后续锚点或局部回补的答案单元集合。
- `overshot_suspected`
  不是“确认找过头”，而是“当前更像已经错过目标，需要挂起当前答案并等待后续锚点验证”的状态。
- `wrong_candidate_kind`
  当前最佳候选虽然相似，但更像例题、讲解、分组标题、栏目标题等，不允许直接进入 `exact`。
- `consumed_question_ranges`
  已经被稳定匹配占用的习题原文范围，后续自动匹配默认不得重复使用。
- `stable_state`
  一次可安全落盘并可恢复的状态点。只有达到稳定状态，才刷新 canonical record 和审阅产物。

### 2.7 可信来源与非可信来源

这一部分必须明确，否则后续提示词和策略会把弱信号误当成硬锚点。

可信来源：

- 习题侧 Markdown 中显式成型的 `H1/H2/H3/H4` 标题。
- 习题正文中可定位的题号顺序和题干原文。
- 当前答案单元中的答案选项、解析语义、显式题号、图号、变量名、对象名。
- 已确认锚点之间的单调区间约束。

非可信来源：

- 答案侧的目录、分组标题、栏目标题。
- 答案侧的 `heading_path`、`section_label` 一类标题路径信息。
- 习题侧的图注、目录注释、栏目说明、图片占位文本。

硬规则：

- 答案侧标题只能作为弱上下文查看，不能作为定位依据、推进依据、自动接受理由或找过头判断依据。
- 习题侧只有 Markdown 中明确存在的 `H1/H2/H3/H4` 标题，才能作为可信结构锚点。
- 任何一次 `exact` 接受，都不能把“答案侧也写了同样标题”当成主要理由。

## 3. 输入输出与 `05_match` 文件合同

### 3.1 输入

输入来自：

- `<workspace>/<book_name>/03_transcription/`

至少需要：

- `stage3_record.json`
- `question_checkpoint.json`
- `answer_checkpoint.json`
- `<book_name>_习题_完整转录.md`
- `<book_name>_答案_完整转录.md`

这些输入在进入 `stage4` 前要先校验：

- 输入文件存在。
- `run_signature` 一致。
- 问题侧和答案侧都已经完成 `stage3` 的完整长文产出。

### 3.2 输出目录

`stage4` 的所有产物统一落在：

- `<workspace>/<book_name>/05_match/`

不要再落到 `04_matching`。

### 3.3 `05_match` 目录合同

```text
<workspace>/<book_name>/05_match/
  match_record.json
  match_checkpoint.json
  answer_units.jsonl
  matched_preview.md
  probable_matches.md
  unresolved_answers.md
  matched_pairs.jsonl
  match_steps.jsonl
  performance/
    summary.json
```

各文件职责如下：

- `match_record.json`：唯一 canonical source。
- `match_checkpoint.json`：统一断点状态。
- `answer_units.jsonl`：主循环中增量确认的答案单元记录。
- `matched_preview.md`：复制习题原文并插入答案，供人工审阅。
- `probable_matches.md`：低置信待审匹配。
- `unresolved_answers.md`：最终未解决答案列表。
- `matched_pairs.jsonl`：只导出 `exact`。
- `match_steps.jsonl`：逐轮主循环轨迹，用于排错和复盘。
- `performance/summary.json`：阶段统计结果。

## 4. 主循环总控设计

### 4.1 总控定位

`stage4` 由一个总控流程统一调度，不再拆成“先答案切分，再习题匹配”的两个业务阶段。

总控只做五类事：

- 驱动答案窗口和习题窗口。
- 调用答案侧模型判断和习题侧模型判断。
- 根据当前决策选择一个明确的异常策略或正常命中策略。
- 更新主状态。
- 刷新落盘文件。

### 4.2 主循环固定顺序

每轮循环都按同一顺序执行：

1. 读取当前答案窗口。
2. 判断当前答案窗口是否已形成“当前答案单元”。
3. 若答案单元未稳定，则扩答案窗或保留原地。
4. 若答案单元已稳定，则拿它去当前习题窗口探测。
5. 根据探测结果选择一个策略。
6. 更新状态。
7. 立即刷新 `match_record.json`、`match_checkpoint.json` 和审阅产物。

### 4.3 主状态

主状态至少维护：

- `run_signature`
- `answer_cursor`
- `question_cursor`
- `active_answer_unit_id`
- `active_answer_status`
- `last_confirmed_answer_idx`
- `last_confirmed_question_anchor`
- `pending_answers`
- `consumed_question_ranges`
- `unsealed_interval`
- `warnings`
- `started_at`
- `updated_at`
- `finished`

状态含义如下：

- `answer_cursor`：答案长 Markdown 当前滑窗起点。
- `question_cursor`：习题长 Markdown 当前滑窗起点。
- `active_answer_unit_id`：当前正在处理的答案单元。
- `active_answer_status`：当前答案单元状态，例如 `building`、`ready`、`matched`、`pending`、`unresolved`。
- `pending_answers`：疑似找过头或等待后续锚点回补的答案集合。
- `consumed_question_ranges`：已被消费的习题文本范围，防止重复吸附。
- `unsealed_interval`：允许回退和重算的开放区间。

### 4.4 主循环结束条件

主循环满足以下任一条件时结束：

- 答案侧返回 `at_end`，且没有未决 `pending_answers`。
- 答案侧到达文档末尾，所有未决答案都已转入 `unresolved`。
- 任务被中断，但当前状态已经完整落盘。

## 5. 答案侧滑窗设计

### 5.1 定位

答案侧不是前置“切分阶段”，而是主循环中的“答案窗口管理”。

它的目标不是一次性产出整本 `AnswerUnit` 列表，而是不断回答：

- 当前窗口里是否已经形成一个可用答案单元。
- 当前答案边界是否稳定。
- 还需要多少答案上下文。
- 本轮答案窗口实际消耗到了哪里。

### 5.2 当前答案单元

主循环中存在一个“当前活动答案单元”，它是当前轮习题匹配的唯一上游。

建议字段：

- `answer_unit_id`
- `order_index`
- `page_no`
- `raw_label`
- `page_ref_raw`
- `raw_text`
- `answer_md`
- `analysis_md`
- `text_signature`
- `source_range`
- `unit_confidence`
- `boundary_confidence`

说明：

- `source_range` 指答案长 Markdown 中当前答案单元的原始范围。
- `unit_confidence` 反映“这是不是一个完整答案单元”的置信度。
- `boundary_confidence` 反映“边界是否稳定”的置信度。
- `answer_md` 和 `analysis_md` 在 v1 可以允许较粗拆分，但字段需要预留。
- 答案侧的目录、分组标题、`heading_path`、`section_label` 不纳入可信字段，不参与匹配和状态推进。

### 5.3 答案窗口推进原则

答案侧推进规则必须写死：

- 未形成稳定答案单元前，不允许推进答案主指针到下一单元。
- 当前答案单元若只是不够完整，优先扩答案窗，不得跳过。
- 当前答案单元一旦被确认并完成本轮匹配处理，答案窗口才允许向后缓慢推进。
- 答案窗口的推进速度必须受主循环约束，不能脱离习题侧单独向前跑完整本书。

### 5.4 答案侧模型判断结果

答案侧每轮模型调用统一返回：

- `decision`
- `candidate`
- `consumed_range`
- `reason`
- `warnings`

其中 `decision` 只允许：

- `candidate_ready`
- `need_more_answer_context`
- `weak_boundary`
- `at_end`

对应含义：

- `candidate_ready`：当前窗口已形成可用答案单元。
- `need_more_answer_context`：需要继续扩答案窗。
- `weak_boundary`：答案边界模糊，当前不能稳定推进。
- `at_end`：答案文档已处理到结尾。

### 5.5 `answer_units.jsonl`

`answer_units.jsonl` 需要保留，但它的定位已经改变：

- 它不是匹配前必须完整产出的前置文件。
- 它是主循环中增量写入的答案单元记录。
- 它服务于恢复、复盘和单独排查答案侧窗口推进问题。

每当某个答案单元达到 `candidate_ready`，就立即将其写入 `answer_units.jsonl`。

## 6. 习题侧滑窗设计

### 6.1 直接扫原始 Markdown

习题侧不再要求先全量切出 `QuestionSpan`。

这一侧的工作方式是：

- 在原始习题长 Markdown 上维护当前滑窗。
- 用页边界和习题 Markdown 中显式存在的 `H1/H2/H3/H4` 标题辅助窗口定位。
- 把当前答案单元投到当前习题窗口中做局部探测。

也就是说，习题侧的候选范围是运行时窗口，不是预先固化的全书候选列表。

### 6.2 习题窗口最小信息

尽管不预先切 `QuestionSpan`，习题窗口仍然需要保留最小定位信息：

- `page_no`
- `heading_path`
- `start_anchor`
- `end_anchor`
- `raw_excerpt`

这些字段的作用是：

- 让模型明确当前探测范围。
- 让本地代码记录命中的具体位置。
- 让 `matched_preview.md` 能在正确位置插入答案块。
- 让后续回退和撤销时能回到原始位置。

其中：

- `heading_path` 只允许来自习题 Markdown 里真实存在的 `H1/H2/H3/H4` 标题。
- 图注、目录注释、图片占位、栏目说明不进入可信 `heading_path`。

### 6.3 习题侧判断目标

习题侧每轮只回答当前答案与当前窗口之间的关系：

- 当前窗口里有没有唯一最佳匹配。
- 当前更像是还没找到。
- 当前更像是窗口已经找过头。
- 当前最佳候选是不是例题、讲解、分组标题等错误类型。
- 当前是不是多个候选都很像，不能自动接受。

### 6.4 命中结果最小结构

每次成功命中或可疑命中，都必须记录：

- `matched_range`
- `page_no`
- `heading_path`
- `start_anchor`
- `end_anchor`
- `confidence`
- `score_gap`
- `reason`
- `evidence`

这样后续无论是插入答案、撤销匹配还是重跑局部区间，都有足够的信息定位。

### 6.5 匹配判断方式

这里不再设计“强信号/中等信号/证据优先级”一类本地规则。

原因是：

- 教材来源很多，命名、分组、题号样式、答案写法差异很大。
- 同一种局部特征在不同书里可靠性差异很大。
- 把这些特征写成本地打分规则，后续很容易被大量特例击穿。

因此这一阶段的匹配判断原则改成：

- 本地代码只负责控制双侧窗口、状态机、异常策略、回退和落盘。
- 大模型直接读取当前答案窗口和当前习题窗口的原始文本。
- 是否命中、是否歧义、是否找过头，主要由大模型基于整体语义理解给出结论。

本地仍然保留的约束只有两类：

- 结构约束：例如当前窗口范围、已确认锚点区间、已消费范围、习题侧 `H1/H2/H3/H4` 标题锚点。
- 状态约束：例如不能复用已消费区间、不能越过已封口区间、断点恢复后必须延续已有状态。

也就是说：

- 题号、选项、图号、变量名、对象名、局部关键词都可以作为输入文本的一部分交给模型理解。
- 但本地不再把它们固化成“第一层证据”“第二层证据”这类规则表。
- `exact`、`probable`、`unresolved` 的分级仍然保留，但具体判断更多依赖模型输出，而不是本地证据打分。

这里还要把“配对”这个词定义清楚：

- 模型判断的不是“两段文本是否相似”。
- 模型判断的也不是“它们是否属于同一知识点”。
- 模型真正要判断的是：这段答案/解析是否本来就在回答当前习题窗口中的某一道具体题目。
- 可操作化的检验方式是：如果把这段答案直接插到某道题后面，人会不会自然觉得“这就是这题的答案”。

下面这些情况都不算正式配对：

- 只是同一知识点。
- 只是同一题型。
- 只是选项一样。
- 只是几个关键词相似。
- 更像是在回答另一道很像的题。

因此，习题侧的判断顺序在文档中要明确写成：

1. 先做“同题疑似”判断，而不是先做“知识点相关”判断。
2. 如果当前窗口里只有一个候选明显最像被这段答案回答，可以进入 `accept_exact` 或 `accept_probable` 判定。
3. 如果多个候选都像，或者窗口内存在明显冲突，模型要先做一次“解题校验”：先暂时忽略给定答案，独立概括候选题目的结论或关键推理，再比较这个独立结论和当前答案是否真的在回答同一个问题。
4. 如果做完这一步仍然不稳，就返回 `ambiguous`、`probable` 或 `pending`，而不是硬配。

## 7. 单轮模型调用合同

### 7.1 答案侧模型调用

答案侧模型调用输入：

- 当前答案窗口文本
- 当前窗口的页号和标题路径
- 上一个已确认答案单元摘要
- 最近一个已确认锚点摘要

答案侧模型调用输出：

- `candidate_ready`
- `need_more_answer_context`
- `weak_boundary`
- `at_end`

以及辅助字段：

- `candidate`
- `consumed_range`
- `reason`
- `warnings`

### 7.2 习题侧模型调用

习题侧模型调用输入：

- 当前答案单元
- 当前习题窗口文本
- 当前习题窗口定位信息
- 上一个已确认锚点摘要
- 当前异常模式标记

习题侧模型调用输出：

- `accept_exact`
- `accept_probable`
- `no_match_yet`
- `overshot_suspected`
- `wrong_candidate_kind`
- `ambiguous`
- `need_more_question_context`

以及辅助字段：

- `matched_range`
- `confidence`
- `score_gap`
- `reason`
- `evidence`
- `suspicion_flags`

### 7.3 模型职责边界

文档中必须明确：

- 模型只负责判断当前窗口关系。
- 模型不负责自由移动答案指针和习题指针。
- 模型不负责全书搜索。
- 模型不负责最终文件落盘。

这些都由本地总控和策略模块负责。

### 7.4 提示词设计原则

给大模型的提示词是这一阶段的关键约束，文档里必须明确这些通用规则：

- 只允许依据当前提供的窗口文本判断，不能脑补窗口外内容。
- 不能擅自移动答案指针或习题指针。
- 不能把“看起来差不多”当成 `exact`。
- 第一轮判断不是“知识点相关”，而是“像不像同一道题”。
- 所谓“配对”，指的是当前答案/解析是否真的在回答当前习题窗口中的某一道具体题，而不是两段文本是否同主题、同题型或局部词相似。
- 不能把例题、讲解、栏目标题、训练分组标题直接判成正式命中，除非输入语境明确要求。
- 若上下文不够，必须显式返回“需要更多上下文”，不能勉强输出候选。
- 不要假设存在本地的“强信号/中等信号”打分规则，而是基于当前原始文本做整体语义判断。
- 输出必须是严格 JSON，对应固定 schema，不允许夹带自然语言解释段落。
- `reason` 只解释当前窗口内的局部判断，不允许引用未提供的书外信息。
- `evidence` 必须来自当前窗口中的短片段，不能凭空概括。
- 如果多个候选都像，不要先按知识点相近去排优先级，而是要进入“解题校验”：暂时忽略给定答案，独立概括候选题目的结论或关键推理，再比较当前答案究竟在回答哪一道题。

不算正式配对的典型情况也要写进提示词约束：

- 只是同一知识点。
- 只是同一题型。
- 只是选项一样。
- 只是几个关键词相似。
- 更像在回答窗口中的另一道相近题。

### 7.5 答案侧提示词合同

答案侧提示词的目标不是“把整本答案切干净”，而是：

- 判断当前 `answer_window` 是否已经形成一个可用的 `active_answer_unit`
- 若未形成，则指出是上下文不足还是边界过弱
- 若已形成，则给出当前答案单元和被消费的原文范围

建议答案侧 system prompt 写成下面这个方向：

```text
你是答案窗口定位器。
你的任务不是全书搜索，也不是自由移动指针。
你只能依据当前提供的答案窗口文本，判断是否已经形成一个可用的当前答案单元。

请遵守：
1. 只使用当前窗口内的文本和提供的上下文摘要。
2. 如果边界不稳定或上下文不足，不要硬切，返回 need_more_answer_context 或 weak_boundary。
3. 不要一次返回多个未来答案单元；只关心当前主循环需要的这一个。
4. 不要猜测窗口外的内容，不要补全未出现的题号。
5. 不要把答案窗口里的目录、分组标题、栏目标题当成可信定位依据。
6. 输出必须是严格 JSON，字段必须完整。
```

建议答案侧 user prompt 输入字段固定为：

- `answer_window_text`
- `answer_window_range`
- `page_no`
- `last_answer_unit_summary`
- `last_confirmed_anchor_summary`

建议答案侧输出 schema 固定为：

```json
{
  "decision": "candidate_ready | need_more_answer_context | weak_boundary | at_end",
  "candidate": {
    "raw_label": "",
    "page_ref_raw": "",
    "raw_text": "",
    "answer_md": "",
    "analysis_md": "",
    "source_range": {
      "start_offset": 0,
      "end_offset": 0
    },
    "unit_confidence": 0.0,
    "boundary_confidence": 0.0
  },
  "consumed_range": {
    "start_offset": 0,
    "end_offset": 0
  },
  "reason": "",
  "warnings": []
}
```

额外硬规则：

- `candidate_ready` 时必须返回 `candidate` 和 `consumed_range`
- `need_more_answer_context` 时不得伪造 `candidate`
- `weak_boundary` 时必须说明边界模糊原因
- `unit_confidence` 和 `boundary_confidence` 使用 `0.0 ~ 1.0`
- 答案侧目录和标题即使出现在窗口里，也不能写进 `reason` 作为主要依据
- 不要把题号、分组名、选项字母单独当成确定匹配的本地规则，只能把它们作为当前文本的一部分进行整体理解

### 7.6 习题侧提示词合同

习题侧提示词的目标不是“自由找题”，而是：

- 对当前 `active_answer_unit` 和当前 `question_window` 做局部关系判断
- 判断是否存在唯一最佳匹配
- 若不存在，明确是没找到、找过头、类型不对、多个都像，还是上下文不够

建议习题侧 system prompt 写成下面这个方向：

```text
你是习题窗口匹配器。
你的任务不是全书搜索，也不是移动指针。
你只能根据当前答案单元和当前习题窗口，判断窗口内是否存在唯一最佳匹配。

请遵守：
1. 只使用当前答案单元和当前习题窗口中的信息。
2. 你判断的不是“是否属于同一知识点”，而是“这段答案是否真的在回答窗口中的某一道具体题”。
3. 判断时请使用这个标准：如果把该答案直接插到候选题后面，人会不会自然觉得“这就是这题的答案”。
4. 如果多个候选都像，不要只比较关键词或选项；先做一次解题校验，暂时忽略给定答案，独立概括候选题目的结论或关键推理，再比较当前答案更像在回答哪一道题。
5. 如果多个候选都像且仍然无法稳定区分，返回 ambiguous，不要强行选一个 exact。
6. 如果当前最佳候选更像例题、讲解、栏目标题或训练分组标题，返回 wrong_candidate_kind。
7. 如果更像当前窗口还没找到，返回 no_match_yet。
8. 如果更像已经找过头，返回 overshot_suspected。
9. 如果当前窗口上下文不足，返回 need_more_question_context。
10. 只有习题窗口里显式存在的 H1/H2/H3/H4 标题可以作为可信结构锚点。
11. 输出必须是严格 JSON。
```

建议习题侧 user prompt 输入字段固定为：

- `active_answer_unit`
- `question_window_text`
- `question_window_range`
- `page_no`
- `question_heading_path_h1_h4`
- `start_anchor`
- `end_anchor`
- `last_confirmed_anchor_summary`
- `exception_mode_flags`

建议习题侧输出 schema 固定为：

```json
{
  "decision": "accept_exact | accept_probable | no_match_yet | overshot_suspected | wrong_candidate_kind | ambiguous | need_more_question_context",
  "matched_range": {
    "start_offset": 0,
    "end_offset": 0
  },
  "candidate_kind": "exercise | example | variant | lecture | section_header | group_header | unknown",
  "confidence": 0.0,
  "score_gap": 0.0,
  "reason": "",
  "evidence": [],
  "suspicion_flags": []
}
```

额外硬规则：

- `accept_exact` 必须同时返回 `matched_range`、`confidence`、`score_gap`
- `accept_probable` 必须保留 `matched_range`，供后续审阅和回补
- `wrong_candidate_kind` 必须给出 `candidate_kind`
- `ambiguous` 时 `evidence` 至少应体现两个相近候选的局部依据
- `confidence` 和 `score_gap` 使用 `0.0 ~ 1.0`
- `reason` 不得写成“答案侧和习题侧都属于同一个训练分组，所以匹配”
- 不要把某个单一局部特征包装成固定规则；应基于整个窗口文本解释为什么当前候选最像、仍然歧义或尚未找到
- 不能把“同一知识点”“同一题型”“同一选项”写成 `accept_exact` 的充分理由
- 如果是通过“解题校验”才区分开的，`reason` 应明确说明：模型独立概括出的题目结论或关键推理，与当前答案是在回答同一个问题

### 7.7 提示词版本管理

由于这一阶段高度依赖提示词行为，文档中要明确版本管理要求：

- 答案侧提示词和习题侧提示词分别维护版本号
- `match_record.json` 或 `performance/summary.json` 中应记录本次运行使用的 prompt version
- 若后续调 prompt 导致行为变化，应能从产物中追溯到具体版本
- prompt 版本变动后，旧的 checkpoint 默认不直接复用，除非显式声明兼容

## 8. 异常策略分治设计

这一部分必须遵守“一个异常，一套策略，一段职责”的原则。

每个策略都要明确：

- 触发条件
- 状态变化
- 输出文件影响

### 8.1 正常命中

触发条件：

- 当前习题窗口存在唯一最佳匹配。
- 置信度和分差达到自动接受阈值。
- 不破坏当前单调顺序。
- 不与已消费范围冲突。

状态变化：

- 生成 `exact` 匹配。
- 更新 `last_confirmed_answer_idx`。
- 更新 `last_confirmed_question_anchor`。
- 推进答案窗和习题窗。

输出文件影响：

- 更新 `match_record.json`
- 更新 `matched_preview.md`
- 更新 `matched_pairs.jsonl`
- 记录到 `match_steps.jsonl`

### 8.2 当前窗口没找到

触发条件：

- 当前习题窗口没有足够可信的匹配。
- 但还没有证据表明已经找过头。

状态变化：

- 保持当前答案单元不变。
- 仅前扫习题窗口。
- 不推进答案主指针。

输出文件影响：

- 仅记录步骤日志和状态变化。
- 不生成新匹配记录。

### 8.3 答案窗上下文不够

触发条件：

- 答案侧返回 `need_more_answer_context` 或 `weak_boundary`。

状态变化：

- 扩答案窗口。
- 保持当前习题窗口不变或只做轻微同步。
- 不进入习题匹配。

输出文件影响：

- 刷新 checkpoint。
- 记录到 `match_steps.jsonl`。

### 8.4 习题窗上下文不够

触发条件：

- 习题侧返回 `need_more_question_context`。

状态变化：

- 扩习题窗口。
- 不推进答案主指针。

输出文件影响：

- 刷新 checkpoint。
- 记录到 `match_steps.jsonl`。

### 8.5 可能已经找过头

触发条件：

- 习题侧返回 `overshot_suspected`。
- 或后续更高置信锚点出现，说明当前答案大概率落在前一个开放区间中。

状态变化：

- 将当前答案加入 `pending_answers`。
- 继续处理后续答案，等待新锚点出现。
- 进入后续区间回补流程。

输出文件影响：

- 更新 `match_record.json` 中的 `pending_answers`。
- 记录到 `match_steps.jsonl`。

### 8.5.1 中间失败答案补救

这是一个需要单独写明的补救场景：

- 前一个答案已经形成稳定锚点，例如 `答案1 -> 习题1 = exact`
- 当前答案匹配失败，例如 `答案2` 经过正常前扫、扩窗、局部冲突处理后仍未解决
- 后一个答案后来又形成了稳定锚点，例如 `答案3 -> 习题3 = exact`

在这种情况下，不能直接把 `答案2` 当作普通失败跳过。文档里要明确：

- 在当前“顺序基本单调”的主假设下，`答案2` 的候选范围会被强约束在“答案1 命中位置之后”和“答案3 命中位置之前”这段区间里。
- 这不是直接强配，而是触发一次强制补救：必须先在这个受限区间里，对 `答案2` 再做一轮定向回补。
- 只有这轮区间内补救仍然失败，`答案2` 才允许进入最终 `unresolved`。

触发条件：

- 某个答案已经进入 `pending`、`probable` 或临时失败状态。
- 它前后的相邻答案随后都形成了稳定 `confirmed_anchor`。
- 这三个答案在顺序上仍然满足单调关系，没有证据表明整体序列已经错乱。

状态变化：

- 将当前失败答案提升为“必须回补”的中间答案。
- 把搜索范围强制收缩到前后两个锚点之间。
- 在这个区间里重新执行一次“同题疑似 -> 冲突时解题校验”的补救流程。
- 若区间内出现唯一最佳匹配，则将该答案转为 `exact` 或 `probable`。
- 若区间内仍不存在稳定候选，才保留 `unresolved`。

输出文件影响：

- 更新 `match_record.json` 中该答案的状态流转。
- 记录这次区间补救的触发原因和边界到 `match_steps.jsonl`。
- 若补救成功，重建 `matched_preview.md`、`matched_pairs.jsonl`。
- 若补救后仍失败，更新 `unresolved_answers.md`。

### 8.6 候选类型不对

触发条件：

- 当前最佳候选更像例题、讲解、栏目标题、训练分组标题等。

状态变化：

- 明确拒绝进入 `exact`。
- 保持当前答案未决。
- 继续前扫习题窗口或等待更多上下文。

输出文件影响：

- 记录拒绝原因。
- 不生成自动接受匹配。

### 8.7 多个候选都像

触发条件：

- 当前窗口存在多个高相似候选。
- 第一名和第二名分差不足。

状态变化：

- 降级为 `probable`。
- 不自动纳入 `exact`。
- 允许后续锚点出现后重新审视。

输出文件影响：

- 写入 `probable_matches.md`
- 更新 `match_record.json`
- 记录到 `match_steps.jsonl`

### 8.8 后续发现前面错了

触发条件：

- 后续锚点出现后，前面某个低置信接受结果破坏了整体顺序。
- 或开放区间内的多个匹配关系与后续高置信锚点矛盾。

状态变化：

- 只允许在 `unsealed_interval` 内撤销并重算。
- 已封口区间默认不回滚。

输出文件影响：

- 更新 `match_record.json`
- 重建 `matched_preview.md`
- 重建 `probable_matches.md`
- 重建 `matched_pairs.jsonl`

### 8.9 最终仍找不到

触发条件：

- 当前答案经过前扫、扩窗、等待锚点和局部回补后仍无法解决。

状态变化：

- 将当前答案标记为 `unresolved`。
- 推进主循环，继续处理后续答案。

输出文件影响：

- 写入 `unresolved_answers.md`
- 更新 `match_record.json`
- 记录到 `match_steps.jsonl`

## 9. 回退、封口与撤销机制

### 9.1 确认锚点

需要定义 `confirmed_anchor`：

- 它是一个高置信、顺序稳定、已通过自动接受规则的 `exact` 匹配点。

确认锚点的作用：

- 为后续窗口推进提供参考。
- 为待回补答案提供区间边界。
- 为回退提供封口依据。

### 9.2 开放区间

需要定义 `unsealed_interval`：

- 它是上一个已封口锚点之后，到当前最新已确认锚点之前的开放区间。

只有 `unsealed_interval` 内允许：

- 撤销低置信结果
- 重跑局部匹配
- 回补 `pending_answers`

### 9.3 封口规则

一个区间满足以下条件后可以封口：

1. 区间前后都已有稳定的 `confirmed_anchor`。
2. 区间内不存在待处理的 `pending_answers`。
3. 区间内不存在尚未决议的 `probable` 需要继续等待锚点。

封口后的规则：

- 默认不再自动回滚。
- 若必须重开，只能由显式异常策略触发，而不是普通前扫逻辑触发。

### 9.4 回补规则

当新锚点出现后，允许在开放区间内对 `pending_answers` 做回补：

- 回补范围只限于前一个确认锚点与当前新锚点之间。
- 回补不能复用已消费的习题范围。
- 回补仍然要满足唯一最佳、顺序一致和类型正确。
- 如果出现“答案1 已确认、答案2 失败、答案3 后来确认”这类夹心场景，那么 `答案2` 必须先在 `答案1` 与 `答案3` 的命中区间之间执行一次定向补救，不能直接跳过到最终 `unresolved`。
- 这次定向补救仍然遵守“先做同题疑似；若多个候选都像，再做解题校验；仍不稳就不硬配”的原则。

### 9.5 预览文档撤销规则

由于回退和撤销真实存在，`matched_preview.md` 不能采用纯追加写法。

规则必须写死：

- 它始终按照当前 `match_record.json` 重建写回。
- 一旦某个开放区间被撤销并重算，预览文档必须同步收敛。

## 10. 断点续接设计

### 10.1 统一 checkpoint

`stage4` 只保留一个统一断点文件：

- `match_checkpoint.json`

不要再拆成“答案切分断点”和“匹配断点”两套独立机制。

### 10.2 `match_checkpoint.json` 最小字段

`match_checkpoint.json` 至少保存：

- `run_signature`
- `answer_cursor`
- `question_cursor`
- `active_answer_unit_id`
- `active_answer_status`
- `last_confirmed_answer_idx`
- `last_confirmed_question_anchor`
- `pending_answers`
- `consumed_question_ranges`
- `unsealed_interval`
- `warnings`
- `started_at`
- `updated_at`
- `finished`

### 10.3 恢复规则

恢复时必须按固定顺序执行：

1. 先校验 `run_signature`。
2. 读取 `match_record.json`。
3. 读取 `match_checkpoint.json`。
4. 恢复答案窗口、习题窗口和当前活动答案单元。
5. 从最近一次稳定状态继续，不从头重跑。

### 10.4 落盘规则

为了保证中断可恢复，以下规则必须写死：

- 每次稳定状态变化后立即落盘。
- 先写临时文件，再做原子替换。
- `match_record.json` 和 `match_checkpoint.json` 必须保持相互一致。
- 审阅文件必须能根据当前 `match_record.json` 重建。

## 11. 输出文件职责

### 11.1 `match_record.json`

这是唯一真相源。

顶层建议字段：

- `run_signature`
- `source_paths`
- `answer_units`
- `matches`
- `pending_answers`
- `probable_matches`
- `unresolved_answers`
- `warnings`
- `metrics`
- `state`
- `status`
- `started_at`
- `finished_at`

其中：

- `answer_units` 记录已确认过的答案单元。
- `matches` 记录 `exact` 和 `probable` 的结构化结果。
- `state` 记录当前主循环状态摘要。

### 11.2 `matched_preview.md`

用途：

- 复制习题原始 Markdown。
- 在命中的题目位置插入对应答案块。
- 供人工快速审阅答案和习题是否对上。

它不是 canonical source。

插入块至少包含：

- `answer_unit_id`
- `status`
- `confidence`
- `answer excerpt`
- `analysis excerpt`
- `source page`

更新方式必须是：

- 按当前 `match_record.json` 重建写回

而不是：

- 每命中一个就纯追加

### 11.3 `probable_matches.md`

用途：

- 存放低置信、需要人工复核的匹配。

它应由当前 `match_record.json` 派生重建。

### 11.4 `unresolved_answers.md`

用途：

- 存放最终仍未解决的答案单元。

它应由当前 `match_record.json` 派生重建。

### 11.5 `matched_pairs.jsonl`

用途：

- 只导出 `exact` 匹配。
- 给后续数据库或训练数据流程使用。

### 11.6 `match_steps.jsonl`

用途：

- 按轮记录双侧窗口状态、模型决策、所选策略和状态变化。
- 后续排 bug 时优先看这个文件。

## 12. 代码目录与模块职责

虽然当前这一版文档不落代码，但为了后续维护，代码职责和目录结构必须先写清楚。

建议结构如下：

```text
code/stage4/
  service.py
  types.py
  config.py
  windows/
    answer_window.py
    question_window.py
  agents/
    answer_locator.py
    question_matcher.py
  strategies/
    accept_exact.py
    forward_scan_no_hit.py
    expand_answer_window.py
    expand_question_window.py
    mark_pending_and_wait_anchor.py
    rollback_between_anchors.py
    reject_non_exercise_candidate.py
    downgrade_to_probable.py
    reopen_unsealed_interval.py
    mark_unresolved.py
  state/
    checkpoint_store.py
    record_store.py
    step_logger.py
  renderers/
    preview_renderer.py
    review_renderer.py
    exporter.py
  utils/
    markdown_anchors.py
    atomic_write.py
```

各目录职责如下：

- `service.py`：总控流程入口，只负责调度。
- `windows/`：双侧滑窗推进、扩窗和定位。
- `agents/`：两类模型调用，分别处理答案定位和习题匹配。
- `strategies/`：异常策略与状态迁移，每个策略单独成文件。
- `state/`：checkpoint、record、step 日志的读写。
- `renderers/`：审阅文档和导出文件生成。
- `utils/`：锚点、范围、原子写入等通用工具。

必须强调：

- 不要把所有逻辑塞进一个大 `service.py`。
- 不要把所有异常处理揉成一个大循环分支。
- 后续出 bug 时，应能直接按职责定位到对应模块。

## 13. 建议实现顺序

这一版文档对应的实现顺序应是：

1. 先定 `05_match` 文件合同和 unified checkpoint。
2. 再定主循环状态机。
3. 再定答案窗和习题窗的窗口合同。
4. 再把异常策略入口逐个挂上。
5. 最后再补审阅和导出产物。

不要再按下面的顺序实现：

- 先把答案完整切完
- 再写单独的匹配阶段

因为这会把设计重新拉回旧的“两段式”。

## 14. 最终结论

这次 `stage4` 的正确方向应该是：

1. 答案侧是主锚点，但不是先整本切完再使用。
2. 答案侧和习题侧都采用滑窗，并由总控流程联动推进。
3. 习题侧直接扫原始 Markdown，不预先固化完整 `QuestionSpan`。
4. 模型只判断当前窗口关系，不负责自由移动双指针。
5. 异常情况按策略分治，一个异常对应一段明确职责。
6. `match_record.json` 继续作为唯一真相源。
7. `matched_preview.md` 必须随着主循环持续更新，并通过重建写回支持撤销。
8. 全部产物统一落在 `<workspace>/<book_name>/05_match/`。
9. 整个阶段从一开始就支持断点续接。

这份文档定稿后，后续无论是落代码、查 bug，还是重新整理目录，都应以这一版架构为准，而不是再回到“先切答案、后匹配”的串行设计。
