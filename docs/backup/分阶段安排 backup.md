# 高中数学/物理试卷结构化入库多阶段提示词方案

## 背景任务

我需要批处理一整个文件夹中的高中数学、物理试卷和习题册，教辅，将它们转化为可训练、可审计、可追溯的习题结构化数据，并最终入数据库与导出训练集。

原始文件特点：

- 输入是一个文件夹，里面放满了和 `PDF` 文件。
- 有的有配对，比如习题文档对了答案文档，有的习题和答案在一册
- 部分习题文档是带讲解的教辅，讲解多习题少，例题多
- 文件来源复杂，既有电子版，也有扫描版。
- 文档包含大量符号、公式、插图、复杂版式。
- 题目文档和答案文档经常分开，分装在不同文件中。
- 有些题目和解析会跨页。

本文件是一组按阶段拆分的提示词。每一步只做一类事情，并明确：

- 输入是什么
- 输出是什么
- 输出放在哪个文件夹
- 输出是什么格式
- 下一步如何消费当前结果

## 核心约束

不要引入太多jsonl 之类的索引，直接使用文件名，文件层级，文件目录作为索引，简单直观，文件的命名需要标准

/workspace 是工作区，缓存和留档阶段之间的工作结果

## 关于AI

这是第三方API key配置，只在此项目中生效

```
model_provider = "fox"
# 可配置gpt-5或gpt-5-codex
model = "gpt-5"
# 可配置high medium low minimal
model_reasoning_effort = "high"
disable_response_storage = true

# foxcode配置
[model_providers.fox]
name = "fox"
base_url = "http://127.0.0.1:8317/v1"
wire_api = "responses"
requires_openai_auth = true
```

```
{
  "OPENAI_API_KEY": "local-client-key"
}
```

### 第三方API问题

该网关与 OpenAI 的 `Responses API`  **仅部分兼容** ，似乎是只适配了codeX CLI ,限制了使用行为

**推荐路径：**

* 使用 `POST /responses`
* 使用 严格模式的 `json_schema`
* 使用 内联 `input_image` (Inline)
* 使用 SSE (Server-Sent Events) 解析
* 使用 本地 Token 估算

**不要依赖：**

* `POST /responses/input_tokens` (计算接口)
* `POST /files` (文件上传接口)
* 官方标准的纯 JSON 响应体

---

#### 兼容项 (What Worked)

* `GET /models`
* `POST /responses`
* 将 `input` 作为消息列表 (message list) 发送
* `text.format.type=json_schema`
* 使用 `data:image/...` 的内联 `input_image`
* `reasoning.effort` (推理强度控制)
* `max_output_tokens`
* 基于 `text/plain` 的 SSE 响应流

#### 不兼容项 (What Did Not Work)

* `POST /responses/input_tokens` 返回 `404` 错误
* `POST /files` 返回 `404` 错误
* 假设 `stream:false` 必然返回标准 JSON 格式
* 假设 `input` 可以是纯字符串（必须为列表/数组）

---

#### 行为差异

* **传输格式** ：响应体可能以 SSE 文本形式到达，而非标准 JSON。
* **元数据** ：`response.completed` 可能包含大量供应商注入的自定义元数据。

### 性能问题

## GPT调用方法约束（兼容此特殊第三方API，全阶段通用且必须用）：

### 1.正常调用

### 2.response调用

---

## 零、stage 0(预先准备)：混乱文档归组、重命名PDF

### 输入

- 一个混乱的原始文件夹，不要求事先有固定结构，输入目录固定为：PDF_to_struct_question\source_file
- 文件可能散落在多层目录里
- 文件名可能不规范，题目和答案可能混放
- 

### 处理流程：

用API key, 调用GPT，访问文件目录和文件名， 对文件进行归类和重命名

正确的命名：

xxx（教辅名）_习题.pdf

xxxx（教辅名）_答案.pdf

特别注意，调用GPT API key 的流程要写在 PDF_to_struct_question\code\GPT，要用环境变量存储调用配置

提示词要设计成插槽式，方便我们更换提示词。这套调用方法我们会在后续反复使用

调用可以支持并发

### 输出

\PDF_to_struct_question\source_file目录，变得整齐

