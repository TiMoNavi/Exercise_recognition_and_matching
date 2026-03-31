# stage2 流程设计

## 1. 当前目标

stage2 的目标已经收敛为一件事：

- 从 stage1 产出的目录页图片出发，忠实还原整本书的目录结构。

当前实现不再让模型一次性输出整本递归树，而是拆成 4 轮模型任务加 3 轮本地处理：

1. `phase_10_extract_catalogue_pages`
   逐页忠实转录目录图片。
2. `phase_30_detect_level_patterns`
   基于整本 `merged_raw_dictionary.md` 归纳层级模式。
3. `phase_40_label_catalogue_entries`
   分段标注每一条目录项的 `level / title / page_refs`。
4. `phase_45_prune_duplicate_views`
   仅在命中候选分支时，审核并删除“第二视角目录 / 重复索引目录”。
5. `phase_50_finalize`
   纯本地建树、去重、压缩 warning、渲染最终文档。

这意味着 stage2 的主验收产物是：

- `question_dictionary.json`
- `<book_name>_习题_question_dictionary.md`

其中 `question_dictionary.md` 必须固定包含：

- `摘要`
- `树形图`
- `层级模式`

`<book_name>_习题_目录文档骨架.md` 保留，但只是最终目录树的机械渲染文件，不承担 stage3 元数据职责。

---

## 2. 为什么采用“本地显式编排 + 多轮独立请求 + 中间文件落盘”

这不是为了把流程做复杂，而是因为当前项目环境里这样最稳：

1. 第三方兼容链路下，`previous_response_id` 和 `context_management` 不可靠，不能把多轮状态安全托管给远端。
2. 目录任务天然分成清晰检查点：
   - 逐页 OCR
   - 全书层级模式归纳
   - 分段条目标注
   - 重复视角审查
   - 本地建树与渲染
3. 一旦某一步识别不好，可以重跑单 phase，而不是整本书从头再来。
4. 中间文件可审计，便于对照目录页、prompt 和最终树做排错。

当前 stage2 沿用 `stage0` 的 phase 风格，由 `code/stage2/service.py` 串起：

- `phase_00_bootstrap`
- `phase_10_extract_catalogue_pages`
- `phase_20_merge_raw_dictionary`
- `phase_30_detect_level_patterns`
- `phase_40_label_catalogue_entries`
- `phase_45_prune_duplicate_views`
- `phase_50_finalize`

---

## 3. 输入、输出与入口

### 3.1 输入

stage2 只读取 stage1 已经切好的目录页，不重新跑 stage1：

- `workspace/<book_name>/00_cut_raw_image/<book_name>_目录/*.png`

如果 stage1 没找到真实目录页，会有占位文件：

- `workspace/<book_name>/00_cut_raw_image/<book_name>_目录/未找到目录.txt`

当前实现里，bootstrap 以传入的 `book_root` 为真实来源，不信任 stage1 manifest 里的绝对路径。manifest 只作辅助元数据。

### 3.2 输出目录

默认输出到：

- `<book_root>/02_dictionary`

也支持通过 CLI 指定：

- `--output-book-root`

这样可以把真实运行结果落到测试目录：

- `D:\AI\AI+high school homework\PDF_conversition\workspace_for_test\<book_name>\02_dictionary`

### 3.3 CLI 入口

当前单书入口：

- `code/app/run_stage2.py`

参数：

- `--book-root`
- `--output-book-root`
- `--provider-profile`
- `--model`
- `--reasoning-effort`
- `--resume`

### 3.4 当前输出文件

stage2 运行后，`02_dictionary` 目录下的核心文件是：

- `raw_dictionary_md/<catalog_page_name>.md`
- `raw_dictionary_md/merged_raw_dictionary.md`
- `question_dictionary_rules.json`
- `question_dictionary_entries.json`
- `question_dictionary_prune_review.json`
- `question_dictionary.json`
- `<book_name>_习题_question_dictionary.md`
- `<book_name>_习题_目录文档骨架.md`
- `stage2_record.json`

说明：

- `question_dictionary_rules.json` 是 phase_30 产物。
- `question_dictionary_entries.json` 是 phase_40 产物。
- `question_dictionary_prune_review.json` 是 phase_45 审计产物。
- `question_dictionary.json` 与两个 markdown 文件是最终产物。

---

## 4. 分 phase 设计

### 4.1 phase_00_bootstrap

职责：

