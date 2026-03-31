# Stage1 处理逻辑设计

stage1 的目标不是切题，也不是整理目录树，而是先把输入 PDF 整理成后续阶段可直接消费的页面图片，并处理前后无关页、目录页和页码偏移。

当前 stage1 的定位是：

- 输入直接来自 `source_file/`，不依赖 `stage0` 的接口和产物
- 输出目录结构按 `demo_workspace` 对齐
- 只做页面级预处理，不做题目级结构化

## 1. 处理范围

stage1 的发现规则不再要求必须成对，也不再要求必须严格命名成 `_习题.pdf` / `_答案.pdf`。

当前约束改为：

1. 只要 PDF 文件名中明确包含 `习题` 或 `答案` 字样，就纳入 stage1
2. 文件名包含 `习题` 的文档按习题册处理
3. 文件名包含 `答案` 的文档按答案册处理
4. 同一本书如果同时发现习题册和答案册，就按双侧材料处理
5. 同一本书如果只发现单侧材料，也照常处理现有一侧，不因为缺另一侧而跳过
6. `book_name` 以 PDF 文件名为准，通过去掉角色词和尾部连接符后得到，不以父目录名为准

也就是说，stage1 的处理对象是：

- 双侧完整材料
- 只有习题册的单侧材料
- 只有答案册的单侧材料

但前提仍然是：文件名里必须能看出 `习题` 或 `答案` 角色。

示例：

```text
source_file/
  教材完全解读高中物理人教版必修2/
    教材完全解读高中物理人教版必修2_习题.pdf
    教材完全解读高中物理人教版必修2_答案.pdf
```

则该书的 `book_name` 是：

- `教材完全解读高中物理人教版必修2`

再例如：

```text
source_file/
  生物练习/
    生物第1册解题觉醒_习题.pdf
```

即使没有同名答案册，stage1 也应处理这个习题 PDF。

## 2. 输出目录结构

输出目录结构按 `demo_workspace` 对齐，约定为：

```text
workspace/
  <book_name>/
    00_cut_raw_image/
      <book_name>_习题/
      <book_name>_答案/
      <book_name>_目录/
      _废页/
        <book_name>_习题/
        <book_name>_答案/
    01_manifest/
      stage1_summary.json
      stage1_manifest.json
```

其中：

- `00_cut_raw_image/<book_name>_习题/` 保存处理后的习题页
- `00_cut_raw_image/<book_name>_答案/` 保存处理后的答案页
- `00_cut_raw_image/<book_name>_目录/` 保存从习题册拆出的目录页，或者目录占位文件
- `00_cut_raw_image/_废页/...` 保存从正文目录中移走的废页
- `01_manifest/` 保存 stage1 的汇总信息

## 3. 整体职责

stage1 当前完成的工作可以概括为：

1. 发现文件名中包含 `习题` / `答案` 字样的 PDF，并按书名归并
2. 把已发现的习题 PDF 和答案 PDF 分别渲染成单页 PNG
3. 扫描前缀页，识别目录页、废页和正文开始页
4. 根据识别到的书内印刷页码，分别修正习题册和答案册的文件名页码
5. 扫描末尾几页，识别尾部废页
6. 把习题册中的目录页移到独立目录，或者在无目录时生成占位目录输入
7. 把前后废页移到 `_废页` 目录

默认参数如下：

- `--source-root`: `PDF_to_struct_question/source_file`
- `--workspace-root`: `PDF_to_struct_question/workspace`
- `--dpi`: `200`
- `--prefix-limit`: `12`
- `--suffix-limit`: `12`
- `--model`: `gpt-5.4`
- `--reasoning-effort`: `high`
- `--workers`: `2`
- `--move-catalogue-pages`: 默认 `True`
- `--strip-pages`: 默认 `True`
- `--resume`: 默认 `True`

## 4. 总体数据流

stage1 的推荐执行顺序为：

1. `discover_books()`
2. `render_pdf()`
3. `scan_prefix_pages()`
4. `calculate_page_no_offset()`
5. `apply_page_no_offset()`
6. `scan_suffix_pages()`
7. `split_catalogue_pages()`
8. `_archive_pages()`
9. `write_stage1_manifest()`

