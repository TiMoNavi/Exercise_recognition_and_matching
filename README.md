# PDF Conversition

`PDF Conversition` 是一个面向高中试卷、习题册和教辅资料的 PDF 结构化流水线。项目把原始 PDF、页面图片、模型转录、题答匹配和插图资源串成一条可恢复的处理链路，最终导出题目、答案、解析、图片和目录路径都可追溯的 JSON 与 Markdown。

这个项目不是单纯做 OCR。它真正要解决的是：教辅材料文件结构混乱、目录和正文版式复杂、题目和答案分散在不同 PDF 中，并且大量题目带图、跨页、跨册。项目通过“本地状态机 + 大模型局部判断”的方式，把这些材料整理成 AI 训练或检索系统可用的题答数据对。

## 文档结构

- [项目目标](#项目目标)
- [核心难点](#核心难点)
- [核心思路](#核心思路)
- [整体流程](#整体流程)
- [阶段实现](#阶段实现)
- [真实样例](#真实样例)
- [目录和产物约定](#目录和产物约定)
- [运行方式](#运行方式)
- [环境准备](#环境准备)
- [模型配置](#模型配置)
- [测试与排查](#测试与排查)

## 项目目标

输入可以是：

- 一套书拆成的 `习题.pdf` 和 `答案.pdf`
- 顶层散落的 PDF、文件夹、`doc`、`docx`
- 高考试卷、解析册、习题册、教辅材料
- 扫描版和电子版混合文档
- 含公式、插图、艺术字、双栏目录、复杂选项图的教材页面

输出希望达到：

- 题目、答案、解析能组成稳定题答对。
- 每道题保留目录路径、页码、源 Markdown 区间和匹配证据。
- 题图、答案图、选项图等图片资源能和对应题目或答案挂接。
- 每个阶段都有 record、manifest、checkpoint 或日志，便于断点续跑和人工审计。

最终导出位置通常是：

```text
result/<书名>/
  <书名>-习题合集.json
  <书名>-md预览.md
  full_transcription/
  images/
```

## 核心难点

项目遇到的主要问题不是“看不见文字”，而是“看见以后怎么可靠地组织起来”。

| 难点 | 具体表现 | 当前处理方式 |
| --- | --- | --- |
| 文件和命名混乱 | 上百本材料没有统一目录结构，题册、答案册、分册、混合册经常混在一起 | `stage0` 先做文件归档、题册/答案册分类、同书配对、混合册拆分 |
| 跨页文本 | 题干、选项、解析可能从上一页延续到下一页 | `stage3` 维护上一页正文、当前页、下一页预览和 `carryover_tail` |
| 艺术字和复杂版式 | 教辅目录、栏目标题、装饰字、双栏目录容易干扰结构判断 | 先渲染成页面图，再分阶段做目录识别、正文转录和结构复核 |
| 图片归属 | 题图、选项图、答案图不一定紧挨文字，OCR 也不能表达图像内容 | 模型提供语义锚点，本地图像算法裁切、评分、回填，并保留来源页和置信度 |
| 跨文档匹配 | 答案册只覆盖习题册中的一部分题，习题册还有例题、讲解、栏目说明 | `stage4` 以答案册为主指针，在习题册局部窗口中顺序查找对应题 |
| 速度和恢复 | 多本书、多页图片、多次模型请求容易超时或中断 | UI 任务队列、阶段级重跑、checkpoint、结构化日志和统一模型客户端 |

下面这几张真实图片来自 `教材完全解读 高中物理 人教版 必修2`，后续展示难点时可以直接引用：

<p>
  <img src="docs/assets/physics_b2_stage2_stage4_showcase/question_page_0005_0006.png" alt="物理必修2 题目图例" width="220" />
  <img src="docs/assets/physics_b2_stage2_stage4_showcase/answer_page_0152_0001.png" alt="物理必修2 答案图例" width="220" />
  <img src="docs/assets/physics_b2_stage2_stage4_showcase/question_page_0008_0017.png" alt="物理必修2 选项图例" width="360" />
</p>

第一张和第二张适合说明图片归属：题册里的图和答案册里的变式题图都必须保留来源并挂回对应题答。第三张适合说明复杂版式：选项本身就是图片，纯文本 OCR 无法表达 A/B/C/D 每个选项图的内容。

## 核心思路

项目的一个关键判断是：题册和答案册虽然版式混乱，但整体顺序通常是稳定的。

核心假设：

- 习题册和答案册整体有序，后一题不会出现在前一题之前。
- 答案册通常比习题册更干净，讲解、例题、栏目说明等干扰更少。
- 答案册中的答案一般是习题册可解题目的子集，习题册会包含更多不需要配对的内容。
- 因此，跨文档匹配可以转化为一个有序线性表配对问题。

`stage4` 的匹配思路可以概括为双指针：

```mermaid
flowchart LR
    A[答案册 answer_cursor] --> B[定位当前答案单元]
    B --> C[习题册 question_cursor 局部窗口]
    C --> D{模型局部判断}
    D -->|accept_exact| E[写入精确题答对]
    D -->|accept_probable| F[保留为可疑匹配]
    D -->|need_more_context| G[扩窗或前扫]
    D -->|overshot_suspected| H[pending 等后续锚点补偿]
    E --> I[推进答案指针和习题指针]
    F --> I
    G --> C
    H --> I
```

大模型不直接掌控全局流程。它只负责局部视觉理解、局部转录和局部匹配判断。本地 Python 代码负责指针推进、窗口扩展、题号救援、pending 补偿、结果校验、落盘和断点恢复。

## 整体流程

```mermaid
flowchart TD
    A[原始资料<br/>PDF / doc / docx / 文件夹] --> S0[Stage0 文件标准化]
    S0 --> B[标准书目录<br/>习题.pdf + 答案.pdf]
    B --> S1[Stage1 页面预处理]
    S1 --> C[单页图片<br/>目录页 / 正文页 / 废页]
    C --> S2[Stage2 目录结构化]
    S2 --> D[question_dictionary.json<br/>目录文档骨架.md]
    D --> S3[Stage3 全文转录与插图抽取]
    S3 --> E[习题完整转录.md<br/>答案完整转录.md<br/>figure_assets.json]
    E --> S4[Stage4 题答匹配]
    S4 --> F[matched_pairs.json<br/>match_record.json]
    F --> S5[Stage5 最终导出]
    S5 --> G[题答合集 JSON<br/>Markdown 预览<br/>图片资源]
```

| Stage | 处理意图 | 主要输出 |
| --- | --- | --- |
| `stage0` | 整理原始输入，配对题册和答案册 | `source_file/<书名>/`，`stage0_record.json` |
| `stage1` | PDF 切页、渲染、识别目录页和废页 | `00_cut_raw_image/`，`01_manifest/` |
| `stage2` | 抽取目录树，生成题目骨架 | `02_dictionary/question_dictionary.json`，目录骨架 Markdown |
| `stage3` | 转录习题和答案，抽取插图 | `03_transcription/`，`figure_assets.json` |
| `stage4` | 将答案匹配回具体习题 | `05_match/matched_pairs.json`，`match_record.json` |
| `stage5` | 汇总并导出最终数据集 | `result/<书名>/` |

## 阶段实现

### 模型调用底座

各阶段不直接写 HTTP 请求，而是统一通过 GPT client 调模型。这样做可以把图片编码、JSON schema、重试、超时、返回解析和指标记录收敛到同一层。

```mermaid
flowchart LR
    A[业务阶段<br/>prompt + schema + 图片] --> B[request_builder<br/>统一拼 payload]
    B --> C[responses_client<br/>请求 / 重试 / 超时 / 指标]
    C --> D[response_parser<br/>结构化 dict]
    D --> E[阶段代码<br/>落盘 record / manifest / json]
```

相关代码：

- [code/GPT/client/request_builder.py](code/GPT/client/request_builder.py)：统一构造 message、图片 `base64 data URL`、`json_schema` 等请求内容。
- [code/GPT/client/responses_client.py](code/GPT/client/responses_client.py)：统一处理请求、重试、超时和模型调用指标。
- [code/GPT/client/response_parser.py](code/GPT/client/response_parser.py)：统一把模型返回解析成结构化 `dict`。
- [code/GPT/config/providers.example.toml](code/GPT/config/providers.example.toml)：用 provider profile 管理模型、地址、key、超时和 token 限制。

这个底座的工程取舍是：远端模型负责视觉理解和局部判断，本地代码负责状态、上下文、落盘和恢复；默认不依赖远端会话记忆，也不把流水线做成连续聊天。

### Stage0：文件标准化

入口：[code/stage0/service.py](code/stage0/service.py)

`stage0` 还没有开始读题，它解决的是“资料入口不可信”的问题。真实数据里经常不是整齐的 `习题.pdf + 答案.pdf`，而是散落的 PDF、Word 文档、文件夹、分册、混合册、错误命名文件。后续阶段如果直接消费这些材料，错误会从源头传递下去。

所以 `stage0` 的定位是文件层的降噪：先把原始资料整理成“每本书一个目录，目录里有标准命名的习题 PDF 和答案 PDF”。

相关代码：

- [code/stage0/service.py](code/stage0/service.py)：主入口，串起 `phase_10` 到 `phase_50`。
- [code/stage0/models.py](code/stage0/models.py)：`PreparedUnit`、`ClassifiedUnit`、`BookGroup`、`MergePlan`、`SplitPlan` 等状态模型。
- [code/stage0/phase_00_bootstrap/service.py](code/stage0/phase_00_bootstrap/service.py)：创建运行目录、临时目录和 `stage0_record.json`。
- [code/stage0/phase_10_intake_convert/service.py](code/stage0/phase_10_intake_convert/service.py)：扫描输入、转换 Office 文档、采样 PDF。
- [code/stage0/phase_20_classify_pair/service.py](code/stage0/phase_20_classify_pair/service.py)：分类题册/答案册/混合册，并进行同书配对。
- [code/stage0/phase_30_merge/service.py](code/stage0/phase_30_merge/service.py)：同侧多 PDF 排序合并。
- [code/stage0/phase_40_recover_split/service.py](code/stage0/phase_40_recover_split/service.py)：混合册恢复和切分。
- [code/stage0/phase_50_finalize/service.py](code/stage0/phase_50_finalize/service.py)：输出标准目录或转人工确认。

```mermaid
flowchart TD
    A[原始 source_file<br/>PDF / doc / docx / 文件夹] --> B[phase_00 bootstrap<br/>创建 run/temp/merge/split/trash/record]
    B --> C[phase_10 intake_convert<br/>顶层扫描 + Office 转 PDF + PDF 抽样]
    C --> D[phase_20 classify_pair<br/>本地线索 + 模型分类 + 全局配对]
    D --> E[phase_30 merge<br/>同侧多 PDF 排序合并]
    E --> F[phase_40 recover_split<br/>混合册边界扫描或目录恢复]
    F --> G[phase_50 finalize<br/>标准书目录 / 待人工确认 / 匹配失败]
```

#### 状态模型

`stage0` 的每个顶层输入先被看作一个 `TopLevelUnit`，随后逐步升级为更明确的状态：

```mermaid
flowchart LR
    A[TopLevelUnit<br/>顶层文件或文件夹] --> B[PreparedUnit<br/>PDF 列表 / 转换记录 / 抽样文本]
    B --> C[ClassifiedUnit<br/>canonical_name / role / confidence]
    C --> D[BookGroup<br/>题册集合 / 答案集合 / 混合册集合]
    D --> E[MergePlan / SplitPlan]
    E --> F[最终标准书目录]
```

核心状态包括：

- `DocRole.QUESTION`：习题册。
- `DocRole.ANSWER`：答案册。
- `DocRole.QUESTION_AND_ANSWER`：题和答案混在同一个文档里。
- `DocRole.UNKNOWN`：证据不足，不能安全判断。
- `Stage0Status.MANUAL_REVIEW`：需要人工确认。
- `Stage0Status.FAILED`：处理失败，转入失败输出。

#### Phase 10：扫描、转换和采样

这一阶段不尝试理解题目内容，只做“输入单位准备”：

- 扫描顶层文件和文件夹，跳过 `待人工确认/`、`匹配失败文档/` 这类已归档目录。
- 尝试把 `doc/docx` 转成 PDF。
- 为每个 PDF 抽取首页、尾页、探测页和正文页样本。
- 把转换记录、PDF 路径、页数和抽样文本写入 `PreparedUnit`。

抽样的目的不是完整 OCR，而是为后面的分类提供足够线索。例如文件名叫“答案详解”，尾页又出现“参考答案”，就会成为答案册判断证据；如果首页像封面而正文页才出现大量习题，也不会只被首页误导。

#### Phase 20：分类和配对

这一阶段把 `PreparedUnit` 变成 `ClassifiedUnit`，再合并成 `BookGroup`。

```mermaid
flowchart TD
    A[PreparedUnit 样本] --> B[本地文件名/路径/文本提示]
    B --> C[模型结构化分类<br/>question / answer / mixed / unknown]
    C --> D[结构证据复核<br/>强证据可覆盖不稳定模型判断]
    D --> E[按 canonical_name 全局分组]
    E --> F[题册组 + 答案组 + 混合册组]
    F --> G[模糊补配<br/>处理命名不完全一致的题册/答案册]
```

这里不是完全相信模型。代码会把文件名、目录名、页数、抽样文本和本地启发式证据一起给模型，但模型返回后还会做结构证据复核。例如模型把一个明显带“参考答案”的文件判成习题册，本地强证据会尝试纠偏。

#### Phase 30：同侧多 PDF 合并

同一本书的习题册可能被拆成“上、下册”或多个章节 PDF，答案册也可能被拆成多份。`phase_30` 会为同一侧创建 `MergePlan`：

- 先根据文件名、页数、样本文本等线索排序。
- 再用 PyMuPDF 把同侧多个 PDF 合并成一个标准 PDF。
- 合并失败的组不会继续硬跑，而是转入人工确认或失败记录。

#### Phase 40：混合册恢复和切分

如果一个 PDF 同时包含题目和答案，`phase_40` 会尝试恢复：

- 对单个混合 PDF，扫描可能的题答边界，拆出习题 PDF 和答案 PDF。
- 对目录型混合输入，如果已有明确答案侧和未知侧，会把未知侧作为习题侧尝试恢复。
- 如果边界不稳定，宁愿进入人工确认，也不把题册和答案册错切。

#### Phase 50：最终归档

最终只有证据足够稳定的书会进入标准目录：

```text
source_file/
  2026高考一遍过化学/
    2026高考一遍过化学_习题.pdf
    2026高考一遍过化学_答案.pdf
  待人工确认/
  匹配失败文档/
```

这套标准化后的真实样例来自本地 `deliverables/` 归档目录；该目录属于运行产物，不随源码仓库提交。

`stage0` 的核心价值是：后续阶段不再面对“乱文件”，而是面对一个统一协议。它把命名混乱、分册、混合册和不确定输入尽量挡在最前面。

### Stage1：页面预处理

入口：[code/stage1/service.py](code/stage1/service.py)

`stage1` 解决的是“页面层不可信”的问题。PDF 虽然已经按书整理好，但里面仍然有封面、版权页、目录页、前言、尾部广告页、空白页，以及文件页码和书上印刷页码不一致的问题。

这一阶段不负责识别题目正文，而是把整本 PDF 变成后续阶段能稳定消费的页面材料：单页图片、目录页集合、废页归档、页码校正结果和 manifest。

相关代码：

- [code/stage1/service.py](code/stage1/service.py)：主入口，按书处理习题册和答案册。
- [code/stage1/discovery.py](code/stage1/discovery.py)：发现标准书目录和题册/答案册 PDF。
- [code/stage1/render.py](code/stage1/render.py)：PDF 渲染为单页 PNG，写入 `pages_manifest.jsonl`。
- [code/stage1/scan.py](code/stage1/scan.py)：前缀/后缀页面视觉扫描。
- [code/stage1/page_no_offset.py](code/stage1/page_no_offset.py)：计算并应用页码偏移。
- [code/stage1/catalogue.py](code/stage1/catalogue.py)：拆出目录页并写入 `catalogue_manifest.json`。
- [code/stage1/record.py](code/stage1/record.py)：阶段级运行记录。

```mermaid
flowchart TD
    A[标准书目录<br/>习题.pdf + 答案.pdf] --> B[render_pdf<br/>逐页渲染 PNG]
    B --> C[scan_prefix_pages<br/>识别目录页/封面/废页/正文起点/印刷页码]
    C --> D[calculate_page_no_offset<br/>计算文件页码与印刷页码偏移]
    D --> E[apply_page_no_offset<br/>重命名单页图片]
    E --> F[scan_suffix_pages<br/>识别尾部废页]
    F --> G[split_catalogue_pages<br/>目录页移入独立目录]
    G --> H[_archive_pages<br/>废页归档 + manifest 更新]
    H --> I[stage1_manifest.json<br/>stage1_summary.json]
```

#### 为什么先切页

后续的目录抽取、正文转录和插图裁切都依赖页级输入。如果直接把整本 PDF 丢给模型，会出现几个问题：

- 模型很难稳定记住几百页上下文。
- 目录页、正文页、废页混在一起，后续结构判断会被污染。
- 图片裁切必须回到具体页图和像素坐标。
- 断点续跑必须以页为单位落盘。

所以 `stage1` 先把 PDF 渲染成单页 PNG，并为每页维护 `pages_manifest.jsonl`。

#### 前缀扫描

`scan_prefix_pages` 会扫描文档开头若干页，习题册最少扫描 `24` 页，以避免目录很长时过早停止。模型返回每页角色：

```text
toc
irrelevant
exercise_start
unknown
```

同时记录：

- 是否是正文第一页：`is_first_content_page`
- 印刷页码：`printed_page_no`
- 页面短标题：`short_title`
- 判断原因：`reason_codes`
- 目录条目线索：`toc_entries`

代码里还有一个保守规则：如果某页在最后一个目录页之后、正文起点之前，而且不是目录页，会被归为前置无关页。这能处理封面、前言、使用说明夹在目录和正文之间的情况。

#### 页码偏移校正

很多教材 PDF 的文件第 1 页并不等于书上印刷第 1 页。目录、封面、前言会导致页码偏移。`stage1` 会根据前缀扫描里的印刷页码证据计算：

```text
offset = 文件页码 - 印刷页码
```

选择策略在 [code/stage1/page_no_offset.py](code/stage1/page_no_offset.py)：

1. 优先选择最早的 `exercise_start` 且 `is_first_content_page=true` 的页面。
2. 如果没有，再选择最早的 `exercise_start` 页面。
3. 如果还不够，就选择 `toc/exercise_start` 证据中最常见的 offset。
4. 没有证据则跳过重命名。

应用偏移后，页面会被重命名。例如原始第 8 页如果对应印刷第 1 页，offset 是 `+7`，文件会从 `page_0008.png` 校正成 `page_0001.png`。正文前的目录页可能因此变成 `page_-0005.png` 这类负页码，它表示“在正文第一页之前”，不是错误。

#### 后缀扫描和废页归档

`scan_suffix_pages` 处理文档尾部，角色包括：

```text
normal_content
irrelevant_tail
mixed_tail
unknown
```

随后 `_archive_pages` 会把封面、前言、尾部广告页、空白页等移到：

```text
workspace/<书名>/00_cut_raw_image/_废页/
```

并更新 manifest，保证后续正文转录不会误读废页。

#### 目录页拆分

`split_catalogue_pages` 会把前缀扫描中识别为 `toc` 的页面单独移入：

```text
workspace/<书名>/00_cut_raw_image/<书名>_目录/
```

并写入 `catalogue_manifest.json`。后续 `stage2` 只消费这个目录页集合，不需要从整本正文图片里再找目录。

#### 真实产物示例

以 `2026高考一遍过化学` 为例，`stage1` 的真实结果是：

- 习题册渲染出 `200` 页，答案册渲染出 `120` 页。
- 从习题册中抽出目录页 `6` 页。
- 识别并移走废页：习题 `1` 页，答案 `2` 页。
- 识别到习题册文件页码相对印刷页码的偏移是 `+7`。
- 记录文件包括 `stage1_manifest.json` 和 `catalogue_manifest.json`，保存在对应书目的 `workspace/<书名>/` 目录下。

`stage1` 的核心价值是：后续阶段不再面对“整本 PDF”，而是面对一组已经分好类、校正过页码、可恢复、可审计的页面图片。

### Stage2：目录结构化

入口：[code/stage2/service.py](code/stage2/service.py)

`stage2` 解决的是“结构层不可信”的问题。目录页看起来像一棵树，但真实教辅目录经常有双栏、多栏、点线页码、栏目索引、装饰文字、重复视角、专题/考点/考情等非标准层级。不能简单把目录页 OCR 后直接当成最终树。

这一阶段只处理 `stage1` 拆出来的目录页。它的策略是：先保住阅读顺序，再保守理解层级。

相关代码：

- [code/stage2/service.py](code/stage2/service.py)：主入口，串起目录抽取、合并、规则归纳、条目标注、重复视角审查和最终导出。
- [code/stage2/phase_00_bootstrap/service.py](code/stage2/phase_00_bootstrap/service.py)：读取目录页上下文并初始化 `02_dictionary/`。
- [code/stage2/phase_10_extract_catalogue_pages/service.py](code/stage2/phase_10_extract_catalogue_pages/service.py)：逐页目录图转 Markdown。
- [code/stage2/phase_20_merge_raw_dictionary/service.py](code/stage2/phase_20_merge_raw_dictionary/service.py)：合并多页目录 Markdown。
- [code/stage2/phase_30_build_tree/service.py](code/stage2/phase_30_build_tree/service.py)：归纳层级规则。
- [code/stage2/phase_40_review_tree/service.py](code/stage2/phase_40_review_tree/service.py)：分块标注目录条目。
- [code/stage2/phase_45_prune_duplicate_views/service.py](code/stage2/phase_45_prune_duplicate_views/service.py)：审查重复视角分支。
- [code/stage2/phase_50_finalize/service.py](code/stage2/phase_50_finalize/service.py)：输出最终 JSON 和 Markdown 骨架。

```mermaid
flowchart TD
    A[Stage1 拆出的目录页图片] --> B[phase_10<br/>每页目录图转 Markdown]
    B --> C[phase_20<br/>合并多页 raw dictionary]
    C --> D[phase_30<br/>归纳 level_patterns / page_ref_rules]
    D --> E[phase_40<br/>分块标注目录条目和层级]
    E --> F[phase_45<br/>审查并剪除重复视角分支]
    F --> G[phase_50<br/>导出 question_dictionary.json<br/>和目录文档骨架.md]
```

#### 为什么不直接让模型吐树

如果直接要求模型看目录页并输出：

```json
{
  "tree": [
    {
      "title": "...",
      "children": []
    }
  ]
}
```

它会在 OCR 还不稳定的时候提前猜父子关系。一旦猜错，错误就不是某个字识别错，而是整棵树错位，后面正文挂载、章节路径和题答数据都会跟着错。

所以 `stage2` 的中间 Markdown 不是为了好看，而是一个“可审计的顺序真相层”：

- 人能直接看。
- Git diff 很直观。
- 每页来源能保留。
- 顺序比层级更稳。
- 出错时可以回到具体目录页和具体行。

#### Phase 10：目录页图转 Markdown

`phase_10` 对每一张目录页单独调用模型，任务名是 `stage2_extract_catalogue_page`。它要求模型尽量忠实地保留目录阅读顺序，而不是直接判断最终树。

这一阶段还设置了更长的请求超时，因为目录页通常文字密、双栏多、页码点线复杂。

输出形态是每页一个 Markdown 文件：

```text
workspace/<书名>/02_dictionary/raw_dictionary_md/
  习题_page_-0005.md
  习题_page_-0004.md
  ...
```

#### Phase 20：合并 raw dictionary

`phase_20` 把多页目录 Markdown 合并成：

```text
raw_dictionary_md/merged_raw_dictionary.md
```

合并时会保留来源标记：

```md
<!-- source: 习题_page_-0005.png -->
```

这让后续条目即使进入全书目录，也仍然能回溯到原始目录页。

#### Phase 30：归纳层级规则

`phase_30` 不是直接建树，而是先让模型归纳这本书自己的层级模式，例如：

```json
{
  "level_patterns": [
    {
      "level": 1,
      "patterns": ["^专题[一二三四五六七八九十]+\\s"]
    },
    {
      "level": 2,
      "patterns": ["^考点\\d+\\s", "^(专项|专题)\\d+\\s.*"]
    },
    {
      "level": 3,
      "patterns": ["^考情\\d+\\s.*3年42卷\\d+考"]
    }
  ]
}
```

这一步的意义是：不同教材的目录组织方式不同，不能把“第几章/第几节”当成唯一树形结构。项目需要先读出这本书自己的标题语言。

#### Phase 40：分块标注目录条目

`phase_40` 会把合并后的目录 Markdown 按最多 `80` 行切块，并带上最近 `8` 条历史 entry，调用模型给每一行标注：

- `level`
- `title`
- `page_refs`
- `source_page`
- `order_in_source`
- `warnings`

这里模型负责局部判断，本地代码负责兜底：

- 如果模型漏标某一行，本地会根据 raw catalogue line 回填。
- 如果标题尾部带页码，本地会尝试拆出 `page_refs`。
- 如果层级跳得过大，本地最终建树时会保守降级。
- 如果模型返回的 level 名称和数值不一致，本地会归一化。

#### Phase 45：重复视角审查

有些教辅目录里会同时出现主目录和“视角/趋势/索引/考情”等辅助目录。它们看起来像树的一部分，但实际上可能是对主目录的重复索引。

`phase_45` 会统计顶层分支的节点数、叶子数、标题重合、引用风格和 warning 冲突，找出疑似重复视角分支，再让模型复核是否剪除。这样能减少后续正文挂载时出现重复目录路径。

#### Phase 50：最终建树和导出

`phase_50` 会把扁平 entries 变成树，同时做保守修正：

- 去掉内部 entry id。
- 合并同父同名节点。
- 压缩 warning。
- 渲染 `question_dictionary.json`。
- 渲染给人看的目录字典 Markdown。
- 渲染给后续阶段消费的目录文档骨架 Markdown。

最终输出：

```text
workspace/<书名>/02_dictionary/
  question_dictionary.json
  question_dictionary_entries.json
  question_dictionary_rules.json
  question_dictionary_prune_review.json
  <书名>_习题_question_dictionary.md
  <书名>_习题_目录文档骨架.md
```

#### 为什么说目录层级是弱标签

`stage2` 的核心工程判断是：

> 物理页顺序是硬锚点，答案顺序是强锚点，目录层级只是弱标签。

放在目录处理中，意思是：目录项出现的先后顺序相对可靠，但上下级关系不一定天然可靠。双栏、缩进、栏目标题、页码点线、装饰字都会干扰层级判断。

因此 `stage2` 不追求“一次性完美树”，而是追求：

```text
目录图片 -> 可审计目录 Markdown -> 扁平 entries -> 保守目录树
```

#### 目录骨架为什么对后续阶段有价值

目录骨架 Markdown 不只是展示文件，它是后续 `stage3` 挂正文的槽位。骨架里既有人能读的标题，也有机器可用的元数据：

```md
H3 考点1 物质的分类及转化
<!-- {"outline_id": "node_0002", "refs": {"ref_1": 1}, "start_page_no": 1} -->
> refs: 1
```

后续阶段可以把正文页转录内容挂到对应 `outline_id` 下，最终题答数据也能保留章节路径和页码引用。

#### 真实产物示例

还是用 `2026高考一遍过化学` 举例：

- 输入目录页：`6` 页。
- 输出目录条目：`228` 条。
- 归纳出的主层级模式：`3` 类。
- 最终文件包括 `question_dictionary.json` 和目录文档骨架 Markdown，保存在对应书目的 `02_dictionary/` 目录下。

`stage2` 的核心价值是：后续阶段不再只知道“这是一堆页面”，而是知道“这些页面大概挂在哪个目录路径下”。它把正文转录和最终题答数据都接到了可追溯的目录骨架上。

### Stage3：全文转录与插图抽取

入口：[code/stage3/service.py](code/stage3/service.py)

`stage3` 是项目从“页面图片”进入“可处理正文”的关键阶段。它不是简单 OCR，也不是把整本书一次性交给模型，而是由本地代码按页编排上下文，让模型只做当前页的视觉理解，再把结果落成两份连续、可审计、可断点恢复的长 Markdown。

这一阶段的核心变化是：

```text
单页图片集合
  -> 带目录槽位、页码、跨页上下文、插图资产和审计记录的完整长 Markdown
```

相关代码：

- [code/stage3/service.py](code/stage3/service.py)：主入口，负责运行模式、断点兼容性、模型客户端和 phase 编排。
- [code/stage3/phase_00_bootstrap/service.py](code/stage3/phase_00_bootstrap/service.py)：初始化 stage3 工作区与运行记录。
- [code/stage3/phase_10_prepare_outline/service.py](code/stage3/phase_10_prepare_outline/service.py)：解析 stage2 的目录骨架，生成后续正文挂载槽位。
- [code/stage3/phase_20_transcribe_question/service.py](code/stage3/phase_20_transcribe_question/service.py)：逐页转录习题侧正文，处理目录槽位推进和习题插图锚点。
- [code/stage3/phase_30_transcribe_answer/service.py](code/stage3/phase_30_transcribe_answer/service.py)：逐页转录答案侧正文，处理答案流上下文和答案插图锚点。
- [code/stage3/phase_50_finalize/service.py](code/stage3/phase_50_finalize/service.py)：汇总最终 Markdown、图片资产和 stage3 记录。
- [code/stage3/skeleton_parser.py](code/stage3/skeleton_parser.py)：把目录骨架解析成结构化节点。
- [code/stage3/sliding_window.py](code/stage3/sliding_window.py)：准备当前页、上一页、下一页预览等窗口图片。
- [code/stage3/context_memory.py](code/stage3/context_memory.py)：维护上一页正文、最近主题和跨页上下文。
- [code/stage3/figure_cropping/cropper.py](code/stage3/figure_cropping/cropper.py)：根据插图锚点做本地裁图。
- [code/stage3/placement_review/service.py](code/stage3/placement_review/service.py)：判断裁出的图应该插回 Markdown 的哪个位置。
- [code/stage3/performance/profiler.py](code/stage3/performance/profiler.py)：记录每页请求耗时和 token 使用情况。

#### 输入

`stage3` 不再直接处理原始 PDF，它消费前面阶段已经稳定下来的中间产物：

```text
workspace/<书名>/
  00_cut_raw_image/
    <书名>_习题/page_0001.png
    <书名>_答案/page_0003.png
  02_dictionary/
    <书名>_习题_目录文档骨架.md
    question_dictionary.json
```

这些输入分别提供三类信息：

- 单页图片：由 `stage1` 切页得到，是正文转录和插图裁切的视觉来源。
- 目录骨架：由 `stage2` 得到，为习题侧转录提供章节、节、知识点、能力点等挂载位置。
- 页码线索：目录骨架里的 `refs` 只能作为弱提示，不能强行决定正文从哪一页开始或结束。

#### 输出

```text
workspace/<书名>/03_transcription/
  <书名>_习题_完整转录.md
  <书名>_答案_完整转录.md
  figure_assets.json
  question_checkpoint.json
  answer_checkpoint.json
  stage3_record.json
  question_steps.jsonl
  answer_steps.jsonl
  performance/
  figures/
    question/
    answer/
```

- `习题_完整转录.md`：带目录标题、页码注释、题目正文、公式、选项和插图引用的习题长文档。
- `答案_完整转录.md`：按答案页顺序形成的答案长文档。
- `figure_assets.json`：所有插图资产的索引，包含 `figure_id`、来源页、裁剪框、置信度、裁图策略和回填原因。
- `question_checkpoint.json`、`answer_checkpoint.json`：断点恢复状态，记录当前页、目录槽位、上一页上下文、`carryover_tail` 和已完成图片任务。
- `stage3_record.json`：阶段级运行记录，供后续 stage4 和人工审计使用。
- `question_steps.jsonl`、`answer_steps.jsonl`、`performance/`：逐步审计和性能记录，用来定位某一页为什么转录、切目录或裁图失败。

#### 总体流程

```mermaid
flowchart TD
    A[process_explicit_inputs] --> B[生成 run_signature]
    B --> C{断点是否兼容}
    C -->|兼容| D[读取 checkpoint 继续跑]
    C -->|不兼容| E[清理对应模式输出]
    D --> F[phase_10_prepare_outline]
    E --> F
    F --> G[解析 stage2 目录骨架]
    G --> H[生成 outline_slots / transcription_slots]
    H --> I[phase_20_transcribe_question]
    I --> J[逐页转录习题 / 结构复核 / 插图锚点]
    J --> K[写 question_checkpoint 和习题 Markdown 快照]
    K --> L[phase_30_transcribe_answer]
    L --> M[逐页转录答案 / 窗口复核 / 插图锚点]
    M --> N[写 answer_checkpoint 和答案 Markdown 快照]
    N --> O[phase_50_finalize]
    O --> P[stage3_record / figure_assets / 最终 Markdown]
```

主入口支持 `all`、`question`、`answer`、`finalize` 四种运行模式。也就是说，如果习题侧已经跑完、答案侧失败，可以只重跑答案侧；如果图片裁切或最终汇总有问题，也可以单独进入对应阶段。`run_signature` 会记录书名、输入路径、目录骨架、页数限制、题目槽位模式和答案两段式模式，避免拿旧 checkpoint 接到不兼容的新输入上。

模型请求也不是裸调用。`service.py` 给转录请求设置了较长的超时时间，并通过 `ProfilingModelClient` 记录每次请求耗时、模型输出和失败情况。对上百页教材而言，这比“跑失败就整本重来”重要得多。

#### Phase 10：目录骨架变成正文槽位

`phase_10_prepare_outline` 的任务不是重新识别目录，而是把 `stage2` 已经生成的目录骨架转换成后续可挂载正文的 `outline_slots` 和 `transcription_slots`。

这里有一个很重要的设计：目录骨架只是弱标签，不是硬分页规则。

比如目录中写了某一节从 P5 开始，并不代表本地代码可以直接把 `page_0005.png` 到下一节之前的所有页都硬塞进这个节点。真实教辅经常会出现：

- 目录页码和实际 PDF 图片序号不一致。
- 一页中同时结束上一节、开始下一节。
- 页眉、栏目名、复习导语和正文标题混在一起。
- 目录写的是“知识点1”，正文可能显示成“知识点 1”“考点一”或只用艺术字标题。

所以 `stage3` 采用的是 `leaf_breadcrumb_v1` 思路：本地先准备最细粒度的目录面包屑，模型在结构复核阶段结合当前页、下一页预览、上一页尾巴和当前槽位语义判断是否推进。目录提供方向，但不替代页面证据。

#### 习题侧：每页两次模型调用

习题侧由 [code/stage3/phase_20_transcribe_question/service.py](code/stage3/phase_20_transcribe_question/service.py) 负责。它每处理一页，大致会经过下面的状态机：

```mermaid
flowchart TD
    A[开始处理当前习题页] --> B[收集已完成的插图回填任务]
    B --> C[准备当前目录 breadcrumb]
    C --> D[准备上一页正文和 carryover_tail]
    D --> E[正文转录请求]
    E --> F[返回 markdown_increment]
    F --> G[返回新的 carryover_tail]
    G --> H[结构复核请求]
    H --> I{是否推进目录槽位}
    I -->|是| J[更新 outline_index]
    I -->|否| K[继续当前槽位]
    J --> L{是否有 figure_anchors}
    K --> L
    L -->|有| M[创建 pending_figure_job]
    L -->|无| N[写入 slot_chunks]
    M --> O[安排裁图和回填任务]
    O --> N
    N --> P[写 checkpoint / Markdown 快照 / steps]
    P --> Q[下一页]
```

第一轮模型调用只负责正文转录，任务名是 `stage3_transcribe_question_page_body`。它拿到的是当前页图片、当前目录面包屑、上一页正文和 `carryover_tail`，但输出只能包含：

```json
{
  "markdown_increment": "当前页正文 Markdown",
  "carryover_tail": "需要带到下一页的页尾上下文",
  "warnings": ["本页识别不确定或版面问题"]
}
```

这一轮模型被明确限制：

- 只能转录当前页图片。
- 当前页图片是权威证据，上一页内容只是连续性上下文。
- 不能自己创建新的目录标题。
- 不能判断是否切换目录。
- 不能输出插图锚点。
- 公式尽量用 LaTeX 保留。

第二轮模型调用是结构复核，任务名是 `stage3_review_question_page_structure`。它不再重写正文，而是判断两个问题：

```json
{
  "advance_outline": false,
  "figure_anchors": [
    {
      "label": "图5-1-8 翻滚过山车速度方向图",
      "position_hint": "bottom_right",
      "size_hint": "medium",
      "layout_hint": "diagram_with_caption",
      "nearby_text": "如图5-1-8所示，翻滚过山车从高处冲下",
      "confidence": 0.96
    }
  ],
  "warnings": []
}
```

这里模型只能给语义锚点，不能直接给像素坐标。像 `position_hint`、`size_hint`、`layout_hint`、`nearby_text` 这些字段，是后面本地裁图算法的输入。

这种“两次调用”的好处是把三个问题拆开：

- 正文转录先稳定下来。
- 目录推进单独判断。
- 插图锚点单独生成。

如果把正文、目录切换和图片坐标都塞进一次模型输出，错误会互相污染：正文漏字会影响图片定位，图片定位失败又可能导致目录推进错误。

#### 答案侧：按答案流转录

答案侧由 [code/stage3/phase_30_transcribe_answer/service.py](code/stage3/phase_30_transcribe_answer/service.py) 负责。它和习题侧相似，但约束更少：

- 答案侧不使用习题目录骨架做强挂载。
- 本地维护的是答案流上下文，而不是章节树槽位。
- 默认启用两段式处理：先转录答案正文，再做窗口复核和插图锚点判断。
- 如果上一页存在 `carryover_tail`，会优先使用这段跨页尾巴，而不是把很长的上一页全文都塞给模型。

答案侧这么设计，是因为答案册通常比习题册“干净”：它更像一个按顺序排列的答案流，主要难点是跨页解析、页眉页脚干扰、答案图归属和题号重复，而不是复杂目录挂载。

#### 跨页内容：滑窗和 carryover_tail

教辅里很常见的情况是：题干在一页开头，选项跨到下一页；或者答案解析上页只写到一半，下页继续解释。如果逐页独立 OCR，会出现两个问题：

- 上一页尾部的半句话被当成完整内容。
- 下一页开头的内容失去归属，不知道接在哪道题后面。

`stage3` 用本地状态显式维护跨页信息：

- `current_page`：当前页图片。
- `next_page_preview`：下一页只作为结构复核时的预览，不能用来替代当前页正文。
- `previous_page_context`：上一页已确认的正文片段。
- `carryover_tail`：模型认为需要带到下一页继续拼接的尾巴。
- `active_outline_slot`：习题侧当前挂载的目录槽位。
- `recent_outline_titles`：最近处理过的目录主题，帮助判断是否已经进入下一节。

这也是项目里“本地状态机 + 大模型局部判断”的典型设计：模型负责看图和理解当前页，本地代码负责页序、目录槽位、断点、回填和可追溯记录。项目没有依赖远端会话的自动记忆，而是每次把必要上下文显式拼出来。

#### 插图处理：从语义锚点到可追溯图片资产

题目里的图不能简单丢掉。物理、化学、地理、数学题里，很多答案依赖图像本身：轨迹图、受力图、实验装置、流程图、地图、函数图像、表格化示意图。`stage3` 的策略是保留图像资产层，而不是把所有图强行转成文字。

插图处理大致分为下面几步：

```mermaid
flowchart TD
    A[结构复核输出 figure_anchors] --> B[localize_anchors_with_model 粗定位]
    B --> C[prepare_page_for_detection 遮罩和版面预处理]
    C --> D[Paddle Layout 或 OpenCV 备用检测]
    D --> E[生成 figure / image / chart 候选框]
    E --> F[排除 table / header / footer / page_number 等区域]
    F --> G[anchor_roi + semantic_box_scoring]
    G --> H{分数是否足够}
    H -->|严格通过| I[裁出 cropped_from_page]
    H -->|边界情况| J[rescue 裁切]
    H -->|仍不可靠| K[复制整页 page_placeholder]
    I --> L[生成 FigureAsset]
    J --> L
    K --> L
    L --> M[placement_review 回填 Markdown]
```

裁图不是让模型直接画框，而是“模型给语义线索，本地图像算法找候选框”。本地默认优先使用 Paddle 版面检测，识别 `figure`、`image`、`chart` 等候选区域，同时排除 `table`、`formula`、`header`、`footer`、`page_number` 等容易误裁的区域。Paddle 不可用或效果不稳定时，会走 OpenCV 备用检测。

候选框会按语义和版面线索综合打分，主要依据包括：

```text
total_score =
  position_score * 0.40
  detector_score * 0.20
  size_score * 0.15
  label_prior * 0.10
  caption_match * 0.10
  graphic_sanity * 0.05
  - page_penalty * 0.10
```

这里的含义是：

- `position_score`：候选框是否符合模型给出的 `position_hint`。
- `detector_score`：版面检测自身对该候选框的置信度。
- `size_score`：候选框大小是否符合 `small`、`medium`、`large`、`full_width`。
- `label_prior`：候选区域是否更像图，而不是表格、公式块或页眉。
- `caption_match`：附近是否能匹配到图号、图注或 `nearby_text`。
- `graphic_sanity`：区域内部是否有足够的线条、图形、灰度变化等图像特征。
- `page_penalty`：避免在不可靠时把整页或远处无关内容硬裁进来。

如果严格裁切阈值不够，本地会尝试 rescue；如果仍然不可靠，不会假装成功，而是生成 `page_placeholder`，把整页作为占位图复制进去，并在 `figure_assets.json` 中记录 `fallback_reason`、`crop_strategy` 和原始 `anchor_payload`。这保证了结果可审计：宁可保留一张可回查的整页图，也不悄悄裁错图。

裁图成功后，Markdown 中会出现类似这样的内容：

```md
<!-- {"figure_id": "question_fig_0001", "source_page_name": "page_0005.png", "label": "图5-1-8 翻滚过山车速度方向图"} -->
图片引用：figures/question/page_0005_0006.png
```

而 `figure_assets.json` 会记录更完整的信息：

```json
{
  "figure_id": "question_fig_0001",
  "doc_kind": "question",
  "source_page_name": "page_0005.png",
  "source_page_no": 5,
  "outline_id": "node_0002",
  "label": "图5-1-8 翻滚过山车速度方向图",
  "relative_path": "figures/question/page_0005_0006.png",
  "asset_kind": "cropped_from_page",
  "bbox_px": [234, 1763, 678, 2196],
  "crop_confidence": 0.705,
  "placement_reason": "nearby_text matched the paragraph mentioning 图5-1-8"
}
```

`placement_review` 负责把图片放回合适的位置。它优先用 `nearby_text` 在当前页 Markdown 块中做本地匹配，如果局部匹配不稳定，再用模型复核。这样图片不是“统一堆到页末”，而是尽量插回题干、解析或图注附近。

#### 真实样例：物理必修 2 的图文回填

在 `教材完全解读 高中物理 人教版 必修2` 样例中，`stage3` 把第五章“抛体运动 / 第1节 曲线运动”的习题页和答案页转成 Markdown，并把 P5 的多张物理图裁成独立资产。

<p>
  <img src="docs/assets/physics_b2_stage2_stage4_showcase/question_page_0005_0003.png" alt="图5-1-1 速度方向切线示意" width="220" />
  <img src="docs/assets/physics_b2_stage2_stage4_showcase/question_page_0005_0005.png" alt="图5-1-7 篮球轨迹速度方向题" width="220" />
  <img src="docs/assets/physics_b2_stage2_stage4_showcase/question_page_0005_0006.png" alt="图5-1-8 翻滚过山车变式题" width="220" />
</p>

题目侧代表片段是 `变式1`：

```text
**变式1** 答案见P152

（2020·武汉调考）翻滚过山车是大型游乐园里的一种比较刺激的娱乐项目。
如图5-1-8所示，翻滚过山车从高处冲下，过 M 点时速度方向如图所示，
在圆形轨道内依次经过 A、B、C 三点，下列说法中正确的是（ ）。
```

答案侧也会保留解析图：

<p>
  <img src="docs/assets/physics_b2_stage2_stage4_showcase/answer_page_0152_0001.png" alt="P152 变式1答案图" width="260" />
</p>

答案侧代表片段是：

```text
变式1 B
【解析】翻滚过山车经过 A、B、C 三点的速度方向如图所示，
由图判断选项 B 正确，选项 A、C 错误。
```

这个例子能说明 `stage3` 的产物不是“纯文字 OCR 结果”，而是把题目、答案、页码、章节归属、图像资产和插图位置放进同一个可继续处理的结构里。后续 `stage4` 才能利用题干对象、选项、答案解析和插图线索，判断它们是不是同一道题。

#### 真实样例：2026 解题觉醒化学的规模

本地 `deliverables/` 归档目录中保留过一个完整样例 `2026解题觉醒化学`。它的 `stage3` 实际运行结果为：

- 目录槽位：`274` 个。
- 实际正文转录槽位：`223` 个。
- 习题页转录：`212` 页。
- 答案页转录：`176` 页。
- 习题插图：`688` 个。
- 答案插图：`407` 个。
- 阶段状态：`completed_with_warning`。

对应产物包括 `stage3_record.json`、习题完整转录 Markdown、答案完整转录 Markdown、`figure_assets.json`、`question_checkpoint.json` 和 `answer_checkpoint.json`。

这个规模能体现 `stage3` 的工程难点：它不是几十页演示，而是要在数百页、上千张图、长时间模型请求和随时可能中断的情况下，把每一步都落盘，让后续匹配阶段可以继续使用。

### Stage4：题答匹配

入口：[code/stage4/service.py](code/stage4/service.py)，CLI 入口是 [code/app/run_stage4.py](code/app/run_stage4.py)

`stage4` 是项目当前最关键的阶段。它的目标不是简单按题号拼接，而是在习题册噪声较多、答案册相对稳定的前提下，把每个答案单元匹配到真正被它回答的那道题。

相关代码：

- [code/app/run_stage4.py](code/app/run_stage4.py)：命令行入口。
- [code/stage4/service.py](code/stage4/service.py)：主状态机，负责指针推进、扩窗、救援、pending 补偿和落盘。
- [code/stage4/agents.py](code/stage4/agents.py)：三类模型调用封装。
- [code/stage4/prompts.py](code/stage4/prompts.py)：提示词渲染。
- [code/stage4/schemas.py](code/stage4/schemas.py)：结构化返回 JSON Schema。
- [code/stage4/models.py](code/stage4/models.py)：`AnswerUnit`、`MatchEntry`、`PendingAnswer`、`MatchState`、`MatchRecord` 等数据模型。
- [code/stage4/config.py](code/stage4/config.py)：窗口大小、扩窗次数、前扫次数、题号救援候选数等参数。
- [code/stage4/render.py](code/stage4/render.py)：生成人工可读的 `matched_preview.md`。

#### 输入

`stage4` 消费的是 `stage3` 已经生成的长 Markdown 和图片资产索引：

```text
workspace/<书名>/03_transcription/
  <书名>_习题_完整转录.md
  <书名>_答案_完整转录.md
  figure_assets.json
```

这时题册和答案册都已经被转成带页码、目录路径、图片引用的 Markdown。`stage4` 不再直接看 PDF，而是在这两份 Markdown 上做跨文档配对。

#### 输出

```text
workspace/<书名>/05_match/
  matched_pairs.json
  match_record.json
  matched_preview.md
  match_checkpoint.json
  match_steps.jsonl
  source_snapshot/
  source_snapshot_manifest.json
```

- `matched_pairs.json`：最终可接受的精确匹配对，默认只包含 `exact`。
- `match_record.json`：完整审计记录，包含 `exact`、`probable`、`pending`、`unresolved`、状态指针、warning 和 prompt 版本。
- `matched_preview.md`：给人看的预览版，把答案块插回题目后面。
- `match_checkpoint.json`：断点恢复用的轻量状态。
- `match_steps.jsonl`：每一步模型判断和本地动作，用来排查为什么推进、扩窗或挂起。
- `source_snapshot/`：冻结进入 `stage4` 时的源 Markdown 和图片资产索引，避免续跑时上游文件变化导致错位。

#### 为什么以答案册为主指针

`stage4` 的主指针放在答案侧，因为答案册通常比习题册更干净。习题册里会混有知识点讲解、方法总结、例题、变式、栏目说明、页眉页脚和题组导语。如果从习题册主推进，就会把大量非配对目标也当成“待匹配题目”。

答案册更像一个有序答案流，所以项目先锁定“当前答案单元”，再去习题册的局部窗口里找它真正回答的题。

题号只能当弱线索，不能当主键：

- 不同章节都会重复出现 `1、2、3`。
- 有些答案写成 `1.C`，有些题是 `3～4题` 共用材料。
- 有些答案册省略题干，只写答案和解析。
- 习题册中会出现例题、变式、栏目编号。
- 目录标题和页码可能滞后、跨页或被 OCR 误识别。

所以 `stage4` 判断的不是“两段文本是否相似”，也不是“题号是否一样”，而是：这段答案/解析是不是本来就在回答当前窗口中的某一道具体题。

#### 总体状态机

```mermaid
flowchart TD
    A[answer_cursor 当前行] --> B[答案窗口定位器]
    B --> C{是否得到答案单元}
    C -->|candidate_ready| D[创建 active_answer_unit]
    C -->|skip_non_answer_block| A
    C -->|need_more_answer_context| B
    D --> E[取 question_cursor 局部窗口]
    E --> F[习题窗口匹配器]
    F --> G{decision}
    G -->|accept_exact| H[写入 matched_pairs.json]
    G -->|accept_probable| I[写入 match_record 但不进最终 exact]
    G -->|need_more_question_context| J[扩窗]
    G -->|no_match_yet| K[前扫]
    G -->|overshot_suspected| L[进入 pending]
    H --> M[推进答案和习题指针]
    I --> M
    J --> E
    K --> E
    L --> M
```

这张图里，模型只负责局部判断；本地 Python 状态机负责：

- 当前处理到哪一行答案。
- 当前习题窗口从哪里开始。
- 哪些答案已经形成 `answer_unit`。
- 哪些匹配已经是 `exact` 或 `probable`。
- 哪些答案需要进入 `pending` 等后续锚点补偿。
- 哪些答案证据不足，需要标成 `unresolved`。
- 中断后从哪个 checkpoint 恢复。

#### 习题起点扫描

习题 Markdown 开头可能有前言、公式表、目录残留、栏目说明，所以 `stage4` 先用 `question_start_locator` 找真正习题从哪里开始。

```mermaid
flowchart TD
    A[读取习题 Markdown 前缀] --> B[模型 question_start_locator]
    B --> C{decision}
    C -->|found_start| D[question_cursor = start_line]
    C -->|use_document_start| E[question_cursor = 1 或本地 fallback]
    C -->|need_more_question_prefix| F{还能扩前缀窗口吗}
    F -->|能| G[扩大扫描行数后重试]
    F -->|不能| H[本地规则 fallback]
    G --> B
    D --> I[写 checkpoint 和 step]
    E --> I
    H --> I
```

对应提示词在 [code/stage4/prompts.py](code/stage4/prompts.py)，返回 schema 在 [code/stage4/schemas.py](code/stage4/schemas.py)。返回类型只有三种：

```text
found_start
need_more_question_prefix
use_document_start
```

#### 答案单元定位

答案侧每次从 `answer_cursor` 拉一个窗口，判断离起点最近的内容是否已经形成可匹配答案块。

```mermaid
flowchart TD
    A([answer_cursor 当前行]) --> B[取答案窗口]
    B --> C[模型判断 answer locator]
    C --> D{decision}
    D -->|candidate_ready| E[锁定 active_answer_unit]
    E --> E2[分配 question_lane_key<br/>重置习题扩窗和前扫计数]
    D -->|skip_non_answer_block| F[跳过泛标题/栏目/总结/非答案块]
    F --> F2[answer_cursor 移到下一个本地答案锚点]
    D -->|need_more_answer_context / weak_boundary| G{还能扩答案窗口吗}
    G -->|能| H[answer_window_expands + 1]
    G -->|不能| I[记录 warning<br/>本地锚点恢复 answer_cursor]
    D -->|at_end| J([finished = true])
```

答案定位器的关键约束是：

- 它不是全书搜索，也不能自由移动指针。
- 它只判断当前窗口里离起点最近的内容。
- 只有边界足够稳定、且确实在回答一道具体题时，才返回 `candidate_ready`。
- 如果只是“答案解析”“方法总结”“题后反思”这类泛标题或讲解块，返回 `skip_non_answer_block`。

返回的核心结构类似：

```json
{
  "decision": "candidate_ready",
  "block_kind": "matchable_answer_unit",
  "candidate": {
    "raw_label": "2.A",
    "answer_excerpt": "...",
    "analysis_excerpt": "...",
    "source_range": {"start_line": 15, "end_line": 20},
    "unit_confidence": 0.99,
    "boundary_confidence": 0.98
  }
}
```

本地代码还会对模型结果做校验和修正：如果 `source_range` 反向、越出当前答案窗口，或者候选其实只是泛标题，就不会创建 `AnswerUnit`，而是降级为扩窗、跳过或 warning。

#### 习题窗口匹配

有了 `active_answer_unit` 后，系统从当前 `question_cursor` 拉一个习题窗口，让模型判断窗口里是否有真正被该答案回答的题。

```mermaid
flowchart TD
    A([已有 active_answer_unit]) --> B[取当前 question_window]
    B --> C[模型判断 question matcher]
    C --> D{decision}
    D -->|accept_exact / accept_probable| R{matched_range 合法且在当前窗口内}
    R -->|是: accept_exact| E[写 exact<br/>进入 matched_pairs]
    R -->|是: accept_probable| P[写 probable<br/>仅保留在 match_record]
    R -->|否| N[降级为 need_more_question_context<br/>记录 warning]
    D -->|need_more_question_context| Q{还能扩习题窗口吗}
    N --> Q
    Q -->|能| Q1[question_window_expands + 1]
    Q -->|不能| S{还能向前扫描吗}
    D -->|no_match_yet| S
    S -->|能| S1[question_cursor 前移<br/>forward_scan_count + 1]
    S -->|不能| L{题号救援是否命中}
    L -->|accept_exact| E
    L -->|accept_probable| P
    L -->|无命中| U[写 unresolved<br/>推进答案]
    D -->|ambiguous / wrong_candidate_kind| L
    D -->|overshot_suspected| O{题号救援是否命中}
    O -->|命中| E
    O -->|无命中| W[写 pending<br/>推进答案]
    E --> Z([推进 answer_cursor 和 question_cursor])
    P --> Z
```

关键规则：

- `accept_exact` 必须带合法 `matched_range`，且范围不能超出当前窗口，否则本地强制降级。
- `accept_probable` 会保存在 `match_record.json`，但默认不会进入最终数据集。
- `need_more_question_context` 优先扩窗，`no_match_yet` 优先前扫。
- 如果怀疑找过头，当前答案进入 `pending`，等后续稳定锚点出现后再补偿。
- 题号救援只作为局部兜底，不能绕过顺序约束。

模型返回类型包括：

```text
accept_exact
accept_probable
no_match_yet
overshot_suspected
wrong_candidate_kind
ambiguous
need_more_question_context
```

本地代码会调用 `_normalize_match_response_to_window` 校验 `matched_range`。如果模型返回了窗口外范围，例如把全书某行当成匹配行，本地会把它降级为 `need_more_question_context`，并在 `warnings` 里记录越界原因。

#### Pending 补偿

`pending` 解决的是“当前答案疑似找过头，但后续稳定匹配可以把搜索区间夹出来”的问题。

```mermaid
flowchart TD
    A([matcher 返回 overshot_suspected]) --> B{题号救援是否命中}
    B -->|命中 exact/probable| C[直接记录救援结果]
    B -->|无命中| D[当前答案进入 pending]
    D --> E[继续处理后续答案]
    E --> F{后续产生同 lane 的 exact 锚点}
    F -->|否| E
    F -->|是| G[用前后 exact 锚点收缩补偿窗口]
    G --> H[在补偿窗口里再次调用 question matcher]
    H --> I{补偿 decision}
    I -->|accept_exact| J[写 exact<br/>移出 pending]
    I -->|accept_probable| K[写 probable<br/>移出 pending]
    I -->|仍不稳定且不是 final_pass| L[保留 pending<br/>记录 retry_reason]
    I -->|final_pass 仍失败| M[写 unresolved<br/>移出 pending]
```

补偿窗口只在同一个 `question_lane_key` 内构造，避免章节重新编号时跨章节误配。最终收尾阶段仍无法补偿的 pending 才会变成 `unresolved`。

#### Lane cursor 和章节重新编号

很多教辅每个章节都会重新从 `1` 开始编号。`stage4` 用 `question_lane_key` 区分不同编号通道：

- `_assign_question_lane_key` 会检查当前答案标签的数字是否小于上一题；如果从 `20` 回到 `1`，通常说明进入了新章节或新题组，创建新 lane。
- `question_lane_cursors` 为每个 lane 单独记住习题侧推进位置。
- `_restore_question_cursor_for_active_lane` 会在处理当前答案单元前，把 `question_cursor` 恢复到对应 lane 的位置。
- pending 补偿也只在同 lane 内找前后 exact 锚点。

这个设计是为了处理“每节都从 1 开始”的教辅，而不是把全书题号强行看成唯一递增序列。

#### 窗口配置

默认配置在 [code/stage4/config.py](code/stage4/config.py)：

| 配置 | 默认值 | 作用 |
| --- | ---: | --- |
| `question_start_scan_initial_lines` | `320` | 习题起点初始扫描行数 |
| `question_start_scan_expand_lines` | `160` | 习题起点每次扩窗行数 |
| `question_start_scan_max_expands` | `4` | 习题起点最多扩窗次数 |
| `answer_window_initial_lines` | `80` | 答案定位初始窗口 |
| `answer_window_expand_lines` | `40` | 答案定位扩窗行数 |
| `answer_window_max_expands` | `3` | 答案定位最多扩窗次数 |
| `question_window_initial_lines` | `120` | 习题匹配初始窗口 |
| `question_window_expand_lines` | `80` | 习题匹配扩窗或前扫步长 |
| `question_window_max_expands` | `2` | 单个答案最多扩习题窗口次数 |
| `max_forward_scans_per_answer` | `6` | 单个答案最多向后扫描次数 |
| `question_label_rescue_max_candidates` | `8` | 题号救援最多候选窗口数 |
| `question_label_rescue_window_lines` | `220` | 题号救援窗口最大行数 |

这些参数让模型判断始终限制在局部窗口里，避免一次性把整本书交给模型，也方便出错时从 steps 里定位是哪一步窗口不够、前扫过多或救援失败。

#### 大模型提示词合同

`stage4` 有三类模型任务，每类都有严格 schema：

1. 习题起点扫描器：找真正的习题起始行。

```text
You are the stage4 question-book prefix scanner.
Inspect only the provided leading section of the exercise-book markdown.
Ignore front matter such as formula tables, catalogue pages, prefaces, notices, and literacy summaries.
Find the earliest line where real solvable exercise content starts.
```

2. 答案窗口定位器：把答案侧当前窗口切出一个可匹配答案单元。

```text
你是 stage4 的答案窗口定位器。
你的任务不是全书搜索，也不是自由移动指针。
你要判断：当前窗口里离起点最近的内容，是否已经形成一个真正可匹配的答案单元。
只有当边界足够稳定、且它确实像在回答一道具体题时，才返回 candidate_ready。
```

3. 习题窗口匹配器：判断当前答案单元是否在习题窗口里找到对应题。

```text
你是 stage4 的习题窗口匹配器。
你只能根据当前答案单元和当前习题窗口，判断窗口内是否存在真正被该答案回答的题。
你判断的不是知识点相似，而是是否在回答同一道具体题。
只有唯一稳定命中时才返回 accept_exact。
```

这个合同很重要：模型不能“看起来知道答案在哪”就跳出窗口自由搜索；它必须在给定窗口内返回结构化决策，本地代码再决定下一步。

#### Python 逻辑判断

`stage4` 的核心价值不在于“问了模型一次”，而在于模型输出后的本地状态机。几个关键判断如下：

- 习题起点扫描：`found_start` 直接设置 `question_cursor`；`need_more_question_prefix` 先扩前缀；扩窗耗尽后用本地 fallback。
- 答案定位：`candidate_ready` 创建 `AnswerUnit`；`skip_non_answer_block` 跳到下一个答案锚点；`need_more_answer_context` 和 `weak_boundary` 扩窗；`at_end` 结束。
- 习题匹配：`accept_exact` 写入精确匹配并推进双指针；`accept_probable` 只写审计记录；`no_match_yet` 前扫；`need_more_question_context` 扩窗；`ambiguous`、`wrong_candidate_kind`、`overshot_suspected` 先尝试题号救援。
- 模型范围校验：`accept_exact/accept_probable` 必须带合法 `matched_range`，且范围必须在当前窗口内，否则降级并写 warning。
- 题号救援：根据答案标签提取 token，在习题侧找候选 anchor，按 lane、距离、标题重合度排序，最多取若干候选窗口再次匹配。
- lane cursor：当答案编号回退时创建新 lane，每个 lane 维护自己的习题 cursor，避免跨章节错配。
- pending 补偿：用同 lane 前后 exact 锚点夹出补偿窗口，重新匹配 pending 答案；最终仍失败才写 `unresolved`。
- 异常恢复：答案定位或习题匹配异常时不会整本崩掉，而是记录 warning、写 step、把当前答案跳过或标 unresolved，并继续处理后续内容。

#### 状态结果

`stage4` 把结果分成四类：

| 状态 | 含义 | 是否进入 stage5 默认导出 |
| --- | --- | --- |
| `exact` | 证据充分，自动接受 | 是 |
| `probable` | 基本可信，但建议抽检 | 否 |
| `pending` | 暂时挂起，等待后续锚点补偿 | 否 |
| `unresolved` | 证据不足，不自动配 | 否 |

这种分级比“一刀切全部匹配”更稳。题答关系一旦配错，后面入库和训练数据都会被污染，所以项目宁愿保留 `pending/unresolved`，也不强行制造错误匹配。

#### 真实产物示例

阶段3-4归档样例里有一组 `2026解题觉醒化学` 的真实结果，主要文件包括 `match_record.json`、`match_checkpoint.json`、`matched_pairs.json`、`matched_preview.md` 和 `match_steps.jsonl`。

这次运行的统计结果：

- 策略版本：`stage4_v2_matchable_answer_units_nonstop`
- 答案单元：`563` 个
- 匹配判断：`532` 个
- `exact`：`526` 个
- `probable`：`6` 个
- `pending`：`20` 个
- `unresolved`：`11` 个
- 阶段状态：`completed_with_warning`

`matched_pairs.json` 中每一对都会保留答案、习题、来源行区间、图片引用和匹配证据，开头类似：

```json
{
  "pair_id": "pair_000001",
  "status": "exact",
  "answer": {
    "answer_unit_id": "answer_000001",
    "raw_label": "1.C"
  },
  "question": {
    "catalog_path_text": "2026解题觉醒化学 > 2026 高考创新题型速递 > 命题新动向1 热点情境",
    "question_excerpt": "1. 《前沿科技》“极地破冰”“太空养鱼”等彰显了我国科技发展的巨大成就。 下列说法正确的是（ ）"
  },
  "match": {
    "decision": "accept_exact",
    "confidence": 0.99,
    "reason": "当前答案单元“1.C”与窗口起始处的第1题形成唯一稳定对应。"
  }
}
```

`matched_preview.md` 则把答案块插回习题后面，方便人工直接审阅：

```md
1. 《前沿科技》“极地破冰”“太空养鱼”等彰显了我国科技发展的巨大成就。 下列说法正确的是（ ）

<!-- stage4_match: {"pair_id": "pair_000001", "status": "exact", "confidence": 0.99, "order_index": 1} -->
> [答案匹配]
> 状态：exact
> 题号：1.C
> 解析摘要：A(×)破冰过程中无新物质生成，是物理变化……
```

到这一步，项目已经不只是有两份转录文档，而是能把答案解析插回题目后面，并且保留每一对匹配的证据、来源、状态和图片路径。

### Stage5：最终导出

入口：[code/stage5/service.py](code/stage5/service.py)

`stage5` 汇总 `stage4` 的精确匹配结果，复制图片资源，导出最终可交付数据集。

默认只导出 `exact` 匹配，`probable` 和 `unresolved` 作为审计信息保留在匹配记录中。

主要输出：

```text
result/<书名>/
  <书名>-习题合集.json
  <书名>-md预览.md
  full_transcription/
  images/
  stage5_record.json
```

## 真实样例

### Stage0-2 样例：2026高考一遍过化学

本地归档中保留过一组真实处理结果，包含标准化后的习题 PDF、答案 PDF、`stage1_manifest.json`、`catalogue_manifest.json`、`question_dictionary.json` 和目录文档骨架 Markdown。

`stage1` 结果：

- 习题册渲染出 `200` 页，答案册渲染出 `120` 页。
- 从习题册中抽出目录页 `6` 页。
- 识别并移走废页：习题 `1` 页，答案 `2` 页。
- 识别到习题册文件页码相对印刷页码的偏移是 `+7`。

`习题_page_-0005.png` 这样的负页码不是错误，而是页码校正后的结果：它表示这页在正文印刷第 1 页之前，属于目录或前置页，不应该直接混进正文转录。

`stage2` 结果：

- 输入目录页：`6` 页。
- 输出目录条目：`228` 条。
- 归纳出的主层级模式：`3` 类。

`question_dictionary.json` 中可以看到自动归纳出的层级规则：

```json
{
  "level_patterns": [
    {
      "level": 1,
      "patterns": ["^专题[一二三四五六七八九十]+\\s"]
    },
    {
      "level": 2,
      "patterns": ["^考点\\d+\\s", "^(专项|专题)\\d+\\s.*"]
    },
    {
      "level": 3,
      "patterns": ["^考情\\d+\\s", "^命题点\\d+\\s.*"]
    }
  ]
}
```

目录骨架 Markdown 同时保留人可读结构和机器可用元数据，例如：

```md
标题层级：专题一 物质的组成、分类及变化
  子层级：考点1 物质的分类及转化
<!-- {"outline_id": "node_0002", "refs": {"ref_1": 1}, "start_page_no": 1} -->
> refs: 1

    子层级：考情1 物质的组成和分类 3年42卷24考
    子层级：考情2 物质的性质与变化 3年42卷32考
```

### Stage1-5 样例：教材完全解读 高中物理 人教版 必修2

这本书的完整结果保存在：

```text
F:\教材结果\教材完全解读 高中物理 人教版 必修2
```

这里选一个具体片段展示整条流水线的实际变化：

- 书名：`教材完全解读 高中物理 人教版 必修2`
- 章节：`第五章 抛体运动 / 第1节 曲线运动`
- 题目：`变式1`，翻滚过山车速度方向题
- 习题页：P5，Stage1 图片为 `page_0005.png`
- 答案页：P152，Stage1 图片为 `page_0152.png`
- Stage4 匹配编号：`pair_000001`
- 最终结果：Stage5 导出 `214` 对题答数据

#### Stage1：PDF 被切成可追踪页面图片

`stage1` 先把习题册和答案册渲染成统一命名的页面图片，并校正 PDF 页序和书内印刷页码之间的偏移。

这一页题目在 `pages_manifest.jsonl` 中的记录是：

```json
{
  "page_no": 5,
  "image_path": ".../00_cut_raw_image/教材完全解读 高中物理 人教版 必修2_习题/page_0005.png",
  "rendered_pdf_page_no": 16,
  "original_page_no": 16,
  "image_width_px": 1781,
  "image_height_px": 2600,
  "render_dpi": 200
}
```

答案页 P152 是答案册的第一页，但被重编号成书内答案页码：

```json
{
  "page_no": 152,
  "image_path": ".../00_cut_raw_image/教材完全解读 高中物理 人教版 必修2_答案/page_0152.png",
  "rendered_pdf_page_no": 1,
  "original_page_no": 1,
  "image_width_px": 1783,
  "image_height_px": 2600,
  "render_dpi": 200
}
```

`stage1_record.json` 中可以看到这本书的页面处理结果：

- 习题册 `page_no_offset = 11`，说明 PDF 第 16 页对应书内 P5。
- 答案册 `page_no_offset = -151`，说明答案 PDF 第 1 页对应书内 P152。
- 习题册抽出目录页 `5` 页，移走废页 `8` 页。
- 答案册没有目录页，移走废页 `2` 页。

<p>
  <img src="docs/assets/physics_b2_stage1_stage5_flow/stage1_question_page_0005.jpg" alt="Stage1 习题页 P5" width="260" />
  <img src="docs/assets/physics_b2_stage1_stage5_flow/stage1_answer_page_0152.jpg" alt="Stage1 答案页 P152" width="260" />
</p>

到这一步，项目还没有理解题目内容，只是把 PDF 变成了可追踪、可重跑、可按页引用的图片序列。

#### Stage2：目录页变成章节骨架

`stage2` 读取 `stage1` 分离出的目录页，生成目录 JSON 和目录骨架 Markdown。这本书的 `stage2_record.json` 显示：

- 输入目录页：`5` 页。
- 标注目录条目：`178` 条。
- 归纳层级模式：`4` 类。
- 输出：`question_dictionary.json` 和 `教材完全解读 高中物理 人教版 必修2_习题_目录文档骨架.md`。

对应到本题所在片段，目录骨架已经整理成：

```text
H2 第五章 抛体运动
  H3 第1节 曲线运动
      refs: 5 | 8 | 152
    H4 知识点1 曲线运动的速度及其运动性质
        refs: 5
    H4 知识点2 物体做曲线运动的条件
        refs: 5
    H4 能力点1 物体做直线运动和曲线运动条件的讨论
        refs: 6
```

这里的 `refs: 5 | 8 | 152` 很关键：它说明目录中已经出现了题目页 P5、练习页 P8 和答案页 P152 的弱线索。后续 `stage3` 不会硬按目录页码切正文，但会用这个骨架帮助正文挂到正确章节下。

#### Stage3：页面图片变成带图 Markdown

`stage3` 读取 `page_0005.png` 和 `page_0152.png`，把习题册与答案册转成两份长 Markdown，并把题图、答案图从整页中裁出来。

这本书的 `stage3_record.json` 显示：

- 解析目录槽位：`156` 个。
- 可转录槽位：`130` 个。
- 习题页转录：`149` 页。
- 答案页转录：`39` 页。
- 习题插图：`469` 个。
- 答案插图：`59` 个。

题目侧在 `习题_完整转录.md` 中变成：

```text
**变式1** 答案见P152

（2020·武汉调考）翻滚过山车是大型游乐园里的一种比较刺激的娱乐项目。
如图5-1-8所示，翻滚过山车（可看成质点）从高处冲下，过M点时速度方向如图所示，
在圆形轨道内依次经过A、B、C三点，下列说法中正确的是（ ）。

图像资产：figures/question/page_0005_0006.png
```

对应插图元数据中可以看到：

```json
{
  "figure_id": "question_fig_0006",
  "source_page_name": "page_0005.png",
  "source_page_no": 5,
  "outline_id": "node_0005",
  "label": "图5-1-8",
  "relative_path": "figures/question/page_0005_0006.png",
  "asset_kind": "cropped_from_page",
  "bbox_px": [1125, 1753, 1463, 2048],
  "crop_confidence": 0.7211977321700545,
  "placement_mode": "llm_verified",
  "placement_confidence": 0.97
}
```

答案侧在 `答案_完整转录.md` 中变成：

```text
变式1 B
【解析】翻滚过山车经过 A、B、C 三点的速度方向如图所示，
由图判断选项 B 正确，选项 A、C 错误。
用直尺和三角板作 M 点速度方向的平行线且与圆相切于 N 点，
过山车过 N 点时速度方向与 M 点相同，选项 D 错误。

图像资产：figures/answer/page_0152_0001.png
```

<p>
  <img src="docs/assets/physics_b2_stage1_stage5_flow/stage5_question_page_0005_0006.png" alt="Stage3/5 题目图 图5-1-8" width="260" />
  <img src="docs/assets/physics_b2_stage1_stage5_flow/stage5_answer_page_0152_0001.png" alt="Stage3/5 答案图 变式题图" width="260" />
</p>

到这一步，项目已经从“整页图片”变成了“有章节路径、有页码、有图像资产、有 Markdown 正文”的结构化文本。

#### Stage4：答案和题目完成 exact 匹配

`stage4` 读取两份长 Markdown，不再直接看 PDF。它以答案册为主指针，先定位答案单元 `变式1`，再在习题册局部窗口中寻找对应题目。

`matched_pairs.json` 中该题的结果是：

```json
{
  "pair_id": "pair_000001",
  "status": "exact",
  "answer_label": "变式1",
  "confidence": 0.99,
  "question_page_no": 5,
  "answer_page_no": 152,
  "catalog_path": "教材完全解读 高中物理 人教版 必修2 > 第五章 抛体运动 > 第1节 曲线运动 > 知识点1 曲线运动的速度及其运动性质"
}
```

模型给出的核心判断理由是：窗口内存在与答案单元 `变式1` 唯一稳定对应的题目。题号一致，题干中的“翻滚过山车、M、A、B、C、速度方向”和答案解析逐项对应，答案不是仅仅知识点相似，而是在回答这道具体题。

匹配证据包括：

- 题目端 `变式1` 明确标注 `答案见P152`。
- 答案端从 P152 的 `变式1 B` 开始。
- 题干对象是翻滚过山车，答案解析也围绕翻滚过山车。
- 题目选项 A、B、C、D 分别讨论速度方向，答案解析逐项解释。
- 题目图 `图5-1-8` 和答案图 `变式题图` 都描述同一个圆轨道速度方向问题。

这一步的结果说明：项目不是按题号机械拼接，而是在有序约束下，用局部窗口和模型判断确认“这段答案是否真的回答这道题”。

#### Stage5：导出训练可用的题答数据对

`stage5` 把 `stage4` 的匹配结果整理成最终交付物：

```text
result/
  stage5_record.json
  教材完全解读 高中物理 人教版 必修2-习题合集.json
  教材完全解读 高中物理 人教版 必修2-md预览.md
  images/
    question/
    answer/
```

`stage5_record.json` 中的结果：

```json
{
  "status": "completed",
  "warning_count": 0,
  "pair_count": 214
}
```

最终 JSON 中，`pair_000001` 已经是一条可以用于训练、检索或人工审核的数据对：

```json
{
  "pair_id": "pair_000001",
  "catalog_path_text": "教材完全解读 高中物理 人教版 必修2 > 第五章 抛体运动 > 第1节 曲线运动 > 知识点1 曲线运动的速度及其运动性质",
  "question": {
    "markdown": "**变式1** 答案见P152 ... 图像：images/question/page_0005_0006.png",
    "source_range": {
      "source_relpath": "03_transcription/教材完全解读 高中物理 人教版 必修2_习题_完整转录.md",
      "start_line": 168,
      "end_line": 183,
      "page_no": 5,
      "outline_id": "node_0005"
    },
    "figure_relpaths": [
      "images/question/page_0005_0006.png",
      "images/question/page_0005_0003.png",
      "images/question/page_0005_0004.png",
      "images/question/page_0005_0005.png"
    ]
  },
  "answer": {
    "raw_label": "变式1",
    "markdown": "变式1 B 【解析】翻滚过山车经过 A、B、C 三点的速度方向如图所示 ... 图像：images/answer/page_0152_0001.png",
    "source_range": {
      "source_relpath": "03_transcription/教材完全解读 高中物理 人教版 必修2_答案_完整转录.md",
      "start_line": 9,
      "end_line": 14,
      "page_no": 152
    },
    "figure_relpaths": [
      "images/answer/page_0152_0001.png"
    ]
  }
}
```

这个例子完整展示了同一个题目从 Stage1 到 Stage5 的形态变化：

```text
PDF 页面
  -> page_0005.png / page_0152.png
  -> 第五章 / 第1节 / 知识点1 的目录骨架
  -> 习题 Markdown + 答案 Markdown + cropped_from_page 插图
  -> exact 匹配 pair_000001，confidence 0.99
  -> 最终 JSON 题答对 + Markdown 预览 + images/question 和 images/answer
```

## 目录和产物约定

推荐输入目录：

```text
source_file/
  书名A/
    书名A_习题.pdf
    书名A_答案.pdf
  书名B/
    书名B_习题.pdf
    书名B_答案.pdf
```

运行后主要目录：

```text
workspace/
  书名A/
    00_cut_raw_image/
    01_manifest/
    02_dictionary/
    03_transcription/
    05_match/

result/
  书名A/
    书名A-习题合集.json
    书名A-md预览.md
    full_transcription/
    images/
```

说明：stage 名称是 `stage0` 到 `stage5`，但工作目录历史上使用 `00/01/02/03/05/result`，所以没有单独的 `04_*` 文件夹，`stage4` 输出落在 `05_match/`。

## 运行方式

### 本地 UI

日常批量处理建议使用 UI：

```powershell
python code/app/run_pipeline_ui.py --host 127.0.0.1 --port 8000
```

浏览器打开：

```text
http://127.0.0.1:8000
```

UI 支持：

- 整本重跑
- 从指定 stage 继续跑
- 只跑单个 stage
- 清理阶段输出
- 停止当前阶段
- 查看任务状态和错误信息

### 命令行全链路

```powershell
python code/app/run_pipeline.py --source-root source_file --workspace-root workspace --provider-profile stage0_primary
```

### 单阶段调试

```powershell
python code/app/run_stage0.py --source-root source_file
python code/app/run_stage1.py --source-root source_file --workspace-root workspace
python code/app/run_stage2.py --workspace-root workspace
python code/app/run_stage3.py --book-root workspace/你的书名
python code/app/run_stage4.py --output-dir workspace/你的书名/03_transcription --provider-profile stage0_primary
python code/app/run_stage5.py --book-name 你的书名 --workspace-root workspace --result-root result
```

## 环境准备

建议 Python `3.12+`。

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -U pip
python -m pip install httpx "langgraph>=0.2.60,<2" "pydantic>=2.8,<3" fastapi uvicorn pymupdf pillow numpy opencv-python pytest
```

`stage3` 默认使用 Paddle 相关能力做版面检测和插图裁切，通常还需要：

```powershell
python -m pip install paddleocr
```

补充：

- `pymupdf` 对应代码中的 `fitz`。
- `opencv-python` 对应代码中的 `cv2`。
- 如果 `stage0` 要自动转换 `doc/docx`，Windows 下建议安装 Microsoft Word 并可用 `win32com`，或安装 LibreOffice 并设置 `STAGE0_LIBREOFFICE_PATH`。
- 如果安装了 ImageMagick，`stage3` 裁图时会优先使用 `magick`，否则回退到 `cv2`。

## 模型配置

配置文件：

- [code/GPT/config/providers.toml](code/GPT/config/providers.toml)
- [code/GPT/config/providers.example.toml](code/GPT/config/providers.example.toml)

干净仓库可先复制示例：

```powershell
Copy-Item code/GPT/config/providers.example.toml code/GPT/config/providers.toml
```

示例：

```toml
active_profile = "stage0_primary"

[profiles.stage0_primary]
model = "gpt-5"
base_url = "http://127.0.0.1:8317/v1"
api_key = "local-client-key"
reasoning_effort = "high"
max_output_tokens = 1800
request_timeout_seconds = 90.0
```

常用环境变量覆盖：

- `PDFC_PROVIDER_PROFILE`
- `PDFC_API_KEY`
- `PDFC_BASE_URL`
- `PDFC_MODEL`
- `PDFC_REASONING_EFFORT`

测试模型连通性：

```powershell
python code/app/run_model_probe.py
```

## 测试与排查

常用测试命令：

```powershell
python -m pytest
python -m pytest tests/stage4
```

常用检查文件：

- `workspace/<书名>/01_manifest/stage1_manifest.json`
- `workspace/<书名>/02_dictionary/question_dictionary.json`
- `workspace/<书名>/03_transcription/*_完整转录.md`
- `workspace/<书名>/03_transcription/figure_assets.json`
- `workspace/<书名>/05_match/matched_preview.md`
- `workspace/<书名>/05_match/match_record.json`
- `result/<书名>/<书名>-md预览.md`

常见问题：

- UI 里任务是灰色的：通常是任务状态还在运行或上次中断未释放，需要先查看 `_task/task_state.json`。
- `stage3` 找不到 Paddle 相关能力：确认 `paddleocr` 安装完成，或检查当前 Python 环境是否是项目虚拟环境。
- `doc/docx` 没有自动转 PDF：Windows 下优先确认 Microsoft Word 或 LibreOffice 可用，并检查 `STAGE0_LIBREOFFICE_PATH`。
- 想重跑某个阶段：优先用 UI 的阶段级清理和重跑，不要手动删整本 workspace。
- `stage4` 完成但有 warning：先看 `match_record.json`、`match_steps.jsonl` 和 `matched_preview.md`，确认是少量 `probable/unresolved` 还是窗口定位异常。