- 解析输入输出路径
- 创建 `02_dictionary` 和 `raw_dictionary_md`
- 识别目录页是否真实存在
- 建立 `Stage2Context`
- 初始化 `stage2_record.json`

如果没有真实目录页：

- 后续 `phase_10/20/30/40/45` 直接 `skipped`
- `phase_50` 仍输出最小单层目录
- 总状态通常为 `completed_with_warning`

### 4.2 phase_10_extract_catalogue_pages

职责：

- 按目录页顺序逐页调用模型
- 把每一页忠实转成 markdown
- 写入 `raw_dictionary_md/<page_name>.md`

这一轮不做：

- 不做树结构判断
- 不做目录层级归纳
- 不做父子关系判断
- 不做重复视角删除

当前模型返回 schema：

```json
{
  "markdown": "string",
  "warnings": ["string"]
}
```

当前实现细节：

- 保持 `high reasoning`
- phase 级超时单独提高到 `240s`
- 对超时做有限重试

### 4.3 phase_20_merge_raw_dictionary

职责：

- 将所有逐页 markdown 按页顺序合并
- 生成 `raw_dictionary_md/merged_raw_dictionary.md`
- 为每页插入来源注释，便于回溯

合并格式：

```md
<!-- source: 习题_page_-0003.png -->
...本页目录 markdown...

<!-- source: 习题_page_-0002.png -->
...本页目录 markdown...
```

### 4.4 phase_30_detect_level_patterns

职责：

- 把整本 `merged_raw_dictionary.md` 交给模型
- 只归纳层级模式与引用保留模式
- 不让模型直接输出目录树

当前模型返回 schema：

```json
{
  "level_patterns": [
    {
      "level": 1,
      "level_name": "level_1",
      "patterns": ["^专题[一二三四五六七八九十]+\\s"],
      "description": "全书最高层级"
    }
  ],
  "page_ref_rules": [
    {
      "rule_name": "mixed_reference",
      "examples": ["P066", "090", "大考17", "T7"],
      "description": "页码与附加引用按原样保留"
    }
  ],
  "warnings": []
}
```

这一轮只做：

- `level_1 ~ level_4` 模式归纳
- `page_ref_rules` 归纳

这一轮不做：

- 不输出目录树
- 不输出逐条 entry
- 不让模型决定最终父子挂载关系

### 4.5 phase_40_label_catalogue_entries

职责：

- 以 `merged_raw_dictionary.md` 为来源
- 默认按 `<!-- source: ... -->` 切页块
- 单页非空目录行超过 80 行时继续切小块
- 每块让模型只标注扁平条目

每段输入除了当前原始目录行，还会附带：

- phase_30 的 `level_patterns`
- phase_30 的 `page_ref_rules`
- 上一段最后 8 个已标注条目作为只读上下文

当前模型返回 schema：

```json
{
  "entries": [
    {
      "source_page": "习题_page_-0003.png",
      "order_in_source": 1,
      "raw_text": "考向1 细胞膜的结构与功能 003",
      "title": "考向1 细胞膜的结构与功能",
      "level": 2,
      "level_name": "level_2",
      "page_refs": ["003"],
      "warnings": []
    }
  ],
  "warnings": []
}
```

这一轮明确不让模型做：

- 不输出父子关系
- 不输出整本目录树
- 不重写标题文本

### 4.6 phase_45_prune_duplicate_views

职责：

- 在本地已建出 draft tree 之后
- 在最终渲染之前
- 审核是否存在“第二视角目录 / 重复索引目录”
- 若证据充分，删除整棵候选顶层分支

这一轮是附加轮次，不改变前 3 轮 prompt 设计。

它只会在本地命中候选分支时触发；没有候选时直接 `skipped`，不会白白多打一轮模型。

当前模型返回 schema：

```json
{
  "should_prune": true,
  "removals": [
    {
      "node_id": "node_0188",
      "confidence": "high",
      "reason": "该分支主要通过回链引用重新组织主目录内容，属于重复视角目录。",
      "duplicate_with_titles": ["专题一 细胞的结构", "专题二 细胞的代谢"]
    }
  ],
  "warnings": []
}
```

本地执行规则：

1. 只接受删除顶层候选分支。
2. `confidence` 只有 `medium` 或 `high` 才执行。
3. 若模型返回非候选节点、非顶层节点或空 `reason`，则忽略并记入审计 warning。
4. 删除时整棵子树和对应 entries 一并从最终产物移除。
5. 原始中间文件不回写：
   - `merged_raw_dictionary.md`
   - `question_dictionary_rules.json`
   - `question_dictionary_entries.json`

