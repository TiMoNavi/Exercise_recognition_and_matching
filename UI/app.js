const state = {
  board: null,
  currentTaskId: null,
  currentTask: null,
  selectedStageName: null,
  selectedTaskIds: new Set(),
  boardEventSource: null,
  taskEventSource: null,
};

const STAGE_NAMES = ["stage1", "stage2", "stage3", "stage4", "stage5"];

const dom = {
  sourceRootInput: document.getElementById("sourceRootInput"),
  workspaceRootInput: document.getElementById("workspaceRootInput"),
  providerProfileInput: document.getElementById("providerProfileInput"),
  modelInput: document.getElementById("modelInput"),
  reasoningInput: document.getElementById("reasoningInput"),
  maxParallelTasksInput: document.getElementById("maxParallelTasksInput"),
  dpiInput: document.getElementById("dpiInput"),
  prefixLimitInput: document.getElementById("prefixLimitInput"),
  suffixLimitInput: document.getElementById("suffixLimitInput"),
  maxQuestionPagesInput: document.getElementById("maxQuestionPagesInput"),
  maxAnswerPagesInput: document.getElementById("maxAnswerPagesInput"),
  resumeInput: document.getElementById("resumeInput"),
  answerTwoPassModeInput: document.getElementById("answerTwoPassModeInput"),
  moveCataloguePagesInput: document.getElementById("moveCataloguePagesInput"),
  stripPagesInput: document.getElementById("stripPagesInput"),
  refreshBoardBtn: document.getElementById("refreshBoardBtn"),
  runStage0Btn: document.getElementById("runStage0Btn"),
  runAllSelectableBtn: document.getElementById("runAllSelectableBtn"),
  runSelectedBtn: document.getElementById("runSelectedBtn"),
  stage0SummaryCard: document.getElementById("stage0SummaryCard"),
  boardCounts: document.getElementById("boardCounts"),
  selectionInfo: document.getElementById("selectionInfo"),
  boardUpdatedAt: document.getElementById("boardUpdatedAt"),
  taskBoard: document.getElementById("taskBoard"),
  flashMessage: document.getElementById("flashMessage"),
  taskDetailEmpty: document.getElementById("taskDetailEmpty"),
  taskDetail: document.getElementById("taskDetail"),
  detailTaskPath: document.getElementById("detailTaskPath"),
  detailTaskTitle: document.getElementById("detailTaskTitle"),
  detailStatusPills: document.getElementById("detailStatusPills"),
  stageCards: document.getElementById("stageCards"),
  stageFocusPanel: document.getElementById("stageFocusPanel"),
  exceptionReport: document.getElementById("exceptionReport"),
  taskLogTimeline: document.getElementById("taskLogTimeline"),
  runFullBtn: document.getElementById("runFullBtn"),
  fromStageSelect: document.getElementById("fromStageSelect"),
  runFromStageBtn: document.getElementById("runFromStageBtn"),
  singleStageSelect: document.getElementById("singleStageSelect"),
  runStageOnlyBtn: document.getElementById("runStageOnlyBtn"),
  continueAutoBtn: document.getElementById("continueAutoBtn"),
  continueAutoHint: document.getElementById("continueAutoHint"),
  timeoutAutoContinueInput: document.getElementById("timeoutAutoContinueInput"),
  timeoutAutoContinueHint: document.getElementById("timeoutAutoContinueHint"),
};

function getConfig() {
  return {
    source_root: dom.sourceRootInput.value.trim() || "source_file",
    workspace_root: dom.workspaceRootInput.value.trim() || "workspace",
    provider_profile: dom.providerProfileInput.value.trim() || null,
    model: dom.modelInput.value.trim() || "gpt-5.4",
    reasoning_effort: dom.reasoningInput.value,
    task_parallelism: parseInt(dom.maxParallelTasksInput.value || "40", 10),
    dpi: parseInt(dom.dpiInput.value || "200", 10),
    prefix_limit: parseInt(dom.prefixLimitInput.value || "12", 10),
    suffix_limit: parseInt(dom.suffixLimitInput.value || "12", 10),
    max_question_pages: parseOptionalInt(dom.maxQuestionPagesInput.value),
    max_answer_pages: parseOptionalInt(dom.maxAnswerPagesInput.value),
    resume: dom.resumeInput.checked,
    answer_two_pass_mode: dom.answerTwoPassModeInput.checked,
    move_catalogue_pages: dom.moveCataloguePagesInput.checked,
    strip_pages: dom.stripPagesInput.checked,
  };
}

function parseOptionalInt(raw) {
  const value = String(raw || "").trim();
  if (!value) {
    return null;
  }
  const parsed = parseInt(value, 10);
  return Number.isFinite(parsed) ? parsed : null;
}

function boardQueryString() {
  const config = getConfig();
  return new URLSearchParams({
    source_root: config.source_root,
    workspace_root: config.workspace_root,
  }).toString();
}