要求支持多书并发，但单本书内部仍按固定步骤顺序执行。

其中 `discover_books()` 的归并规则是：

1. 先遍历 `source_file/` 下所有 PDF
2. 只保留文件名中含 `习题` 或 `答案` 的 PDF
3. 去掉角色词后归并成同一本书
4. 同一本书下可有：
   - 仅 `question`
   - 仅 `answer`
   - `question + answer`

## 5. 第一步：PDF 渲染成单页 PNG

PDF 渲染在 `render_pdf()` 中完成。

### 5.1 渲染方式

实现使用 `PyMuPDF(fitz)`：

1. 打开 PDF
2. 逐页渲染
3. 输出为 PNG

输出文件命名规则是：

- `page_0001.png`
- `page_0002.png`
- `page_0003.png`

### 5.2 渲染阶段产物

在每个文档目录下会生成：

- `page_XXXX.png`
- `pages_manifest.jsonl`

`pages_manifest.jsonl` 至少记录：

- `page_no`
- `image_path`
- `rendered_pdf_page_no`
- `original_page_no`

其中：

- `rendered_pdf_page_no` 是 PDF 的物理页号
- `original_page_no` 初始等于渲染阶段页号，重命名后仍保留

### 5.3 `resume` 行为

当前 `resume` 保持简单行为，不做复杂断点恢复。

约定如下：

1. 正常第一次运行时，目标目录应当是空的
2. 如果目标文档目录里已经存在 `page_*.png` 和 `pages_manifest.jsonl`，则直接复用，不重新渲染
3. 如果目录存在但内容不完整，则视为脏状态，清理该文档目录后整本重渲染

## 6. 第二步：前缀页扫描

前缀页扫描在 `scan_prefix_pages()` 中完成。它会从前往后扫前 `n` 页，直到遇到第一页正文内容。

注意：

- 习题册和答案册都执行这一流程
- 两侧是分开扫描、分开落盘、分开计算页码偏移
- 两侧共用同一套角色定义
- 不额外裁剪页眉和页脚，只把整页图片传给模型

### 6.1 分类目标

前缀页允许输出的角色是：

- `toc`
- `irrelevant`
- `exercise_start`
- `unknown`

其中：

- `toc` 表示目录页
- `irrelevant` 表示封面、版权、前言、空白页、广告等无关页
- `exercise_start` 表示真正进入正文的第一页

这里的 `exercise_start` 只是统一的“正文起始页”角色名。

它不表示“把习题册和答案册混在一起处理”，而是表示：

- 习题册单独扫描时，用 `exercise_start` 标记习题正文开始页
- 答案册单独扫描时，也用 `exercise_start` 标记答案正文开始页

也就是说：

- 两侧流程是分开的
- 只是角色名共用，不再额外引入 `answer_start`

### 6.2 调用模型时喂给什么

`classify_prefix_page()` 只给模型一张整页图片，不做页眉裁剪，也不做页脚裁剪。

同时要求模型返回：

- `page_role`
- `is_first_content_page`
- `printed_page_no`
- `short_title`
- `reason_codes`
- `confidence`
- `toc_entries`

### 6.3 前缀扫描的作用

这一步不是为了全文 OCR，而是为后续两个动作提供证据：

1. 目录页拆分
2. 页码偏移修正

因此 `prefix_scan.json` 是 stage1 的关键中间产物之一。

## 7. 第三步：页码偏移计算与重命名

页码偏移处理在 `page_no_offset.py` 中完成，是 stage1 的核心逻辑之一。

这一逻辑对两类文档都执行：

- `question`
- `answer`

如果某一侧没有足够证据，则该侧跳过重命名。

### 7.1 为什么要做页码偏移

渲染出来的 `page_0001.png`、`page_0002.png` 只是 PDF 物理页序号，不一定等于书内印刷页码。

如果一本书前面有封面、版权页、目录页，那么：

- 物理第 10 页
- 可能才是书内印刷页 `1`

后续阶段更关心“书内页码坐标”，所以 stage1 会尝试把文件名改成和印刷页码对齐。