接下来的阶段，都支持对一个文档的流水线的操作。也就是多个文档的代码阶段可以并行处理，独立运行，无需排队

---

## 一、stage1：切分，切出干净的习题页和答案页

### 输入

- stage0整理好的整齐目录，输入目录固定为PDF_to_struct_question\source_file

### 1.1处理流程：

批处理切分pdf,pdf转图片

### 输出

PDF_to_struct_question\workspace\教材xxxxx\教材xxxxx_习题\page_0001.png(仅示例，实际进入workspace)

PDF_to_struct_question\workspace\教材xxxxx\教材xxxxx_答案\page_0001.png(仅示例，实际进入workspace)

### 1.2处理流程：

对PDF_to_struct_question\workspace\教材xxxxx\教材xxxxx_习题\page_0001.png

对PDF_to_struct_question\workspace\教材xxxxx\教材xxxxx_答案\page_0001.png

(仅示例，实际进入workspace) 后N页调用大模型检测，删除无意义的封皮页，后记，等页面，直到遇见答案或习题页

### 1.3处理流程：

对PDF_to_struct_question\workspace\教材xxxxx\教材xxxxx_习题\page_0001.png

对PDF_to_struct_question\workspace\教材xxxxx\教材xxxxx_答案\page_0001.png

(仅示例，实际进入workspace) 前N页调用大模型检测，注意几件事（这几件事都是一次大模型提示词的）：

1.删除无意义页面

2.注意页号和实际page000x 的对应关系，找到偏移值

3.标记目录页面，额外分出 PDF_to_struct_question\demo_workspace\教材xxxxx\教材xxxxx_目录

大模型扫描前N页，直到见到第一页习题页

随后调用脚本\PDF_to_struct_question\code\stage1\catalogue_split.py 执行3

调用脚本\PDF_to_struct_question\code\stage1\page_no_offset.py 执行2

### 1.4处理流程：

之前我们提到过部分教材教辅，只有习题册没有答案册

遇到这种情况，这个习题册是答案和习题在一本书里的，答案通常位于习题册的末尾N页，需启动一个最末尾N页的处理流程

对PDF_to_struct_question\workspace\教材xxxxx\教材xxxxx_习题\page_000x.png

最末尾N页执行大模型扫描

大模型先10页10页向前浏览，直到遇到（非答案）页面

然后5页 3页 2页 切分，直到找到习题页和答案页的分界页面

调用脚本\PDF_to_struct_question\code\stage1\prob_ans_dividing_line.py

进行切分

把PDF_to_struct_question\workspace\教材xxxxx\教材xxxxx_习题\page_000x.png

分成

PDF_to_struct_question\workspace\教材xxxxx\教材xxxxx_习题\page_000x.png

PDF_to_struct_question\workspace\教材xxxxx\教材xxxxx_答案\page_000x.png

请注意整个阶段1的执行顺序是有序的，不能乱序

---

## 二、stage2：目录识别

#### 提醒：

目录识别我已经失败多次，这个地方对后续的操作至关重要

为什么失败：因为我要处理各种各样复杂的教材，里面的目录千奇百怪

首先不能写死字段，比如知识点xx  专题xx，我下一本书名字改成  问题xx 都是可以的

接下来要小心，部分教材很喜欢不符合标准层级结构的目录

比如它平时是：第x章/第x节/第x讲   突然多出来一个和第x节等效层级目录的专题xx，或者多出来一个和第x讲等效的 实验xx

部分教材的目录还包括了三列页号，比如  167 221 309  分别对应是什么知识点  习题  讲解  很容易让大模型直接理解成167221309 页  从而被判定无效

针对目录页识别，不能写死字段，不能过多提示，也不能硬编码目录层级名称。

目前阶段2已经落地成下面这一版：

1. 第一轮：逐页忠实抽取目录内容，只转成 markdown，不做结构判断
2. 第二轮：读取完整目录 markdown，直接生成树形目录 json
3. 第三轮：只读取第二轮产出的目录文本树，按知识点内容复核“所属关系是否正确”

也就是：

图像 -> 目录 markdown

目录 markdown -> 树形目录 json

目录文本树 -> 审核所属关系 -> 最终目录 json

这里的关键不是识别“第几章/第几节”，而是让大模型从目录标题内容本身判断：