async function fetchJson(url, options = {}) {
  const response = await fetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const payload = await response.json();
      message = payload.detail || payload.message || message;
    } catch (_) {
      // ignore non-json bodies
    }
    throw new Error(message);
  }
  return response.json();
}

function flash(message, isError = false) {
  dom.flashMessage.textContent = message || "";
  dom.flashMessage.style.color = isError ? "var(--danger)" : "var(--accent-strong)";
  window.clearTimeout(flash._timer);
  if (!message) {
    return;
  }
  flash._timer = window.setTimeout(() => {
    dom.flashMessage.textContent = "";
  }, 3600);
}

async function loadBoard() {
  const payload = await fetchJson(`/api/tasks?${boardQueryString()}`);
  state.board = payload;
  reconcileSelection(payload.tasks || []);
  renderBoard(payload);
  if (state.currentTaskId) {
    const exists = (payload.tasks || []).some((task) => task.task_id === state.currentTaskId);
    if (!exists) {
      clearTaskDetail();
    }
  }
}

function reconcileSelection(tasks) {
  const allowed = new Set(tasks.filter((task) => task.bulk_selectable).map((task) => task.task_id));
  state.selectedTaskIds = new Set([...state.selectedTaskIds].filter((taskId) => allowed.has(taskId)));
}

function renderBoard(board) {
  renderRuntimeSettings(board.runtime_settings || { task_parallelism: board.max_parallel_tasks });
  renderStage0(board.stage0 || {});
  renderCounts(board.counts || {});
  const bulkSelectableTaskIds = getBulkSelectableTaskIds(board.tasks || []);
  dom.boardUpdatedAt.textContent = board.updated_at ? `最近刷新: ${formatTime(board.updated_at)}` : "";
  dom.selectionInfo.textContent = state.selectedTaskIds.size
    ? `已选择 ${state.selectedTaskIds.size} 本 / 可批量执行 ${bulkSelectableTaskIds.length} 本`
    : `未选择任务 / 可批量执行 ${bulkSelectableTaskIds.length} 本`;
  dom.runAllSelectableBtn.disabled = bulkSelectableTaskIds.length === 0;
  dom.runSelectedBtn.disabled = state.selectedTaskIds.size === 0;

  const tasks = board.tasks || [];
  if (!tasks.length) {
    dom.taskBoard.innerHTML = `<div class="detail-empty">当前 source_root 下还没有可展示的顶层项。</div>`;
    return;
  }

  dom.taskBoard.innerHTML = tasks.map(renderTaskCard).join("");
  dom.taskBoard.querySelectorAll("[data-task-card]").forEach((card) => {
    card.addEventListener("click", () => {
      selectTask(card.dataset.taskCard);
    });
  });
  dom.taskBoard.querySelectorAll("[data-bulk-checkbox]").forEach((checkbox) => {
    checkbox.addEventListener("click", (event) => event.stopPropagation());
    checkbox.addEventListener("change", (event) => {
      const taskId = event.currentTarget.dataset.bulkCheckbox;
      if (event.currentTarget.checked) {
        state.selectedTaskIds.add(taskId);
      } else {
        state.selectedTaskIds.delete(taskId);
      }
      renderBoard(state.board);
    });
  });
}

function getBulkSelectableTaskIds(tasks) {
  return tasks.filter((task) => task.bulk_selectable).map((task) => task.task_id);
}

function renderRuntimeSettings(settings) {
  const taskParallelism = parseInt(settings.task_parallelism || settings.max_parallel_tasks || "40", 10);
  if (Number.isFinite(taskParallelism) && document.activeElement !== dom.maxParallelTasksInput) {
    dom.maxParallelTasksInput.value = String(taskParallelism);
  }
}

function renderTaskCard(task) {
  const isSelected = task.task_id === state.currentTaskId;
  const checked = state.selectedTaskIds.has(task.task_id);
  const checkbox = task.bulk_selectable
    ? `<input class="task-checkbox" data-bulk-checkbox="${escapeHtml(task.task_id)}" type="checkbox" ${checked ? "checked" : ""} />`
    : `<div></div>`;
  const note = task.bulk_disabled_reason || task.last_error_message || (task.continue_action || {}).interruption_reason || "";
  return `
    <article class="task-card ${task.readiness_status === "gray_disabled" ? "gray" : ""} ${isSelected ? "active" : ""}" data-task-card="${escapeHtml(task.task_id)}">
      ${checkbox}
      <div class="task-main">
        <h3>${escapeHtml(task.book_name)}</h3>
        <p class="task-meta">${escapeHtml(task.source_path)}</p>
        <div class="task-badges">
          ${statusPill(task.status)}
          ${statusPill(task.readiness_status, "readiness")}
          ${task.current_stage ? statusPill(task.current_stage, "stage") : ""}
        </div>
        ${note ? `<div class="task-warning">${escapeHtml(note)}</div>` : ""}
      </div>
      <div class="task-stack">
        <p class="task-meta">warning: ${task.warning_count || 0}</p>
        <p class="task-meta">logs: ${task.event_count || 0}</p>
      </div>
    </article>
  `;
}

