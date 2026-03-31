# stage0 流程设计

## 1. 文档说明

本文档以当前仓库中的实际代码实现为准，覆盖：

- `code/stage0/`
- `tests/test_stage0.py`

本文档用于说明当前可运行的 `stage0`，不是最初方案草稿。  
截至目前，`stage0` 已经稳定为一个独立的六阶段线性流水线：

- 不依赖 `graph`
- 不依赖 `stage1`
- 不支持断点恢复
- 直接原地重排 `source_file/`
- 以单一 `stage0_record.json` 追踪全流程

## 2. 目标与边界

`stage0` 的职责是把杂乱的 `source_file/` 整理成书级结构，尽量收敛为：

- 每套教辅一个目录
- 每套教辅一份 `习题.pdf`
- 每套教辅一份 `答案.pdf`

`stage0` 当前负责的核心工作只有这些：

1. 将顶层单元中的 `doc/docx` 转为 PDF，并在转换成功后立即删除原 Office 文件。
2. 由大模型完成单元分类、整棵目录树关联、书级配对、页角色判断和混合文档切分边界判断。
3. 把结果原地整理回 `source_file/`。

`stage0` 当前不做这些事：

- 不进入 `stage1`
- 不做题目级解析
- 不做全局事务式回滚
- 不做自动 resume

## 3. 公开接口

### 3.1 CLI

固定入口：

```powershell
python code\stage0\main.py --input source_file
```

可选参数：

```powershell
python code\stage0\main.py --input source_file --workspace-root workspace --provider-profile default
```

当前 `main.py` 会在完成后打印一份 JSON summary。

### 3.2 Python 接口

当前总调度函数是：

```python
process_source_root(
    input_root: Path,
    *,
    workspace_root: Path = Path("workspace"),
    provider_profile: str | None = None,
    model_client_factory: Callable[[], StructuredModelClient] | None = None,
) -> dict[str, object]
```

调用顺序固定为：

1. `phase_00_bootstrap`
2. `phase_10_intake_convert`
3. `phase_20_classify_pair`
4. `phase_30_merge`
5. `phase_40_recover_split`
6. `phase_50_finalize`

## 4. 当前代码结构

当前 `code/stage0` 目录已经落成如下结构：

```text
code/stage0/
  __init__.py
  _bootstrap.py
  main.py
  service.py
  models.py
  record.py
  phase_00_bootstrap/
    __init__.py
    service.py
  phase_10_intake_convert/
    __init__.py
    conversion.py
    sampling.py
    service.py
  phase_20_classify_pair/
    __init__.py
    prompts.py
    schemas.py
    service.py
  phase_30_merge/
    __init__.py
    ordering.py
    service.py
  phase_40_recover_split/
    __init__.py
    boundary_scan.py
    probe.py
    service.py
  phase_50_finalize/
    __init__.py
    routing.py
    service.py
```

约束已经落实为：

- 业务逻辑只在 `phase_*` 目录里。
- 根目录只放入口、总调度、共享模型、记录写入。

## 5. 输入、输出与工作区

### 5.1 输入根目录

默认输入目录：

- `source_file/`

顶层单元最小粒度是“顶层文件或顶层文件夹”：

- 顶层单个 PDF 是一个单元
- 顶层单个 `doc/docx` 是一个单元
- 顶层文件夹也是一个单元

对目录型单元，当前实现会递归扫描其内部的：

- `*.pdf`
- `*.doc`
- `*.docx`

### 5.2 保留目录

以下目录不会被再次当作输入单元扫描：

- `匹配失败文档`
- `待人工确认`

### 5.3 最终输出结构

`stage0` 会直接原地重排 `source_file/`，目标结构为：

```text
source_file/
  <教辅名>/
    <教辅名>_习题.pdf
    <教辅名>_答案.pdf
  匹配失败文档/
    <未成功配对的单元>
  待人工确认/
    <转换失败 / 合并失败 / 切分失败 / 判定冲突的单元>
```

注意：

- 当前正式命名使用下划线 `_`，不再使用 `+`。
- 目录创建与最终移动统一放在 `phase_50_finalize`，不是在分类阶段即时创建。

### 5.4 workspace 结构

当前实现下，`workspace/<输入目录名>/` 不只有记录文件，还会生成临时工作目录：

```text
workspace/
  <输入目录名>/
    stage0_record.json
    _tmp/
      merge/
      split/
      trash/
```

说明：

- `stage0_record.json` 是唯一正式记录文件。
- `_tmp/merge` 保存阶段性合并产物。
- `_tmp/split` 保存阶段性切分产物。
- `_tmp/trash` 用于暂存被消费掉的原始单元，避免误删最终归档目录。

## 6. 六阶段流程

### 6.1 phase_00_bootstrap

职责：