- 哪些标题是上位容器
- 哪些标题是下位知识点/栏目/子项
- 哪些标题虽然同名，但属于不同上级，不应合并
- 哪些标题在总目录页和细目录页之间其实是同一个锚点
- 哪些知识点的所属关系明显不合理，需要在第三轮中改挂

因此：

- 第一轮不做结构化理解
- 第二轮直接建树
- 第三轮只做知识点所属关系复核，不再重建整棵树

### 输入

- stage1整理好的目录页面图，形如PDF_to_struct_question\workspace\教材xxxxx\教材xxxxx_答案\page_0001.png

### 当前代码入口

- 流程总控：\PDF_to_struct_question\code\stage2\stage2.py
- 核心实现：\PDF_to_struct_question\code\stage2\toc_service_v4.py
- 第一轮提示词：\PDF_to_struct_question\code\common\GPT\templates\stage2_toc_markdown.md
- 第二轮提示词：\PDF_to_struct_question\code\common\GPT\templates\stage2_toc_tree_build.md
- 第三轮提示词：\PDF_to_struct_question\code\common\GPT\templates\stage2_toc_tree_review.md

### 2.1处理流程：

第一轮交给大模型逐页识别，但只要求做“忠实抽取目录行”。

内部第一轮不做层级判断，不做父子判断，不输出复杂字段，只做当前页目录转 markdown。

#### 2.1 输入

- 单个目录页图片
- 例如：PDF_to_struct_question\workspace\教材xxxxx\教材xxxxx_目录\page_0007.png

#### 2.1 输出

纯 markdown 文本，不返回 json

#### 2.1 当前提示词

```md
你正在读取一本高中教辅的目录页图片。

这一次只做一件事：把这一页目录按阅读顺序忠实转成 Markdown。

要求：
1. 按人类正常阅读顺序整理目录行，双栏或多栏时也一样。
2. 多列页号必须拆开保留，不能拼接成一个数字。
3. 每条目录项一行
4. 明显不是目录的内容不要写入。
5. 只返回 markdown 本身，不要返回 json，不要解释。

```

### 2.1输出

PDF_to_struct_question\workspace\教材xxxxx\stage2\pages\page_000x.md

然后用脚本拼接合并为：

PDF_to_struct_question\workspace\教材xxxxx\stage2\toc_raw.md

注意，2.1 的核心产物应该是整本合并后的 `toc_raw.md`

当前实现中，脚本会先把各页目录单独转成 `page_000x.md`，再统一合并成 `toc_raw.md`，并重新按规范格式落盘，保证后续轮次拿到的是一份稳定的整本目录文本。

### 2.2处理流程：

第二轮继续调用大模型，但这次不看原图，而是只看第一轮合并后的完整目录 markdown。

第二轮的任务不是先打一堆中间字段，而是直接生成树形目录 json。

这一轮要让大模型直接完成：

1. 识别整本书的相对层级
2. 根据标题内容和上下文关系构建目录树
3. 尽量合并 overview / detail 中其实是同一个锚点的标题
4. 保留多列页号，不要丢失

这里的重点是：第二轮直接产出树，而不是先产出胖的逐行分析结果。

#### 2.2 输入

- 第一轮合并后的完整目录 markdown
- 文件：PDF_to_struct_question\workspace\教材xxxxx\stage2\toc_raw.md

#### 2.2 输出 JSON 字段

```json
{
  "level_schema": {
    "level_1": ["章", "单元"],
    "level_2": ["讲", "实验", "专题"],
    "level_3": ["节", "练习", "考点"]
  },
  "toc_tree": [
    {
      "node_id": "n001",
      "title": "第五章",
      "content": "曲线运动",
      "level": 1,
      "page_refs": [
        {"label": "", "page": "67"}
      ],
      "children": [
        {
          "node_id": "n002",
          "title": "第一讲",
          "content": "曲线运动的特点",
          "level": 2,
          "page_refs": [
            {"label": "", "page": "69"}
          ],
          "children": [
            {
              "node_id": "n003",
              "title": "第1节",
              "content": "探究平抛运动的特点",
              "level": 3,
              "page_refs": [
                {"label": "", "page": "72"}
              ],
              "children": []
            }
          ]
        },
        {
          "node_id": "n004",
          "title": "实验1",
          "content": "探究平抛运动的特点",
          "level": 2,
          "page_refs": [
            {"label": "", "page": "89"}
          ],
          "children": [
            {
              "node_id": "n005",
              "title": "练习",
              "content": "习题",
              "level": 3,
              "page_refs": [
                {"label": "习题", "page": "221"}
              ],
              "children": []
            }
          ]
        }
      ]
    }
  ]
}
```