function renderStage0(stage0) {
  const observed = stage0.observed || {};
  const progress = observed.progress || {};
  dom.stage0SummaryCard.innerHTML = `
    <div class="pill-row">
      ${statusPill(stage0.status || "not_started")}
      ${stage0.active ? `<span class="pill status-running">importer active</span>` : ""}
    </div>
    <h3>stage0 导入器</h3>
    <p class="task-meta">${escapeHtml(stage0.record_path || "")}</p>
    <p class="task-meta">当前 phase: ${escapeHtml(observed.current_phase || "not_started")}</p>
    <p class="task-meta">已完成项: ${escapeHtml(String(progress.phase_item_completed || 0))}</p>
  `;
}

function renderCounts(counts) {
  dom.boardCounts.innerHTML = `
    <h3>任务概览</h3>
    <div class="pill-row">
      ${summaryPill(`总数 ${counts.total || 0}`)}
      ${summaryPill(`可全链路 ${counts.ready_full || 0}`)}
      ${summaryPill(`部分就绪 ${counts.ready_partial || 0}`)}
      ${summaryPill(`灰色项 ${counts.gray_disabled || 0}`)}
      ${summaryPill(`运行中 ${counts.running || 0}`)}
      ${summaryPill(`中断 ${counts.interrupted || 0}`)}
      ${summaryPill(`失败 ${counts.failed || 0}`)}
    </div>
  `;
}

async function selectTask(taskId) {
  state.currentTaskId = taskId;
  state.selectedStageName = null;
  renderBoard(state.board || { tasks: [] });
  await loadTask(taskId);
  connectTaskEvents(taskId);
}

async function loadTask(taskId) {
  const payload = await fetchJson(`/api/tasks/${encodeURIComponent(taskId)}?${boardQueryString()}`);
  renderTaskDetail(payload);
}

function renderTaskDetail(task) {
  if (!task) {
    clearTaskDetail();
    return;
  }
  state.currentTask = task;
  state.selectedStageName = resolveFocusedStage(task, state.selectedStageName);
  dom.taskDetailEmpty.classList.add("hidden");
  dom.taskDetail.classList.remove("hidden");

  dom.detailTaskPath.textContent = task.source_path || "";
  dom.detailTaskTitle.textContent = task.book_name || task.task_id;
  dom.detailStatusPills.innerHTML = [
    statusPill(task.status),
    statusPill(task.readiness_status, "readiness"),
    task.current_stage ? statusPill(task.current_stage, "stage") : "",
  ].join("");

  renderStageCards(task);
  renderStageFocus(task);
  renderExceptionReport(task.exception_report || {});
  renderLogs(task.events || []);
  updateTaskButtons(task);
}