也就是说，phase_45 只影响：

- `question_dictionary.json`
- `<book_name>_习题_question_dictionary.md`
- `<book_name>_习题_目录文档骨架.md`
- `question_dictionary_prune_review.json`

### 4.7 phase_50_finalize

职责：

- 本地消化 rules 和 entries
- 用栈式规则建树
- 处理跳层、降级、重复节点合并
- 压缩内部 warning
- 渲染最终 JSON 和 markdown

当前 finalize 的核心本地规则：

1. `level` 最多相对上升 1 层；跳层则自动下调到最近合法层级。
2. `level_4` 只有在最近存在有效 `level_3` 父节点时才保留；否则自动降级。
3. 同父节点下同标题同层级视为重复候选，优先保留子树更完整、引用更多的版本。
4. `page_refs` 统一保留原始字符串顺序，不整数化。
5. 最终 warning 面向人类压缩，不直接暴露内部技术噪音。

---

## 5. 目录页、条目、树和最终文件的数据边界

### 5.1 `question_dictionary_rules.json`

用途：

- 保存整本目录的层级模式结论
- 给 phase_40 作为后续条目标注依据

它不是最终目录树。

### 5.2 `question_dictionary_entries.json`

用途：

- 保存扁平条目标注结果
- 记录每条目录行对应的 `level / title / page_refs`

它不是最终目录树。

### 5.3 `question_dictionary_prune_review.json`

用途：

- 审计 phase_45 的候选分支、模型判断和实际执行结果

它不是最终目录树。

### 5.4 `question_dictionary.json`

当前最终输出字段：

```json
{
  "document_title": "书名",
  "source_markdown": "02_dictionary/raw_dictionary_md/merged_raw_dictionary.md",
  "level_patterns": [],
  "entries": [],
  "tree": [],
  "warnings": []
}
```

其中：

- `entries` 是最终保留下来的条目列表，若 phase_45 删除了某个重复视角分支，对应 entries 也会被删掉。
- `tree` 是最终目录树。
- `warnings` 是压缩后的面向人类提示，不会把内部调试信息全部塞进去。

### 5.5 markdown 渲染目标

`<book_name>_习题_question_dictionary.md` 固定包含：

1. `# <book_name> 阶段2目录`
2. `## 摘要`
3. `## 树形图`
4. `## 层级模式`
5. 如果还有 warning，再追加 `## 识别提示`

树形图采用 demo 风格：

```text
|-- 专题一 细胞的结构
|   |-- 考向1 ...
|   |   |-- 考点1 ...
|   |   `-- 题组1 ... [P066 | 大考17]
`-- 专题二 ...
```

---

## 6. 第二视角目录 / 重复索引目录的处理策略

### 6.1 为什么要放到第二轮处理

“第二视角目录”不是所有书都有，而且它往往需要看全局树才能判断。直接把这类判断硬塞进第一轮 prompt，会污染原本已经比较稳的目录抽取逻辑。

因此当前策略是：

- 第一轮先忠实还原
- 第二轮单独审核是否删除重复视角

这样可以同时满足：

- 不破坏 `phase_10 / 30 / 40` 的稳定性
- 又能在必要时删掉明显重复的第二视角目录

### 6.2 候选分支触发条件

phase_45 只检查顶层分支，且要求“规模足够大”，避免为小噪声节点额外开模型。

当前本地启发式里，命中以下任意 2 类信号即可进入候选：

1. 子树引用风格明显区别于全书主目录主流引用风格。
2. 标题族或子标题族表现出“视角 / 趋势 / 索引 / 总览 / 考情 / 觉醒”等二次组织视角特征。
3. 第一轮 warning 暗示同一标题族在不同上下文层级冲突。
4. 子树叶子标题与主目录其他分支存在高重合语义标题族。

并且还要满足最小规模门槛：

- `node_count >= 6`
- `leaf_count >= 4`

### 6.3 删除判定的总原则

应该删除：

- 本质上只是对主目录已存在内容的另一套导航包装
- 大量使用 `Pxxx / Txx / (Txx)` 之类回链引用
- 以“新视角 / 新趋势 / 总览 / 索引 / 觉醒”等元标签重组内容
- 覆盖面更不完整，更像索引入口，而不是独立主目录