字段说明：

- `level_schema`
  第二个输出字段。要求大模型先总结这一整本书的 level 词族，再开始构建目录树。
- `node_id`
  目录树节点 id，供第三轮复核和脚本改挂使用。
- `title`
  节点标题表现形式，例如：第五章、第一讲、实验1
- `content`
  节点承载的实际内容，例如：曲线运动、曲线运动的特点、习题
- `level`
  相对层级，从 1 开始
- `page_refs`
  页号数组，允许保留多列页号
- `children`
  子节点数组

补充说明：

- `title = 第五章`
- `content = 曲线运动`
- 大模型判断层级时，不是单看 `title` 这个形式字段，而是主要依据 `content` 的语义所属关系，同时参考整本书里各 level 常见的 `title` 词族。

#### 2.2 当前提示词

```md
你正在阅读一本高中教辅完整目录的 Markdown。

你的任务分两步，而且必须按顺序完成：

1. 先浏览完整目录，总结这本书各个 level 常见的 title 词族，填写 `level_schema`
2. 再根据 `level_schema` 和目录内容，把整本书组织成一棵树，填写 `toc_tree`

要求：

1. `title` 是节点的表现形式，是这个节点level的判断依据，例如：第五章、第一讲、实验1。
2. `content` 是节点的实际内容，例如：曲线运动、平抛运动的特点、习题。
3. 判断层级时，依据 `content` 的语义所属关系，同时参考 `title` 所在的词族。
4. 同一层级可以有多个名字，只要从属关系一致，就应视为同一 level。
5. 可能存在多列页号，注意语义，不要把它们拼成一个数字。
6. 先填写 `level_schema`，再开始填写 `toc_tree`。
7. 第二轮直接产出树，不要输出额外的中间分析字段。

只返回 JSON：

{
  "level_schema": {
    "level_1": ["章", "单元"],
    "level_2": ["讲", "实验", "专题"],
    "level_3": ["节", "练习", "考点"]
  },
  "toc_tree": [
    {
      "node_id": "n001",
      "title": "第五章",
      "content": "曲线运动",
      "level": 1,
      "page_refs": [
        {"label": "", "page": "67"}
      ],
      "children": []
    }
  ]
}

完整目录 Markdown：
{{toc_raw_markdown}}
```

### 2.2输出

PDF_to_struct_question\workspace\教材xxxxx\stage2\toc_tree_draft.json

当前实现里，第二轮直接产出两部分：

- `level_schema`
  用来总结这一整本书的 level 词族
- `toc_tree`
  直接给出树形目录结构

第二轮不会再产出旧版本里的逐行角色判断 json、逐页 resolved json、graph json 或 compact outline。

### 2.3处理流程：

第三轮继续调用大模型，但这次不再看原图，也不再读取复杂 json。

第三轮只读取第二轮目录树渲染出来的“目录文本树”，然后按知识点内容复核：

1. 某个节点挂在当前父节点下是否合理
2. 某个知识点是否应该改挂到别的父节点下
3. 某个节点是否应该保持不动

第三轮不负责重建整棵树，只负责审核所属关系。

本地脚本在这一轮之后负责：

- 把目录树 json 渲染成目录文本树
- 应用第三轮返回的 keep / move / ignore 审核结果
- 校验 `new_parent_id` 是否存在
- 生成最终目录结构 json

#### 2.3 输入

- 第二轮目录树 json 渲染后的目录文本树

例如：

```text
[n001][L1] 第五章 曲线运动
  [n002][L2] 曲线运动
    [n003][L3] 运动的合成与分解
    [n004][L3] 平抛运动
  [n005][L2] 实验：探究平抛运动的特点
[n006][L1] 第六章 万有引力与航天
```

#### 2.3 输出 JSON 字段

