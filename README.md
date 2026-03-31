# PDF Conversition

`PDF Conversition` 是一个面向高中试卷、习题册、教辅资料的多阶段结构化流水线。它会把原始 PDF 先整理成“按书分组”的任务，再依次完成切页、目录抽取、题目/答案转录、题答匹配，最后导出为便于审阅、入库或继续加工的 JSON 和 Markdown。

项目现在同时提供两种使用方式：

- 图形界面：`FastAPI + 本地静态前端`，适合批量跑任务、查看阶段状态、断点续跑、排障。
- 命令行：按整条链路或按单个 stage 运行，适合调试和脚本化。

## 适用输入

- 一套书拆成 `习题.pdf` 和 `答案.pdf`
- 高考试卷 + 解析
- 顶层散落的 PDF、文件夹，甚至 `doc/docx`
- 扫描版 / 电子版混合文档
- 含公式、插图、复杂版式的教材和教辅

## 流程概览

| Stage | 作用 | 主要输出 |
| --- | --- | --- |
| `stage0` | 整理原始输入，尝试自动配对题册/答案册，标准化为“每本书一个目录” | `source_file/<书名>/`，以及 `workspace/<source_root_name>/stage0_record.json` |
| `stage1` | PDF 渲染成页图，扫描前缀/后缀页，识别目录页、废页、页码偏移 | `workspace/<书名>/00_cut_raw_image/`、`01_manifest/` |
| `stage2` | 从目录页抽取目录树，生成题目骨架 | `workspace/<书名>/02_dictionary/` |
| `stage3` | 转录题目正文、答案正文，并抽取插图资源 | `workspace/<书名>/03_transcription/` |
| `stage4` | 将题目与答案做结构化匹配 | `workspace/<书名>/05_match/` |
| `stage5` | 汇总最终导出结果 | `result/<书名>/` |

说明：

- stage 名称是 `stage0` 到 `stage5`，但工作目录历史上是 `00/01/02/03/05/result`，所以没有单独的 `04_*` 文件夹。
- 推荐平时主要看 `workspace/` 和 `result/`；`source_file/` 只放原始输入和 stage0 标准化后的书目目录。

## 目录约定

推荐最终目录形态如下：

```text
source_file/
  书名A/
    书名A_习题.pdf
    书名A_答案.pdf
  书名B/
    书名B_习题.pdf
    书名B_答案.pdf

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
```

如果你的输入还没有整理成上面这种标准形态，也可以直接把散乱的 PDF、文件夹、`doc/docx` 丢进 `source_file/`，然后先跑一次 `stage0`。

## 快速开始

### 1. 准备 Python 环境

建议使用 Python `3.12+`。

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -U pip
python -m pip install httpx "langgraph>=0.2.60,<2" "pydantic>=2.8,<3" fastapi uvicorn pymupdf pillow numpy opencv-python pytest
```

`stage3` 默认使用 Paddle 的版面检测模型裁图，所以还需要根据你的机器安装：

```powershell
python -m pip install paddleocr
```

补充说明：

- 许多环境里还需要额外安装 `paddlepaddle` 或 `paddlepaddle-gpu`，请按你的 CPU/GPU 环境选择
- `pymupdf` 对应代码里的 `fitz`
- `opencv-python` 对应代码里的 `cv2`
- 如果你希望 `stage0` 自动把 `doc/docx` 转成 PDF，Windows 下建议额外具备下面任一条件：
  - 安装 Microsoft Word，并可用 `win32com`
  - 安装 LibreOffice，或设置 `STAGE0_LIBREOFFICE_PATH`
- 如果装了 ImageMagick，stage3 裁图时会优先用 `magick`；没装也会回退到 `cv2`

### 2. 配置模型提供方

配置文件在：

- `code/GPT/config/providers.toml`
- 仓库内可提交的示例文件：`code/GPT/config/providers.example.toml`

如果是从 GitHub 拉下来的干净仓库，建议先复制一份示例配置：

```powershell
Copy-Item code/GPT/config/providers.example.toml code/GPT/config/providers.toml
```

你当前仓库已经有一份本地网关示例：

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

常用字段说明：

| 字段 | 作用 |
| --- | --- |
| `active_profile` | 默认启用的 provider 配置名 |
| `model` | 默认模型名，UI/CLI 也可以临时覆盖 |
| `base_url` | 兼容 `Responses API` 的网关地址 |
| `api_key` / `api_key_env` | 认证方式，二选一即可 |
| `reasoning_effort` | 默认推理强度 |
| `max_output_tokens` | 单次返回上限 |
| `request_timeout_seconds` | 请求超时 |
| `api_key_header` / `api_key_prefix` | 自定义鉴权头格式 |
| `disable_response_storage` | 是否关闭服务端响应存储 |
| `send_legacy_api_key_headers` | 是否额外补发旧式 `api-key` / `x-api-key` 头 |

也支持用环境变量覆盖，比如：

- `PDFC_PROVIDER_PROFILE`
- `PDFC_API_KEY`
- `PDFC_BASE_URL`
- `PDFC_MODEL`
- `PDFC_REASONING_EFFORT`

### 3. 把输入放到哪里

最省心的方式是手动整理成标准书目目录：

```text
source_file/
  教材完全解读高中物理人教版必修2/
    教材完全解读高中物理人教版必修2_习题.pdf
    教材完全解读高中物理人教版必修2_答案.pdf