function renderStageCards(task) {
  const runtime = task.runtime || {};
  dom.stageCards.innerHTML = STAGE_NAMES
    .map((stageName) => {
      const stageInfo = (task.stages || {})[stageName] || {};
      const observed = runtime[stageName] || {};
      const isActive = stageName === state.selectedStageName;
      const primaryPath = stagePrimaryPath(stageName, observed);
      const secondaryPath = stageSecondaryPath(stageName, observed);
      const progress = stageProgress(stageName, observed);
      const runDisabled = !canRunStageOnly(task, stageInfo);
      const clearDisabled = !stageInfo.clear_available || task.status === "queued" || task.status === "running";
      const stopDisabled = !stageInfo.stop_available;
      const clearHint = stageInfo.clear_reason && clearDisabled ? `<p class="stage-reason">${escapeHtml(stageInfo.clear_reason)}</p>` : "";
      const stopHint = stageInfo.stop_reason && stopDisabled ? `<p class="stage-reason">${escapeHtml(stageInfo.stop_reason)}</p>` : "";
      const stopNoteText = stageName === "stage4"
        ? "\u505c\u6b62\u8bf7\u6c42\u4f1a\u5728\u5f53\u524d\u5339\u914d\u6b65\u9aa4\u7ed3\u675f\u540e\u751f\u6548\uff1b\u5982\u679c\u6b63\u5728\u7b49\u5f85\u6a21\u578b\u54cd\u5e94\uff0c\u4f1a\u5728\u8be5\u6b21\u8bf7\u6c42\u8fd4\u56de\u540e\u505c\u4f4f\u3002"
        : "\u505c\u6b62\u8bf7\u6c42\u4f1a\u5728\u9636\u6bb5\u8fb9\u754c\u751f\u6548\uff1b\u5982\u679c\u8be5\u9636\u6bb5\u5df2\u5728\u8fd0\u884c\uff0c\u4f1a\u7b49\u5f53\u524d\u9636\u6bb5\u8fd4\u56de\u540e\u505c\u4f4f\u3002";
      const stopNote = stageInfo.stop_available
        ? `<p class="stage-reason">${escapeHtml(stopNoteText)}</p>`
        : "";
      return `
        <div class="stage-card ${isActive ? "active" : ""}" data-stage-card="${escapeHtml(stageName)}" tabindex="0" role="button" aria-pressed="${isActive ? "true" : "false"}">
          <div class="stage-card-header">
            <h4>${stageName}</h4>
            ${isActive ? `<span class="pill status-ready_full">selected</span>` : ""}
          </div>
          <div class="pill-row">
            ${statusPill(observed.status || "not_started")}
            ${stageInfo.available ? `<span class="pill status-ready_full">可运行</span>` : `<span class="pill status-gray_disabled">已禁用</span>`}
          </div>
          ${progress ? `
            <div class="progress-block">
              <div class="progress-label">
                <span>${escapeHtml(progress.label)}</span>
                <span>${escapeHtml(progress.text)}</span>
              </div>
              <div class="progress-track">
                <div class="progress-fill" style="width: ${Math.max(0, Math.min(100, progress.percent)).toFixed(1)}%"></div>
              </div>
            </div>
          ` : ""}
          <p class="task-meta">record: ${escapeHtml(observed.record_path || "-")}</p>
          ${primaryPath ? `<p class="task-meta">output: ${escapeHtml(primaryPath)}</p>` : ""}
          ${secondaryPath ? `<p class="task-meta">extra: ${escapeHtml(secondaryPath)}</p>` : ""}
          <p class="task-meta">warning: ${escapeHtml(String(observed.warning_count || 0))}</p>
          ${stageInfo.reason ? `<p class="stage-reason">${escapeHtml(stageInfo.reason)}</p>` : ""}
          <div class="stage-actions">
            <button class="accent-button small-button" data-run-stage="${escapeHtml(stageName)}" ${runDisabled ? "disabled" : ""}>执行本阶段</button>
            <button class="ghost-button small-button" data-clear-stage="${escapeHtml(stageName)}" ${clearDisabled ? "disabled" : ""}>清空产物</button>
            <button class="danger-button small-button" data-stop-stage="${escapeHtml(stageName)}" ${stopDisabled ? "disabled" : ""}>停止阶段</button>
          </div>
          ${clearHint}
          ${stopHint}
          ${stopNote}
        </div>
      `;
    })
    .join("");

  dom.stageCards.querySelectorAll("[data-stage-card]").forEach((card) => {
    const select = () => focusStage(card.dataset.stageCard);
    card.addEventListener("click", select);
    card.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        select();
      }
    });
  });
  dom.stageCards.querySelectorAll("[data-run-stage]").forEach((button) => {
    button.addEventListener("click", async (event) => {
      event.stopPropagation();
      try {
        await runCurrentTask("stage_only", button.dataset.runStage);
      } catch (error) {
        flash(error.message, true);
      }
    });
  });
  dom.stageCards.querySelectorAll("[data-clear-stage]").forEach((button) => {
    button.addEventListener("click", async (event) => {
      event.stopPropagation();
      try {
        await clearCurrentTaskStage(button.dataset.clearStage);
      } catch (error) {
        flash(error.message, true);
      }
    });
  });
  dom.stageCards.querySelectorAll("[data-stop-stage]").forEach((button) => {
    button.addEventListener("click", async (event) => {
      event.stopPropagation();
      try {
        await stopCurrentTaskStage(button.dataset.stopStage);
      } catch (error) {
        flash(error.message, true);
      }
    });
  });
}

function renderStageFocus(task) {
  const stageName = resolveFocusedStage(task, state.selectedStageName);
  state.selectedStageName = stageName;
  if (!stageName) {
    dom.stageFocusPanel.classList.add("hidden");
    dom.stageFocusPanel.innerHTML = "";
    return;
  }

  const observed = ((task.runtime || {})[stageName]) || {};
  const summaryLines = stageSummaryLines(stageName, observed);
  const pathLines = [
    detailLine("record", observed.record_path),
    detailLine("output", stagePrimaryPath(stageName, observed)),
    detailLine("extra", stageSecondaryPath(stageName, observed)),
    detailLine("started", formatTime(observed.started_at)),
    detailLine("finished", formatTime(observed.finished_at)),
  ].filter(Boolean);

  dom.stageFocusPanel.classList.remove("hidden");
  dom.stageFocusPanel.innerHTML = `
    <div class="stage-focus-header">
      <div>
        <p class="muted-meta">focused stage</p>
        <h4>${escapeHtml(stageName)}</h4>
      </div>
      <div class="pill-row">
        ${statusPill(observed.status || "not_started")}
      </div>
    </div>
    ${pathLines.length ? `<div class="stage-focus-lines">${pathLines.join("")}</div>` : ""}
    ${summaryLines.length ? `<div class="stage-focus-lines">${summaryLines.join("")}</div>` : ""}
  `;
}