```json
{
  "reviews": [
    {
      "node_id": "n003",
      "decision": "keep",
      "new_parent_id": null,
      "reason": ""
    },
    {
      "node_id": "n005",
      "decision": "move",
      "new_parent_id": "n002",
      "reason": "从知识内容看更应挂在平抛运动相关节点下"
    }
  ],
  "warnings": []
}
```

字段说明：

- `node_id`
  被审核的节点 id
- `decision`
  取值建议只有：`keep`、`move`、`ignore`
- `new_parent_id`
  只有当 `decision = move` 时才填写
- `reason`
  简短理由
- `warnings`
  可选提醒

#### 2.3 当前提示词

```md
你正在复核一本高中教辅的目录文本树。

你的任务只有一件事：
根据知识点内容，审核每个节点挂在当前父节点下是否合理。

要求：
1. 只关心“所属关系是否正确”。
2. 如果当前挂载合理，返回 keep。
3. 如果明显应挂到别的父节点下，返回 move，并给出 new_parent_id。
4. 不要重写整棵树，不要重新命名全部节点。
5. 可以使用高中学科知识判断明显错挂。
6. 但不要因为你更懂学科，就强行改写教材的教学栏目编排。
7. 对“专题训练、实验栏目、章末检测、方法栏目”这类教学性栏目，要保持谨慎。

只返回 JSON：
{
  "reviews": [
    {
      "node_id": "n001",
      "decision": "keep | move | ignore",
      "new_parent_id": null,
      "reason": "简短理由"
    }
  ],
  "warnings": ["可选提醒"]
}

目录文本树：
{{toc_tree_text}}
```

### 2.3输出

PDF_to_struct_question\workspace\教材xxxxx\stage2\toc_tree_review.json

PDF_to_struct_question\workspace\教材xxxxx\stage2\toc_structure.json

当前实现里，第三轮只返回审核结果，真正的改挂和最终树重建由本地脚本完成。

注意：

1. 目录树里的 `level` 是“相对层级”，不是依赖目录名称硬编码出来的绝对语义层级
2. 第二轮直接建树，第三轮只做所属关系复核
3. 第三轮的主判断依据是“标题语义”和“知识点所属关系”，不是视觉结构信号
4. 当前 `stage2` 已经清理掉旧版 `toc_graph.json`、`toc_outline_compact.json`、`toc_semantic_rows.jsonl` 这一类中间产物，保留最核心的 4 个文件

### 输出

PDF_to_struct_question\workspace\教材xxxxx\stage2\toc_raw.md

PDF_to_struct_question\workspace\教材xxxxx\stage2\toc_tree_draft.json

PDF_to_struct_question\workspace\教材xxxxx\stage2\toc_tree_review.json

PDF_to_struct_question\workspace\教材xxxxx\stage2\toc_structure.json

这一阶段执行后就能明确目录字段了，比如这一本书到底知识点xx、专题xx、问题xx、实验xx，还是第几节xx，是目录相关字段。后续阶段大模型看到这个目录 json，就能明白当前这本书的目录组织方式。

### 当前验证结论

这套做法目前已经在：

- `教材完全解读高中物理人教版必修2`

上完成试跑，当前产物已经能稳定得到：

- `toc_raw.md`
- `toc_tree_draft.json`
- `toc_tree_review.json`
- `toc_structure.json`

当前这本书的试跑结果中：

- 目录行数：178
- 最终目录节点数：152
- `stage2_manifest.json` 中当前 `warnings` 为空

因此，当前第二阶段可以视为已经有一套可用的落地方案，不再是纯草案。

---

## Stage3:把切分后的习题册和答案册，先完整识别，再一一对应匹配

#### 输入输出

切分后需要处理的核心对象有四类：

1. 习题册页面
2. 答案册页面
3. 习题目录页面
4. 最终用于存储和检索的结构化数据

最终希望得到的产物有四类：

1. 一份目录骨架 Markdown
2. 一份习题长 Markdown
3. 一份答案长 Markdown
4. 一份带习题-答案匹配标记、可继续导出入库的最终 Markdown

#### 之前踩坑：

之前试过以目录，正文中目录构造层级结构切分匹配，完全失败了

哪怕是大模型，在复杂场景的OCR结果也是不完全可靠的，依赖正文中的目录层级会放大这种不可靠（目录页相对简单所以没事）