```

命名建议：

- 题册文件名里带 `习题`、`question`、`exercise`
- 答案文件名里带 `答案`、`answer`、`solution`、`解析`
- 最稳妥的命名就是：`<书名>_习题.pdf` 和 `<书名>_答案.pdf`

如果现在还做不到标准命名，也可以先这样：

```text
source_file/
  一堆散乱的 pdf/doc/docx
```

然后先在 UI 里运行 `stage0`，它会尝试：

- 转换 `doc/docx -> pdf`
- 自动分类题册 / 答案册 / 混合册
- 生成标准书目目录
- 把无法自动确认的内容移到 `待人工确认` 或 `匹配失败文档`

### 4. 启动后端和前端

这个项目不需要单独启动前端构建工具。前端页面就在仓库里的 `UI/`，由后端直接托管。

启动方式：

```powershell
python code/app/run_pipeline_ui.py --host 127.0.0.1 --port 8000
```

然后打开浏览器：

- `http://127.0.0.1:8000`

说明：

- 后端 API 是 `FastAPI`
- 前端是静态页面 `UI/index.html + UI/app.js + UI/styles.css`
- 所以“启动后端”其实也就等于“启动前端”

### 5. 推荐使用顺序

1. 把原始文件放进 `source_file/`
2. 输入很乱时，先运行 UI 里的 `stage0 全量导入`
3. 输入已经是标准书目目录时，可以跳过 stage0，直接跑单本或批量任务
4. 全链路完成后，到 `result/<书名>/` 查看最终 JSON 和 Markdown 预览

## UI 参数说明

UI 顶部控制面板的参数和 CLI 基本一致。

| 参数 | 作用 | 何时调整 |
| --- | --- | --- |
| `source_root` | 原始输入根目录，默认 `source_file` | 想切换另一批输入时 |
| `workspace_root` | 中间产物目录，默认 `workspace` | 想和其他实验隔离时 |
| `provider_profile` | 使用 `providers.toml` 里的哪个 profile | 有多个模型网关配置时 |
| `model` | 本次运行临时覆盖模型名 | 做 A/B 测试时 |
| `reasoning_effort` | 推理强度，通常 `high/medium/low` | 想在速度与质量间取舍时 |
| `stage1_5_parallelism` | `stage1` 到 `stage5` 的跨书并发数 | 批量跑很多本书时 |
| `dpi` | stage1 渲染 PDF 为图片时的分辨率 | 扫描件太糊时可增大 |
| `prefix_limit` | stage1 从文档前面扫描多少页来判断封面/目录/页码信息 | 前置杂页很多时可增大 |
| `suffix_limit` | stage1 从文档末尾扫描多少页来判断答案/附录/尾页信息 | 文档尾部杂页很多时可增大 |
| `max_question_pages` | 只处理前 N 页题目页 | 调试 stage3 时很有用 |
| `max_answer_pages` | 只处理前 N 页答案页 | 调试 stage3 时很有用 |
| `resume` | 尽量复用已有输出和 checkpoint | 日常跑批通常保持开启 |
| `move_catalogue_pages` | 把目录页从题目页目录中单独移动到目录目录 | 绝大多数情况建议开启 |
| `strip_pages` | 把识别出的废页移到 `_废页` | 想减少后续干扰时建议开启 |

补充：

- `stage0_parallelism` 在 UI 里是固定 `1`
- UI 支持整本重跑、从某个 stage 继续跑、只跑单个 stage、清理某阶段输出、停止当前阶段

## CLI 用法

### 全链路运行

```powershell
python code/app/run_pipeline.py --source-root source_file --workspace-root workspace --provider-profile stage0_primary
```

常用可选项：

