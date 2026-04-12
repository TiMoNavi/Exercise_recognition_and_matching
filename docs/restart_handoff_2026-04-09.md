# 2026-04-09 重启前运行状态记录

## 1. PDF Conversition

- 项目根目录：`D:\AI\AI+high school homework\PDF_conversition`
- 前后端形态：单端口，`FastAPI` 后端直接托管 `UI/` 静态前端
- 本次实际启动端口：`8001`
- 启动命令：

```powershell
cd /d "D:\AI\AI+high school homework\PDF_conversition"
python code/app/run_pipeline_ui.py --host 127.0.0.1 --port 8001
```

- 关闭结果：`8001` 已确认关闭
- 停机前任务处理情况：
  - 已向运行中的书任务发送 stop-stage 请求
  - 发出停止请求的任务包括：`2026解题觉醒化学`、`2026解题觉醒历史`、`2026解题觉醒地理`、`2026解题觉醒政治`、`2026解题觉醒英语`、`2026高考一遍过政治`
  - 关机前最后一次落盘观察到仍显示 `running + stop_requested=true` 的任务有：
    - `2026解题觉醒历史`，当前阶段 `stage4`
    - `2026解题觉醒地理`，当前阶段 `stage4`
    - `2026解题觉醒政治`，当前阶段 `stage4`
    - `2026高考一遍过政治`，当前阶段 `stage4`
  - 重启后建议先拉起 `8001`，再到 UI 里检查这些任务是否停在安全边界，必要时继续跑或重跑 `stage4/stage5`

## 2. CPA 前端

- 目录：`D:\AI\cpa\Cli-Proxy-API-Management-Center`
- 端口：`5173`
- 启动命令：

```powershell
cd /d "D:\AI\cpa\Cli-Proxy-API-Management-Center"
npm run dev
```

- 说明：
  - `vite.config.ts` 固定开发端口为 `5173`
  - 代理目标配置指向 `127.0.0.1:8317`
- 关闭结果：`5173` 已确认关闭

## 3. CPA 后端

- 目录：`D:\AI\cpa\Cli-Proxy-API-Management-Center\CLIProxyAPI`
- 端口：`8317`
- 本次观察到的实际进程：

```powershell
"D:\AI\cpa\Cli-Proxy-API-Management-Center\CLIProxyAPI\.local-run\CLIProxyAPI_patched_20260407.exe" -config ./config.yaml
```

- 关闭结果：`8317` 已确认关闭

## 4. Pivot 本地 Seller 端

- 目录：`D:\AI\Pivot_Client\seller_client`
- 端口：`8901`
- 当前识别到的启动方式：

```powershell
cd /d "D:\AI\Pivot_Client\seller_client"
powershell -ExecutionPolicy Bypass -File .\bootstrap\windows\start_seller_client.ps1
```

- 脚本内部最终会启动：

```powershell
.venv\Scripts\python.exe -m uvicorn seller_client_app.main:app --host 127.0.0.1 --port 8901
```

- 关闭结果：`8901` 已确认关闭

## 5. Pivot 本地 Buyer 端

- 当前监听端口：`8902`
- 通过 `/openapi.json` 识别到服务标题：`Pivot Buyer Client`
- 当前状态：
  - `http://127.0.0.1:8902/` 仍可访问，但返回 `500`
  - 进程链观察为：`cmd.exe -> python.exe -> python.exe`
  - 当前会话对该进程链执行 `Stop-Process`、`taskkill /F /T`、`wmic terminate` 都返回 `Access is denied`
- 结论：
  - 这个 `8902` listener 在本次停机前未能从当前权限上下文中杀掉
  - 电脑重启后它应当被清理掉
  - 重启后需要重新定位它的实际启动入口，再按当时入口重启

## 6. 停机前端口复核

- `5173`：已关闭
- `8001`：已关闭
- `8317`：已关闭
- `8901`：已关闭
- `8902`：仍在监听，重启后应消失