不应该删除：

- 附录
- 答案
- 前言
- 独有模块
- 主目录缺失而该分支独有的重要内容

### 6.4 真实样例提醒

真实书里，第二视角目录不一定总能保成一个显式顶层根节点，例如不一定一定保留成单独的“考情觉醒”。

当前真实样例《解题觉醒-生物》中，第二视角目录在第一轮输出里并没有完整保留为单一根节点，而是拆成了多个顶层分支。phase_45 删除的是被第二轮确认的候选顶层分支，而不是依赖某个固定标题。

这也是为什么 phase_45 的 prompt 必须写成通用版，不能只围绕某一本书或某个固定词条。

---

## 7. 当前实现中的大模型提示词

下面记录的是当前代码里的“核心提示词骨架”。动态变量会在运行时替换。

### 7.1 phase_10 `stage2_extract_catalogue_page`

动态变量：

- `{book_name}`
- `{page_name}`

当前提示词：

```text
你正在读取一本高中资料《{book_name}》的目录页图片。
当前页面文件名：{page_name}

这一次只做一件事：按人类正常阅读顺序，把这一页目录忠实转成 Markdown。

要求：
1. 只忠实转录目录内容，不做树结构判断，不总结，不解释。
2. 双栏或多栏目录必须按正常阅读顺序整理。
3. 页码和附加引用必须原样保留，例如 P066、大考17、090→大考17 这类信息都不能丢。
4. 不要把多列页码或附加引用拼接成一个错误数字。
5. 每条目录项单独一行。
6. 明显不是目录的装饰元素不要写入。
7. 只返回结构化 JSON，不要输出额外说明。
```

对应 schema：

```json
{
  "markdown": "string",
  "warnings": ["string"]
}
```

### 7.2 phase_30 `stage2_detect_level_patterns`

动态变量：

- `{book_name}`
- `{merged_raw_markdown}`

当前提示词：

```text
你正在分析《{book_name}》的整本目录 Markdown。

目标：
1. 只总结这本书目录的层级模式，写入 level_patterns。
2. 只总结页码或附加引用的保留方式，写入 page_ref_rules。
3. 不要输出目录树，不要输出逐行条目。

要求：
1. level_name 只能使用 level_1、level_2、level_3、level_4。
2. level_4 只用于“具体方法/思路题名类条目”。
3. 如果某类深层条目不稳定，不要强行归入 level_4，可以说明它更适合作为独立 level_2 或 level_3。
4. patterns 只写能帮助后续识别的标题模式或前缀模式。
5. page_ref_rules 要给出原始引用的保留示例，例如 P066、090、大考17、T7。
6. 只返回 JSON，不要输出额外解释。

整本目录 Markdown：
{merged_raw_markdown}
```

对应 schema：

```json
{
  "level_patterns": [
    {
      "level": 1,
      "level_name": "level_1",
      "patterns": ["string"],
      "description": "string"
    }
  ],
  "page_ref_rules": [
    {
      "rule_name": "string",
      "examples": ["string"],
      "description": "string"
    }
  ],
  "warnings": ["string"]
}
```

### 7.3 phase_40 `stage2_label_catalogue_entries`

动态变量：

- `{book_name}`
- `{source_page}`
- `{chunk_index}`
- `{total_chunks}`
- `{level_patterns}`
- `{page_ref_rules}`
- `{previous_entries}`
- `{lines}`

当前提示词：

```text
你正在标注《{book_name}》目录中的一个分段。
当前来源页：{source_page}
当前分段：{chunk_index}/{total_chunks}

任务：
1. 对当前分段里的每一条目录行都返回一个 entry。
2. 只判断 level、title 和 page_refs，不要输出父子关系。
3. source_page 和 order_in_source 必须与输入一致。

要求：
1. raw_text 必须忠实保留原始目录行。
2. title 只保留条目标题，不要把页码或附加引用塞进 title。
3. page_refs 必须保留原始引用顺序，例如 P066、090、大考17、T7。
4. 如果条目像“具体方法/思路题名类条目”，并且明确依附最近的 level_3，可以标为 level_4。
5. 如果深层归属不稳定，不要强行标成 level_4，优先标成独立 level_2 或 level_3。
6. 只返回 JSON，不要输出解释。

整本目录归纳出的层级模式：
{level_patterns}

页码与附加引用保留示例：
{page_ref_rules}

上一段末尾的只读上下文：
{previous_entries}

当前分段原始目录行：
{lines}
```