- `--no-stage0`：输入已经是标准书目目录时，跳过 stage0
- `--book-name <书名>`：只跑指定书，可重复传入
- `--workers 2`：stage1 并发处理图书数量
- `--max-question-pages N`
- `--max-answer-pages N`

### 单独运行 stage0

```powershell
python code/stage0/main.py --input source_file --workspace-root workspace --provider-profile stage0_primary
```

### 单独运行 stage1

```powershell
python code/app/run_stage1.py --source-root source_file --workspace-root workspace --provider-profile stage0_primary
```

### 单独运行 stage2

```powershell
python code/app/run_stage2.py --book-root workspace/你的书名 --provider-profile stage0_primary
```

### 单独运行 stage3

```powershell
python code/app/run_stage3.py `
  --book-name 你的书名 `
  --question-dir workspace/你的书名/00_cut_raw_image/你的书名_习题 `
  --answer-dir workspace/你的书名/00_cut_raw_image/你的书名_答案 `
  --skeleton-md workspace/你的书名/02_dictionary/你的书名_习题_目录文档骨架.md `
  --output-root workspace `
  --provider-profile stage0_primary
```

### 单独运行 stage4

```powershell
python code/app/run_stage4.py --output-dir workspace/你的书名/03_transcription --provider-profile stage0_primary
```

### 单独运行 stage5

```powershell
python code/app/run_stage5.py --output-dir workspace/你的书名/03_transcription
```

### 测试模型连通性

```powershell
python code/app/run_model_probe.py
```

如果想带一张图片测试 `input_image` 路径，也可以：

```powershell
python code/app/run_model_probe.py --image path\\to\\page.png
```

## 关键输出怎么看

| 路径 | 说明 |
| --- | --- |
| `workspace/<书名>/01_manifest/stage1_manifest.json` | stage1 对整本书的输入/输出索引 |
| `workspace/<书名>/00_cut_raw_image/.../irrelevant_pages.json` | 被判定为废页的页码 |
| `workspace/<书名>/00_cut_raw_image/.../catalogue_manifest.json` | 被拆出的目录页清单 |
| `workspace/<书名>/02_dictionary/question_dictionary.json` | stage2 目录抽取结果 |
| `workspace/<书名>/02_dictionary/*_目录文档骨架.md` | stage3 用的题目骨架 |
| `workspace/<书名>/03_transcription/*_完整转录.md` | stage3 转录全文 |
| `workspace/<书名>/03_transcription/figure_assets.json` | stage3 插图资源清单 |
| `workspace/<书名>/05_match/matched_pairs.json` | stage4 题答匹配结果 |
| `result/<书名>/*.json` | stage5 最终导出结果 |
| `result/<书名>/*.md` | stage5 Markdown 预览 |

## 常见问题

### 1. UI 里任务是灰色的，不能运行

通常说明 `source_file` 下面的顶层目录还不是标准书目目录。先跑一次 `stage0`，或者手动整理成：

```text
source_file/书名/书名_习题.pdf
source_file/书名/书名_答案.pdf
```

### 2. stage3 报错找不到 Paddle 相关能力

主流程里的题目/答案插图裁切默认走 `paddle_layout`，所以需要安装 Paddle 相关依赖。

### 3. `doc/docx` 没有自动转成 PDF

stage0 会优先尝试 Word COM，其次尝试 LibreOffice。请确认：

- 已安装 Word 或 LibreOffice
- 如有需要，设置 `STAGE0_LIBREOFFICE_PATH`

### 4. 想重跑某个阶段，但不想全删

UI 里已经支持：

- 从某个 stage 继续跑到 stage5
- 只跑单个 stage
- 清理某个 stage 及其级联输出后再跑

### 5. 想确认是不是模型网关有问题

先跑：

```powershell
python code/app/run_model_probe.py
```

如果这个都不通，优先检查 `providers.toml`、`base_url`、`api_key` 和网关服务是否在线。

## 当前项目结构

| 目录 | 作用 |
| --- | --- |
| `code/` | 全部后端、pipeline、stage 实现 |
| `UI/` | 前端静态页面 |
| `docs/` | 设计笔记、方案记录 |
| `source_file/` | 原始输入 |
| `workspace/` | 中间结果、checkpoint、日志 |
| `result/` | 最终导出结果 |
| `tests/` | 自动化测试 |

如果你想先从最简单的一次试跑开始，最推荐的路径是：

1. 在 `source_file/` 下手动放好一套 `书名_习题.pdf` 和 `书名_答案.pdf`
2. 配好 `code/GPT/config/providers.toml`
3. 运行 `python code/app/run_pipeline_ui.py`
4. 在页面里直接跑该任务的全链路