- 校验 `input_root` 是否存在
- 初始化 `workspace/<input_name>/`
- 初始化 `_tmp/merge`、`_tmp/split`、`_tmp/trash`
- 初始化 `stage0_record.json`
- 建立模型客户端
- 执行 provider probe

规则：

- provider probe 失败直接退出
- 即使失败，也会先把失败状态写入 `stage0_record.json`

### 6.2 phase_10_intake_convert

职责：

- 扫描 `source_file/` 顶层单元
- 递归找出单元内的 Office 文档和 PDF
- 将 `doc/docx` 转 PDF
- 成功转换后立即删除原 Office 文件
- 为每个 PDF 生成抽样信息

当前采样字段是：

- `page_count`
- `first_page_text`
- `last_page_text`
- `probe_page_no` 与 `probe_page_text`
- `body_page_no` 与 `body_page_text`

当前页位策略：

- 首页：第 1 页
- 尾页：最后 1 页
- probe 页：`max(page_count - 10, 1)`
- body 页：文档中点页 `min(max(page_count // 2, 1), page_count)`

失败策略：

- 只要单元内有任何 Office 转换失败，该单元直接进入 `manual_review`
- 如果转换后仍找不到任何 PDF，也进入 `manual_review`

### 6.3 phase_20_classify_pair

这一阶段是当前 `stage0` 的核心。

它分为三层：

1. 本地结构分析
2. 单元级 LLM 分类
3. 全局树级 LLM 配对

#### 本地结构分析

当前代码会先提取这些结构性证据：

- 顶层单元名
- 子 PDF 文件名
- 抽样文本中的题侧 / 答案侧提示
- 目录内部是否已经显式同时存在题册 PDF 与答案 PDF
- 单文件名是否显式带 `_mixed`

这一步不会替代 LLM，只做护栏。

#### 单元级 LLM 分类

当前使用 `stage0_classify_unit` 任务判断：

- `canonical_name`
- `role`
- `confidence`
- `reason`

允许的角色只有：

- `question`
- `answer`
- `question_and_answer`

#### 树级全局配对

当前实现不是只看单个单元。  
`phase_20` 还会把整棵输入目录树序列化后发给第二次 LLM 调用 `stage0_pair_groups`，让模型在全局视角下输出：

- 哪些单元属于同一套书
- 哪些是题侧
- 哪些是答案侧
- 哪些是目录内自带题册+答案册
- `association_type`

随后还会做一层 fuzzy pairing，用别名相似度把明显应该配上的组再收一遍。

#### 当前 mixed 规则

这是本次实现中最重要的变化：

- 目录型单元如果内部已经显式存在题册 PDF 和答案 PDF，可以判为 `question_and_answer`
- 单个 PDF 不再允许仅凭 LLM 自动提升成 mixed
- 单个 PDF 只有文件名后缀是 `_mixed` 时，才允许进入 mixed 切分逻辑

例如：

- `教材完全解读高中物理人教版必修2_mixed.pdf` 会进入切分
- `教材完全解读高中物理人教版必修2.pdf` 即使模型觉得像混合文档，也不会自动进入切分

当前实现还会把 `_mixed` 从最终归一名和最终输出名中剥掉，不让它污染归档名称。

### 6.4 phase_30_merge

职责：

- 仅处理 `MATCHED` 组
- 对题侧和答案侧分别收敛输出

当前实现会把同组同侧的所有 PDF 扁平化后交给排序器。

排序优先级：

1. 章节号
2. 卷 / 册 / 专题号
3. 文件名中的阿拉伯数字
4. 文件名中的中文数字
5. 自然排序

如果排序信号冲突，会直接把整组打到 `manual_review`，不生成半成品。

当前阶段输出先写到：

- `workspace/<input>/_tmp/merge/...`

### 6.5 phase_40_recover_split

当前职责已经收窄为：

- 切分显式 mixed 文档
- 处理目录型 `question_and_answer` 单元

#### 当前自动流水线里会做什么

1. 如果一个 `question_and_answer` 单元内部本来就有多个 PDF，并且文件名可以显式区分题侧 / 答案侧，则直接按文件名分侧输出。
2. 如果一个 `question_and_answer` 单元是单个 PDF，则调用边界扫描进行切分。

#### 当前自动流水线里不会做什么

自动流水线已经不再对 `UNMATCHED` 单 PDF 做 double-probe mixed 提升。  
也就是说，下面这条旧设计已经废弃：

- “未配对 PDF 自动检查第 30 页 / 倒数第 10 页，如果像混合文档就自动进入切分”

当前正式规则是：

- 自动 mixed 检测已从主流程移除
- 需要人工用 `_mixed` 后缀显式标注

#### 边界扫描

单 PDF mixed 切分当前仍由大模型判断页角色。

扫描策略：

