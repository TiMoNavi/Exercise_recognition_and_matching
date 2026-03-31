# Stage3 性能排查

这个目录专门用于总结和处理 `stage3` 的性能问题。

## 当前目标

把“第三阶段慢在什么地方”从猜测变成实测，重点回答：

- 慢在本地请求准备，还是慢在 provider / 大模型推理
- 平均每页多少秒
- 每小时大概能处理多少页
- `prompt build / model call / figure crop` 各自占比多少

## 运行期输出位置

从现在开始，`stage3` 跑完后会在每次输出目录下新增：

- `03_transcription/performance/model_requests.jsonl`
- `03_transcription/performance/page_steps.jsonl`
- `03_transcription/performance/summary.json`

其中：

- `model_requests.jsonl`
  - 记录每次模型调用
  - 包含图片数量、图片总字节数、prompt 长度
  - 包含 `build_payload_seconds`
  - 包含 `http_post_seconds`
  - 包含响应解析时间
- `page_steps.jsonl`
  - 记录每页总耗时
  - 包含 `prompt_build_seconds`
  - 包含 `model_call_seconds`
  - 包含 `figure_crop_seconds`
  - 可直接算平均每页耗时和吞吐
- `summary.json`
  - 汇总平均每页秒数
  - 汇总每小时页数
  - 给出当前“最慢阶段”的初步判断

## 当前判断

现有证据更支持：

- 主瓶颈大概率在 `model_call`
- 不是纯本地裁图慢
- 也不是 prompt 拼接本身慢
- 更像是“多页整图 + base64 内联 + 本地 provider + 模型推理/等待”这一段慢

但这个判断后续要以 `performance/*.jsonl` 的实测数据为准。

## 使用方式

跑完一次 `stage3` 后，可以用下面命令重建性能汇总：

```powershell
python code\app\run_stage3_perf_report.py `
  --output-dir "D:\AI\AI+high school homework\PDF_conversition\workspace_test2\some_run\解题觉醒-生物\03_transcription"
```

## 下一步重点

优先看这几项：

- `avg_build_payload_seconds`
- `avg_provider_wait_seconds`
- `avg_model_call_seconds`
- `avg_figure_crop_seconds`
- `pages_per_hour`

如果 `avg_provider_wait_seconds` 远大于 `avg_build_payload_seconds` 和 `avg_figure_crop_seconds`，就说明主问题不在本地裁图，而在 provider / 推理等待链路。