几百组教辅的目录命名层级很复杂，不是单纯的关键词。甚至同一本教辅，同一层级，可以有多种叫法  比如第一章/第一节、第二节、专题1 这样

目录页的page标号是不可靠的，因为少部分教材有三列page 多列数字，大模型无法判断对应关系

正文的题号是不可靠的，但是有很大参考价值。部分教辅题号的命名形式是  2-2  1.2  还有的题会有小题，小问，比如正常是 1. (1)(2)(3)  但是有的教辅是一、 1. 2. 3. 造成误解为三个题

因此题号不能作为“主键”

正文中的目录  标题 完全不可信。正文中的目录标题更随意更复杂 比如考点1 知识点2  甚至做法1等，不能靠它们

不能单页处理，不然会导致跨页合并问题，有的题会分在第n页尾部和n+1页面首部

混杂的例题，知识点 不能当作习题，虽然他们很有用，质量很好，但是必须忍痛割爱，防止噪音

单个处理不能过重，否则大模型会2分钟超时

#### 核心思路：

我们需要明确一个前提：不管目录多复杂，大模型识别图片丢失的信息多随机，教辅的结构和文本如何变化，有两个关键内容是不变的：

1.习题册和答案是一一对应的

2.习题册和答案是有序的

因此我们可以设计出一套形如“滑窗”的工作流

和双指针的对应方式

简单来说，分几轮处理：

第一轮：把习题册的目录转成md文档骨架，形如：

demo_workspace\教材完全解读高中物理人教版必修2\教材完全解读高中物理人教版必修2_目录\目录文档骨架.md

|-- 第五章 抛体运动
|   |-- 第1节 曲线运动
|   |   |-- 知识点1 曲线运动的速度及其运动性质 [5]
|   |   |-- 知识点2 物体做曲线运动的条件 [5]
|   |   |-- 能力点1 物体做直线运动和曲线运动条件的讨论 [6]
|   |   |-- 能力点2 曲线运动中力与运动轨迹的关系以及轨迹的判断 [7]
|   |   |-- 易错1 对平衡状态理解有误 [7]
|   |   `-- 易错2 不能正确理解物体做直线运动和曲线运动的条件而致错 [7] |  `

`|-- 第2节 运动的合成与分解 |  `

`|   |-- 知识点1 一个平面运动的实例 [10] |`

`|   |-- 知识点2 运动的合成与分解 [10]`

`|   |   |-- 能力点1 运动实例的分析——小船渡河问题 [11]`

`|`	`|   |-- 能力点2 合速度与分速度的理解及牵连速度问题 [12] `

`|   |`-- 易错 将运动的分解与力的分解相混淆 [13]
|   |-- 第3节 实验：探究平抛运动的特点
|   |   |-- 知识点1 平抛运动及其性质 [16]

第二轮：忠实把习题和答案从pdf转成单个长md文档，填充骨架

因为一本书是有序的，我们使用滑窗机制，固定少量的提示词和目录结构，让文章上下文先进先出，同时增量产出转录的md文档。这样极其高效，我们不再需要拼合页与页直接的衔接，大模型也能快速理解当前在干什么，减少我们单页处理，每次都要传递系统上下文的尴尬情况

常驻上下文：任务提示词

变化上下文：下一个目录节点，这个要AI每次隔一段执行判断，是不是要跳进下一个目录骨架槽去了

滑窗上下文：上一页，当前页、下一页的转录文本

每轮执行操作：增量转录写入当前页md文档

注意插图，大模型需要标出插图、页号，题号，在md文章中所在的相对位置

另外注意，答案页不要管目录节点，答案页的目录识别不准

第二轮产出的结果是2个完整长md文档

第三轮：

到了精彩的部分，双指针移动对应，用于把答案和习题匹配

为简化操作，方便人类观察， 匹配到的习题的答案，直接打上记号，插入习题md文档中

因为答案页噪声更小，内容更单纯，并且答案与正确习题是一对一，但习题页里面还有其他因素，因此选择答案页作为主指针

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

Responses API 本质就是为 **AI Agent** 设计的：

* 多步骤推理
* 工具调用链
* 状态管理
* 复杂任务执行

我们需要设计一套工具链