### 7.2 偏移量如何计算

一条有效证据满足：

1. `page_role` 是 `toc` 或 `exercise_start`
2. 模型识别到了 `printed_page_no`

每条证据记录会计算：

- `offset = physical_page_no - printed_page_no`

例如：

- 文件名页号是 `10`
- 页内印刷页码是 `1`
- 则 `offset = 9`

### 7.3 选择哪个 offset

`calculate_page_no_offset()` 的优先级如下：

1. 优先选 `exercise_start` 且 `is_first_content_page=true` 的最早页面
2. 否则选最早的 `exercise_start`
3. 再否则选 offset 众数
4. 如果完全没有证据，则不做重命名

这套规则对习题册和答案册一致。

### 7.4 重命名如何执行

`apply_page_no_offset()` 会把所有 `page_*.png` 做一次整体重命名：

- `new_page_no = old_page_no - offset`

如果 offset 是 `9`，那么：

- `page_0010.png -> page_0001.png`

实现分两段完成：

1. 先把所有原文件改成 `.renaming` 临时名
2. 再统一改到目标名

这样可以避免重命名冲突。

### 7.5 负页号是允许的

如果前置杂页很多，重命名后可能出现：

- `page_-0003.png`
- `page_-0002.png`
- `page_-0001.png`

`common.page_naming` 已经显式支持负页号解析和排序，所以这是允许行为。

### 7.6 会同步改哪些元数据

重命名后，stage1 还会同步重写 `pages_manifest.jsonl`：

- `page_no` 改成新页号
- `image_path` 改成新路径
- 保留原始信息到 `rendered_pdf_page_no` / `original_page_no`

同时在当前文档目录下写出：

- `page_no_offset.json`

至少记录：

- `page_no_offset`
- `status`
- `evidence_pages`

### 7.7 为什么要重扫一次

`_process_single_doc()` 在完成重命名后，如果 `renumbering_status == "renamed"`，会临时关闭 `resume`，再重跑一遍：

- `scan_prefix_pages()`
- `scan_suffix_pages()`

原因是：

- 原来的 `prefix_scan.json` / `suffix_scan.json` 记录的是旧文件名和旧页号
- 重命名后必须重新生成，才能和当前图片文件名保持一致

## 8. 第四步：后缀页扫描

后缀页扫描默认只扫最后 `12` 页，对习题册和答案册都执行。

### 8.1 允许的角色

- `normal_content`
- `irrelevant_tail`
- `mixed_tail`
- `unknown`

语义分别是：

- `normal_content`: 仍然属于正文
- `irrelevant_tail`: 尾部无关页，如封底、附录、广告、版权、空白等
- `mixed_tail`: 一页里同时混有正文和尾部无关内容

### 8.2 当前用途

这一阶段当前只用于：

- 识别尾部可清理的无关页

## 9. 第五步：目录页拆分

目录页拆分在 `split_catalogue_pages()` 中完成。

### 9.1 目录页来自哪里

目录页只读取习题册的 `prefix_scan.json` 中被标记为 `toc` 的页面。

当前设计不从答案册拆目录页，因为后续 stage2 使用的是习题侧目录。

### 9.2 拆分后的目录位置

目录页会被移动或复制到：

- `workspace/<book_name>/00_cut_raw_image/<book_name>_目录/`

并保留页号信息，重命名为：

- `习题_page_-0001.png`
- `习题_page_0000.png`
- `习题_page_0001.png`

也就是说，目录页不是重新从 1 编号，而是保留它在当前页码坐标系中的页号。

### 9.3 目录拆分产物

会生成：

- `workspace/<book_name>/00_cut_raw_image/<book_name>_目录/catalogue_manifest.json`

其中记录：

- `catalogue_dir`
- `catalogue_page_count`
- `move_pages`
- `operations`

### 9.4 找不到目录时的占位行为

如果习题册前缀扫描没有识别到任何目录页，也允许正常结束。

但为了方便下一阶段处理，仍然必须创建：

- `workspace/<book_name>/00_cut_raw_image/<book_name>_目录/`

并生成一个与正常目录输入同形态的占位目录页。

推荐做法是：