对应 schema：

```json
{
  "entries": [
    {
      "source_page": "string",
      "order_in_source": 1,
      "raw_text": "string",
      "title": "string",
      "level": 1,
      "level_name": "level_1",
      "page_refs": ["string"],
      "warnings": ["string"]
    }
  ],
  "warnings": ["string"]
}
```

### 7.4 phase_45 `stage2_review_duplicate_views`

动态变量：

- `{book_name}`
- `{candidate_branches}`
- `{top_level_summaries}`
- `{compressed_warnings}`
- `{tree_text_with_ids}`

当前提示词：

```text
你正在审核《{book_name}》的目录树。

任务目标：
1. 判断候选顶层分支中，是否存在“第二套视角目录 / 重复索引目录”。
2. 只允许在候选顶层分支里建议删除整棵子树。
3. 不允许改写任何节点文本、层级、页码引用，也不允许删除非候选分支。
4. 一个候选分支即使内部题名不是逐字重复，只要它主要通过回链引用去重新组织已存在的主目录内容，也仍然可能是应删除的重复视角目录。

删除标准：
1. 如果该分支只是附录、答案、前言、独有模块、专题训练或主目录的必要补充，不要删除。
2. 如果该分支明显是同一本书的另一套导航视角，与主目录大量重复，且覆盖更不完整、更多是索引入口，可以建议删除。
3. 若候选分支主要由 Pxxx、Txx、（Txx）等回链引用组成，并配合“新视角 / 新趋势 / 总览 / 索引 / 觉醒”等元标签来重新组织内容，这通常是强烈的重复视角信号。
4. 该类分支下出现的案例题名、清单名、趋势名，不自动代表它是独立主目录；如果它们本质上只是对已有内容的另一种导航包装，仍可删除整棵候选分支。
5. 只有在删除整棵候选分支会明显丢失主目录中不存在的独立内容时，才应保留。
6. 只有证据充分时才返回 medium 或 high；证据不足时保留并写 warnings。

输出要求：
1. should_prune 表示是否建议删除至少一个候选分支。
2. removals 里的 node_id 必须来自候选顶层分支。
3. duplicate_with_titles 只写与其重复最明显的主目录标题或分支标题。
4. 只返回 JSON，不要输出额外解释。

候选顶层分支：
{candidate_branches}

全书顶层分支摘要：
{top_level_summaries}

第一轮识别提示（已压缩）：
{compressed_warnings}

带 node_id 的全局目录树：
{tree_text_with_ids}
```

对应 schema：

```json
{
  "should_prune": true,
  "removals": [
    {
      "node_id": "string",
      "confidence": "medium",
      "reason": "string",
      "duplicate_with_titles": ["string"]
    }
  ],
  "warnings": ["string"]
}
```

---

## 8. 真实运行时的 warning 策略

stage2 内部会生成不少技术性 warning，但最终给用户看的 `question_dictionary.md` 不应该把这些原样全部暴露出来。

当前策略：

1. phase_10/30/40/45 的原始 warning 先进入中间产物。
2. finalize 会压缩内部 warning，去掉明显的技术噪音。
3. 若 phase_45 删除了某个重复视角分支，会过滤掉与被删分支直接相关的旧 warning。
4. 最终只保留对人有意义的说明，例如：
   - OCR 模糊导致的轻微识别不确定
   - 层级被本地稳妥降级
   - 已移除重复视角目录：`...`

这也是为什么最终 `识别提示` 会比中间产物更短。

---

## 9. 当前实现的默认判断

1. stage2 只做单本书处理，不做整仓批处理。
2. `page_refs` 第一版统一按原始字符串数组保留，不做整数化和语义拆分。
3. `目录文档骨架.md` 只做机械渲染，不承载 stage3 锚点设计。
4. 第二视角目录删除只影响最终产物，不反写原始中间文件。
5. 若证据不足，phase_45 宁可保留候选分支，也不做激进删除。

---

## 10. 一句话结论

当前 stage2 的真实设计可以概括为：

- 先忠实转录目录页
- 再归纳层级规则
- 再分段标注条目
- 再本地建树
- 仅在必要时追加一轮模型审查，删除重复视角目录
- 最后输出适合人读、也适合后续阶段消费的目录树 JSON 和 Markdown