function stagePrimaryPath(stageName, observed) {
  if (stageName === "stage2") {
    return observed.output_dir || observed.skeleton_markdown_path || "";
  }
  if (stageName === "stage3") {
    return observed.output_dir || observed.question_markdown_path || "";
  }
  if (stageName === "stage4") {
    return observed.matched_pairs_path || observed.output_dir || "";
  }
  if (stageName === "stage5") {
    return observed.aggregated_json_path || observed.full_transcription_dir || observed.output_dir || "";
  }
  return observed.output_dir || "";
}

function stageSecondaryPath(stageName, observed) {
  if (stageName === "stage4") {
    return observed.source_snapshot_manifest_path || observed.matched_preview_path || "";
  }
  if (stageName === "stage5") {
    return observed.preview_path || "";
  }
  return "";
}

function focusStage(stageName, syncControls = true) {
  if (!STAGE_NAMES.includes(stageName)) {
    return;
  }
  state.selectedStageName = stageName;
  if (syncControls) {
    dom.fromStageSelect.value = stageName;
    dom.singleStageSelect.value = stageName;
  }
  if (state.currentTask) {
    renderTaskDetail(state.currentTask);
  }
}

function resolveFocusedStage(task, preferredStageName) {
  if (preferredStageName && STAGE_NAMES.includes(preferredStageName)) {
    return preferredStageName;
  }
  if (task.current_stage && STAGE_NAMES.includes(task.current_stage)) {
    return task.current_stage;
  }
  const runtime = task.runtime || {};
  for (const stageName of [...STAGE_NAMES].reverse()) {
    const status = String((runtime[stageName] || {}).status || "").trim().toLowerCase();
    if (status && status !== "not_started") {
      return stageName;
    }
  }
  return STAGE_NAMES[0];
}

function stageSummaryLines(stageName, observed) {
  if (stageName === "stage3") {
    return [
      detailLine("question pages", `${observed.question?.page_done || 0}/${observed.question?.page_total || 0}`),
      detailLine("answer pages", `${observed.answer?.page_done || 0}/${observed.answer?.page_total || 0}`),
    ].filter(Boolean);
  }
  if (stageName === "stage4") {
    return [
      detailLine("exact", observed.exact_count),
      detailLine("probable", observed.probable_count),
      detailLine("unresolved", observed.unresolved_count),
    ].filter(Boolean);
  }
  if (stageName === "stage5") {
    return [
      detailLine("mode", observed.export_mode || observed.summary?.export_mode),
      detailLine("pairs", observed.summary?.pair_count),
    ].filter(Boolean);
  }
  return [detailLine("warning", observed.warning_count)].filter(Boolean);
}

function detailLine(label, value) {
  if (value === null || value === undefined || value === "") {
    return "";
  }
  return `<p class="task-meta"><strong>${escapeHtml(label)}:</strong> ${escapeHtml(String(value))}</p>`;
}

function stageProgress(stageName, observed) {
  if (stageName === "stage1") {
    return buildProgress("docs", observed.completed_doc_count || 0, observed.doc_count || 0);
  }
  if (stageName === "stage3") {
    const done = (observed.question?.page_done || 0) + (observed.answer?.page_done || 0);
    const total = (observed.question?.page_total || 0) + (observed.answer?.page_total || 0);
    return buildProgress("pages", done, total);
  }
  if (stageName === "stage4") {
    return buildProgress("pairs", observed.resolved_count || 0, observed.total_count || 0);
  }
  return null;
}

function buildProgress(label, done, total) {
  const safeDone = Number(done || 0);
  const safeTotal = Number(total || 0);
  if (!Number.isFinite(safeDone) || !Number.isFinite(safeTotal) || safeTotal <= 0) {
    return null;
  }
  return {
    label,
    done: safeDone,
    total: safeTotal,
    text: `${safeDone}/${safeTotal}`,
    percent: (safeDone / safeTotal) * 100,
  };
}