1. 在 `<book_name>_目录/` 中生成一张占位 PNG
2. 文件命名遵循正常目录页命名规则
3. 图片内容只写教材名称，也就是 `book_name`

例如：

- `习题_page_0001.png`

图片里的正文内容只保留：

```text
教材完全解读高中物理人教版必修2
```

这样后续 stage2 仍然读取到“正常目录页形态的输入”，并且至少能得到 1 级目录，而不是读到一个仅供说明的文本文件。

此时 `catalogue_manifest.json` 中的 `catalogue_page_count` 应为 `0`。

### 9.5 默认是 move，不是 copy

由于 `--move-catalogue-pages` 默认是 `True`，所以目录页默认会从习题册目录移走。

也就是说，stage1 结束后：

- `*_习题/` 目录里默认不再保留目录页
- `*_目录/` 目录里保留目录页唯一版本

## 10. 第六步：废页归档

废页归档逻辑在 `stage1.py` 的 `_archive_pages()` 中完成。

### 10.1 哪些页会被归档

归档来源有两部分：

1. `prefix_scan.json` 中被判为 `irrelevant` 的前缀页
2. `suffix_scan.json` 中被判为 `irrelevant_tail` 的后缀页

这一逻辑对习题册和答案册都执行。

### 10.2 归档位置

废页会被移动或复制到：

- `workspace/<book_name>/00_cut_raw_image/_废页/<book_name>_习题/`
- `workspace/<book_name>/00_cut_raw_image/_废页/<book_name>_答案/`

### 10.3 默认也是 move

由于 `--strip-pages` 默认是 `True`，所以这些废页默认会从正文目录中移走。

这使得 stage1 结束后：

- `*_习题/` 目录里主要剩正文页
- `*_答案/` 目录里主要剩正文页
- `_废页/` 目录里保留被剥离的前后杂页

## 11. 单书与全局 manifest

每本书处理结束后，在：

- `workspace/<book_name>/01_manifest/`

下写出：

- `stage1_summary.json`
- `stage1_manifest.json`

主要字段包括：

- `book_name`
- `workspace_root`
- `question_pdf`
- `answer_pdf`
- `warnings`
- `docs`

`docs` 中每个文档摘要包含：

- `doc_kind`
- `prefix_scan_path`
- `suffix_scan_path`
- `page_no_offset_path`
- `catalogue_split_path`
- `irrelevant_pages_path`
- `catalogue_page_count`
- `irrelevant_page_count`
- `page_no_offset`
- `renumbering_status`
- `filename_page_no_is_corrected`

如果某一本书只发现单侧材料，则：

- `question_pdf` 或 `answer_pdf` 允许为空
- `warnings` 中应明确记录缺失另一侧材料

主程序并发处理全部书目后，会向 stdout 输出总摘要：

```json
{
  "source_root": "...",
  "workspace_root": "...",
  "book_count": 3,
  "manifest_paths": ["..."]
}
```

## 12. stage1 产物如何流向后续阶段

### 12.1 给 stage2 的接口

stage2 读取：

- `workspace/<book_name>/00_cut_raw_image/<book_name>_目录/*.png`

如果没有真实目录页，则会读到 stage1 生成的占位目录 PNG。

这保证 stage2 总能读到统一形态的目录输入，不会因为目录缺失而在文件系统层面断链。

### 12.2 给 stage3 的接口

stage3 的习题侧读取：

- `workspace/<book_name>/00_cut_raw_image/<book_name>_习题/*.png`

stage3 的答案侧读取：

- `workspace/<book_name>/00_cut_raw_image/<book_name>_答案/*.png`

由于习题册和答案册都做页码偏移修正，因此两侧后续都使用各自修正后的页码坐标。

## 13. 一句话总结

当前 stage1 的核心不是“切出题页和答案页”，而是：

**把文件名中可识别为习题册/答案册的 PDF 渲染成单页图像 -> 分开扫描两侧正文起始页和无关页 -> 对习题册和答案册都按印刷页码重命名 -> 从习题侧拆出真实目录页或生成占位目录页 -> 为后续阶段提供干净、页码对齐的页面图片。**