- 从后向前扫描
- 步长固定：`10 -> 5 -> 2 -> 1`
- 每轮都要找到“较早的 question 页”和“较晚的 answer 页”
- 最终必须收敛到相邻边界页

切分成功后，会生成：

- 题侧 PDF
- 答案侧 PDF

切分中使用的页角色判断任务是 `stage0_page_role`。

#### `probe.py` 的当前定位

`code/stage0/phase_40_recover_split/probe.py` 仍然保留，当前主要承担两件事：

- `classify_page_role`：用于边界扫描时判断某页更像题侧还是答案侧
- 文本抽取为空时，把页面渲染为图片交给模型判断

此外，`detect_question_and_answer()` 这个双探针函数仍然存在，但它已经不在主流程中自动调用，当前更适合作为手工排障或单文件调试工具。

### 6.6 phase_50_finalize

职责：

- 将阶段性产物物化为最终归档结果
- 将失败单元路由到失败目录
- 刷新 `stage0_record.json`

路由规则：

- 成功完成的组：进入 `<教辅名>/`
- `manual_review`：进入 `待人工确认/`
- `unmatched`：进入 `匹配失败文档/`

最终命名固定为：

- `<教辅名>_习题.pdf`
- `<教辅名>_答案.pdf`

当前实现还会：

- 用 `_tmp/trash` 吞掉已经被成功归档消费掉的原始单元
- 用 protected path 机制避免把刚生成的目标目录又当作旧目录删除

## 7. 当前 LLM 与规则的分工

当前 `stage0` 不是纯规则系统，也不是毫无护栏的纯 LLM。

### 7.1 由 LLM 负责的部分

- 单元级分类
- 全局目录树关联
- 书级配对
- 页角色判断
- 混合文档边界判断

### 7.2 由规则负责的部分

- 顶层单元扫描
- Office 转 PDF 与原件删除
- PDF 采样页位选择
- 合并排序
- `_mixed` 文件名入口约束
- 最终命名与路由
- 临时文件与原始来源的移动策略

### 7.3 当前设计原则

当前实现遵循的是：

- 语义判断仍然让大模型做
- 明显的工程边界、命名约束、排序约束由代码兜底
- 对单 PDF mixed 这类高风险动作，使用人工 `_mixed` 标记替代自动升级

## 8. 记录文件

当前唯一正式记录文件：

- `workspace/<输入目录名>/stage0_record.json`

记录内容至少包括：

- 输入目录
- 工作目录
- provider profile
- 开始与结束时间
- `overall_status`
- 每个 phase 的状态、消息、时间、details
- `units`
- `groups`
- `summary`

注意：

- 当前记录文件每个阶段都会覆盖写一次
- 它用于追溯，不用于 resume

## 9. 与旧设计相比的关键变化

以下内容已经与早期方案不同，维护文档时应以当前实现为准：

1. 最终命名已经统一为下划线版本，不再使用 `+`。
2. `workspace` 当前不只是记录文件，还包含 `_tmp/merge`、`_tmp/split`、`_tmp/trash`。
3. `phase_20` 已经升级为“两层 LLM”：
   - 单元级分类
   - 整棵目录树全局配对
4. 自动 mixed 检测已从主流程中移除。
5. 单 PDF mixed 现在只认 `_mixed` 文件名后缀。
6. `phase_50` 才负责最终落地目录与 move，不在 `phase_20` 即时建归档目录。

## 10. 测试与当前状态

当前回归测试集中在：

- `tests/test_stage0.py`

截至本次文档更新时，测试状态为：

- `18 passed`
- `4 xfailed`

这 4 个 `xfailed` 是故意保留的旧行为回归，用来明确记录：

- “自动 double-probe mixed 提升”已经不是当前主流程行为

当前已覆盖的主要场景包括：

- provider probe 失败写记录
- `doc/docx` 转 PDF 成功后删除原件
- 转换失败进入 `待人工确认`
- 单题册 + 单答案册直接归档
- 同侧多 PDF 排序合并
- 目录内显式题册 / 答案册成功归档
- 树级 fuzzy pairing 配对
- `_mixed` 单 PDF 切分
- 未标记 `_mixed` 的单 PDF 不自动切分
- 切分失败不留下半成品
- 全流程只保留一个 `stage0_record.json`

## 11. 当前结论

`stage0` 现在已经基本完成，当前定位可以概括为：

- 一个可独立运行的书级预整理流水线
- 以 LLM 为主、规则护栏为辅
- 对真实复杂目录结构使用全局树级配对
- 对高风险 mixed 切分使用人工 `_mixed` 显式标记

后续如果继续迭代，优先维护这几个约束：

- 不要把自动 mixed 检测重新悄悄塞回主流程
- 不要让 `_mixed` 污染最终归档名
- 不要在 `phase_20` 提前做最终 move
- 不要引入对 `stage1` 的隐式依赖