function renderExceptionReport(report) {
  const issues = report.stage_issues || [];
  const warnings = report.warnings || [];
  const suggestions = report.recovery_suggestions || [];
  dom.exceptionReport.innerHTML = `
    <div class="issue-block ${report.last_failure ? "error" : "warning"}">
      <p class="issue-text"><strong>最近状态:</strong> ${escapeHtml(report.status || "-")}</p>
      <p class="issue-text"><strong>最近错误:</strong> ${escapeHtml(report.last_error_message || "无")}</p>
      <p class="issue-text"><strong>失败阶段:</strong> ${escapeHtml((report.last_failure || {}).stage || "无")}</p>
    </div>
    ${issues.length ? `
      <div class="issue-block warning">
        <p class="issue-text"><strong>阶段问题</strong></p>
        <ul class="issue-list">${issues.map((issue) => `<li>${escapeHtml(`${issue.stage}: ${issue.message}`)}</li>`).join("")}</ul>
      </div>
    ` : ""}
    ${warnings.length ? `
      <div class="issue-block warning">
        <p class="issue-text"><strong>warning 汇总</strong></p>
        <ul class="issue-list">${warnings.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>
      </div>
    ` : ""}
    ${suggestions.length ? `
      <div class="issue-block">
        <p class="issue-text"><strong>恢复建议</strong></p>
        <ul class="issue-list">${suggestions.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>
      </div>
    ` : ""}
  `;
}

function renderLogs(events) {
  if (!events.length) {
    dom.taskLogTimeline.innerHTML = `<div class="issue-block"><p class="issue-text">当前还没有结构化日志。</p></div>`;
    return;
  }
  dom.taskLogTimeline.innerHTML = [...events]
    .reverse()
    .map((event) => `
      <div class="log-entry">
        <div class="log-entry-header">
          <span class="log-kind">${escapeHtml(event.kind || "event")}</span>
          <span class="muted-meta">${escapeHtml(formatTime(event.at))}</span>
        </div>
        <p class="log-message">${escapeHtml(event.message || "")}</p>
        <p class="muted-meta">status: ${escapeHtml(event.status || "-")} ${event.stage ? `| stage: ${escapeHtml(event.stage)}` : ""}</p>
      </div>
    `)
    .join("");
}

function updateTaskButtons(task) {
  const stages = task.stages || {};
  const currentFromStage = dom.fromStageSelect.value;
  const currentSingleStage = dom.singleStageSelect.value;
  const continueAction = task.continue_action || {};
  const timeoutAutoContinue = task.timeout_auto_continue || {};
  dom.runFromStageBtn.textContent = `从 ${currentFromStage} 执行到 stage5`;
  dom.runStageOnlyBtn.textContent = `只执行 ${currentSingleStage}`;
  dom.runFullBtn.disabled = task.readiness_status !== "ready_full" || isTaskBusy(task);
  dom.runFromStageBtn.disabled = !canRunFromStage(task, currentFromStage);
  dom.runStageOnlyBtn.disabled = !canRunStageOnly(task, stages[currentSingleStage]);
  dom.continueAutoBtn.disabled = !continueAction.available || isTaskBusy(task);
  dom.continueAutoBtn.textContent = continueAction.resume_stage
    ? `继续自动执行：${continueAction.resume_stage}`
    : "继续自动执行";
  dom.continueAutoHint.textContent = continueAction.available
    ? [continueAction.interruption_reason, (continueAction.chain || []).length ? `链路：${(continueAction.chain || []).join(" → ")}` : ""]
        .filter(Boolean)
        .join(" | ")
    : (continueAction.reason || "");
  dom.timeoutAutoContinueInput.checked = Boolean(timeoutAutoContinue.enabled);
  dom.timeoutAutoContinueInput.disabled = task.task_kind === "gray";
  dom.timeoutAutoContinueHint.textContent = [
    timeoutAutoContinue.scheduled ? `已计划于 ${formatTime(timeoutAutoContinue.scheduled_for)} 自动继续` : "",
    timeoutAutoContinue.reason || "",
  ]
    .filter(Boolean)
    .join(" | ");
}

function isTaskBusy(task) {
  return task.status === "running" || task.status === "queued";
}

function canRunFromStage(task, stageName) {
  if (isTaskBusy(task)) {
    return false;
  }
  if (stageName === "stage1") {
    return task.readiness_status === "ready_full";
  }
  const stageInfo = (task.stages || {})[stageName];
  return Boolean(stageInfo && stageInfo.available);
}

function canRunStageOnly(task, stageInfo) {
  if (isTaskBusy(task)) {
    return false;
  }
  return Boolean(stageInfo && stageInfo.available);
}

function clearTaskDetail() {
  state.currentTaskId = null;
  state.currentTask = null;
  state.selectedStageName = null;
  if (state.taskEventSource) {
    state.taskEventSource.close();
    state.taskEventSource = null;
  }
  dom.taskDetailEmpty.classList.remove("hidden");
  dom.taskDetail.classList.add("hidden");
  dom.stageFocusPanel.classList.add("hidden");
  dom.stageFocusPanel.innerHTML = "";
  dom.continueAutoHint.textContent = "";
  dom.timeoutAutoContinueInput.checked = false;
  dom.timeoutAutoContinueInput.disabled = true;
  dom.timeoutAutoContinueHint.textContent = "";
}

async function runStage0() {
  const config = getConfig();
  await fetchJson("/api/stage0/run", {
    method: "POST",
    body: JSON.stringify({
      source_root: config.source_root,
      workspace_root: config.workspace_root,
      provider_profile: config.provider_profile,
    }),
  });
  flash("stage0 导入器已启动");
  await loadBoard();
}

async function saveRuntimeSettings() {
  const config = getConfig();
  const board = await fetchJson("/api/runtime-settings", {
    method: "POST",
    body: JSON.stringify({
      source_root: config.source_root,
      workspace_root: config.workspace_root,
      task_parallelism: config.task_parallelism,
    }),
  });
  state.board = board;
  renderBoard(board);
  flash(`stage1-5 并行度已更新为 ${config.task_parallelism}`);
}

async function runSelectedTasks() {
  const selectedTaskIds = [...state.selectedTaskIds];
  if (!selectedTaskIds.length) {
    flash("没有可提交的选中任务", true);
    return;
  }
  const config = getConfig();
  await fetchJson("/api/tasks/run-bulk", {
    method: "POST",
    body: JSON.stringify({
      source_root: config.source_root,
      workspace_root: config.workspace_root,
      task_ids: selectedTaskIds,
      provider_profile: config.provider_profile,
      model: config.model,
      reasoning_effort: config.reasoning_effort,
      dpi: config.dpi,
      prefix_limit: config.prefix_limit,
      suffix_limit: config.suffix_limit,
      move_catalogue_pages: config.move_catalogue_pages,
      strip_pages: config.strip_pages,
      resume: config.resume,
      max_question_pages: config.max_question_pages,
      max_answer_pages: config.max_answer_pages,
      answer_two_pass_mode: config.answer_two_pass_mode,
    }),
  });
  flash(`批量任务已提交：${selectedTaskIds.length} 本`);
  await loadBoard();
}

async function runAllSelectableTasks() {
  await loadBoard();
  const taskIds = getBulkSelectableTaskIds((state.board || {}).tasks || []);
  if (!taskIds.length) {
    flash("当前 source_root 没有可批量执行的任务", true);
    return;
  }
  state.selectedTaskIds = new Set(taskIds);
  renderBoard(state.board);
  await runSelectedTasks();
}

async function runCurrentTask(mode, stage = null) {
  if (!state.currentTaskId) {
    return;
  }
  const config = getConfig();
  await fetchJson(`/api/tasks/${encodeURIComponent(state.currentTaskId)}/run`, {
    method: "POST",
    body: JSON.stringify({
      source_root: config.source_root,
      workspace_root: config.workspace_root,
      mode,
      stage,
      provider_profile: config.provider_profile,
      model: config.model,
      reasoning_effort: config.reasoning_effort,
      dpi: config.dpi,
      prefix_limit: config.prefix_limit,
      suffix_limit: config.suffix_limit,
      move_catalogue_pages: config.move_catalogue_pages,
      strip_pages: config.strip_pages,
      resume: config.resume,
      max_question_pages: config.max_question_pages,
      max_answer_pages: config.max_answer_pages,
      answer_two_pass_mode: config.answer_two_pass_mode,
    }),
  });
  flash(`任务 ${state.currentTaskId} 已提交`);
  await loadTask(state.currentTaskId);
  await loadBoard();
}

async function continueCurrentTask() {
  if (!state.currentTaskId) {
    return;
  }
  const config = getConfig();
  await fetchJson(`/api/tasks/${encodeURIComponent(state.currentTaskId)}/continue`, {
    method: "POST",
    body: JSON.stringify({
      source_root: config.source_root,
      workspace_root: config.workspace_root,
      provider_profile: config.provider_profile,
      model: config.model,
      reasoning_effort: config.reasoning_effort,
      dpi: config.dpi,
      prefix_limit: config.prefix_limit,
      suffix_limit: config.suffix_limit,
      move_catalogue_pages: config.move_catalogue_pages,
      strip_pages: config.strip_pages,
      max_question_pages: config.max_question_pages,
      max_answer_pages: config.max_answer_pages,
      answer_two_pass_mode: config.answer_two_pass_mode,
    }),
  });
  flash(`已继续自动执行：${state.currentTaskId}`);
  await loadTask(state.currentTaskId);
  await loadBoard();
}

async function setCurrentTaskTimeoutAutoContinue(enabled) {
  if (!state.currentTaskId) {
    return;
  }
  const config = getConfig();
  await fetchJson(`/api/tasks/${encodeURIComponent(state.currentTaskId)}/timeout-auto-continue`, {
    method: "POST",
    body: JSON.stringify({
      source_root: config.source_root,
      workspace_root: config.workspace_root,
      enabled: Boolean(enabled),
    }),
  });
  flash(
    enabled
      ? `已开启超时后自动继续：${state.currentTaskId}`
      : `已关闭超时后自动继续：${state.currentTaskId}`,
  );
  await loadTask(state.currentTaskId);
  await loadBoard();
}

async function clearCurrentTaskStage(stage) {
  if (!state.currentTaskId) {
    return;
  }
  const config = getConfig();
  await fetchJson(`/api/tasks/${encodeURIComponent(state.currentTaskId)}/clear-stage`, {
    method: "POST",
    body: JSON.stringify({
      source_root: config.source_root,
      workspace_root: config.workspace_root,
      stage,
    }),
  });
  flash(`${stage} 产物已清空`);
  await loadTask(state.currentTaskId);
  await loadBoard();
}

async function stopCurrentTaskStage(stage) {
  if (!state.currentTaskId) {
    return;
  }
  const config = getConfig();
  await fetchJson(`/api/tasks/${encodeURIComponent(state.currentTaskId)}/stop-stage`, {
    method: "POST",
    body: JSON.stringify({
      source_root: config.source_root,
      workspace_root: config.workspace_root,
      stage,
    }),
  });
  flash(`${stage} 已发送停止请求`);
  await loadTask(state.currentTaskId);
  await loadBoard();
}

function connectBoardEvents() {
  if (state.boardEventSource) {
    state.boardEventSource.close();
  }
  state.boardEventSource = new EventSource(`/api/tasks/events?${boardQueryString()}`);
  state.boardEventSource.onmessage = (event) => {
    const payload = JSON.parse(event.data);
    state.board = payload;
    reconcileSelection(payload.tasks || []);
    renderBoard(payload);
  };
}

function connectTaskEvents(taskId) {
  if (state.taskEventSource) {
    state.taskEventSource.close();
  }
  state.taskEventSource = new EventSource(`/api/tasks/${encodeURIComponent(taskId)}/events?${boardQueryString()}`);
  state.taskEventSource.onmessage = (event) => {
    const payload = JSON.parse(event.data);
    if (payload.task_id === state.currentTaskId) {
      renderTaskDetail(payload);
    }
  };
}

function formatTime(raw) {
  if (!raw) {
    return "-";
  }
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) {
    return raw;
  }
  return date.toLocaleString();
}

function statusPill(value, kind = "status") {
  if (!value) {
    return "";
  }
  const label = kind === "stage" ? `当前 ${value}` : value;
  return `<span class="pill status-${escapeHtml(value)}">${escapeHtml(label)}</span>`;
}

function summaryPill(text) {
  return `<span class="pill status-ready_full">${escapeHtml(text)}</span>`;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

dom.refreshBoardBtn.addEventListener("click", async () => {
  try {
    await loadBoard();
    connectBoardEvents();
  } catch (error) {
    flash(error.message, true);
  }
});

dom.runStage0Btn.addEventListener("click", async () => {
  try {
    await runStage0();
  } catch (error) {
    flash(error.message, true);
  }
});

dom.runAllSelectableBtn.addEventListener("click", async () => {
  try {
    await runAllSelectableTasks();
  } catch (error) {
    flash(error.message, true);
  }
});

dom.runSelectedBtn.addEventListener("click", async () => {
  try {
    await runSelectedTasks();
  } catch (error) {
    flash(error.message, true);
  }
});

dom.maxParallelTasksInput.addEventListener("change", async () => {
  try {
    await saveRuntimeSettings();
  } catch (error) {
    flash(error.message, true);
  }
});

dom.sourceRootInput.addEventListener("change", async () => {
  try {
    clearTaskDetail();
    state.selectedTaskIds = new Set();
    await loadBoard();
    connectBoardEvents();
  } catch (error) {
    flash(error.message, true);
  }
});

dom.workspaceRootInput.addEventListener("change", async () => {
  try {
    clearTaskDetail();
    state.selectedTaskIds = new Set();
    await loadBoard();
    connectBoardEvents();
  } catch (error) {
    flash(error.message, true);
  }
});

dom.runFullBtn.addEventListener("click", async () => {
  try {
    await runCurrentTask("full");
  } catch (error) {
    flash(error.message, true);
  }
});

dom.runFromStageBtn.addEventListener("click", async () => {
  try {
    await runCurrentTask("from_stage", dom.fromStageSelect.value);
  } catch (error) {
    flash(error.message, true);
  }
});

dom.runStageOnlyBtn.addEventListener("click", async () => {
  try {
    await runCurrentTask("stage_only", dom.singleStageSelect.value);
  } catch (error) {
    flash(error.message, true);
  }
});

dom.continueAutoBtn.addEventListener("click", async () => {
  try {
    await continueCurrentTask();
  } catch (error) {
    flash(error.message, true);
  }
});

dom.timeoutAutoContinueInput.addEventListener("change", async () => {
  try {
    await setCurrentTaskTimeoutAutoContinue(dom.timeoutAutoContinueInput.checked);
  } catch (error) {
    dom.timeoutAutoContinueInput.checked = !dom.timeoutAutoContinueInput.checked;
    flash(error.message, true);
  }
});

dom.fromStageSelect.addEventListener("change", async () => {
  if (state.currentTask) {
    focusStage(dom.fromStageSelect.value, false);
  }
});

dom.singleStageSelect.addEventListener("change", async () => {
  if (state.currentTask) {
    focusStage(dom.singleStageSelect.value, false);
  }
});

window.addEventListener("DOMContentLoaded", async () => {
  try {
    await loadBoard();
    connectBoardEvents();
  } catch (error) {
    flash(error.message, true);
  }
});
