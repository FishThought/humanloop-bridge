(() => {
  "use strict";

  const state = {
    token: localStorage.getItem("hlb_token") || "",
    sessions: [],
    activeSid: null,
    activeSession: null,
    cards: [],
    activeCardId: null,
    traceEvents: [],
    traceFilter: "all",
    family: null,
    tab: "cards",
    pollTimer: null,
    discoveredLogs: [],
    logsScanned: false,
    lastHooksInit: null,
  };

  // Capture ?token=... from one-click launch URLs and strip from address bar
  const urlParams = new URLSearchParams(window.location.search);
  if (urlParams.has("token")) {
    const t = (urlParams.get("token") || "").trim();
    if (t) {
      state.token = t;
      localStorage.setItem("hlb_token", t);
    }
    urlParams.delete("token");
    const cleanUrl = window.location.pathname + (urlParams.toString() ? "?" + urlParams.toString() : "");
    window.history.replaceState({}, "", cleanUrl);
  }

  const $ = (id) => document.getElementById(id);

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function showToast(msg) {
    const toast = $("toast");
    toast.textContent = msg;
    toast.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => toast.classList.add("hidden"), 2800);
  }

  async function api(method, path, body) {
    const headers = {};
    if (state.token) headers["X-HLB-Token"] = state.token;
    const opts = { method, headers };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(path, opts);
    const text = await resp.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (_) { data = { raw: text }; }
    if (!resp.ok) {
      if (resp.status === 401) {
        $("auth-token-input").value = state.token;
        if (!$("auth-dialog").open) $("auth-dialog").showModal();
      }
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
  }

  async function checkHealth() {
    try {
      const h = await fetch("/api/health").then((r) => r.json());
      $("health-dot").className = "dot ok";
      const ver = h.version ? ` v${h.version}` : "";
      $("health-text").textContent = (h.auth_required ? "已连接 · 令牌保护开启" : "已连接 · 本机免密模式") + ver;
    } catch (_) {
      $("health-dot").className = "dot err";
      $("health-text").textContent = "服务离线";
    }
  }

  async function refreshAll(silent = false) {
    await checkHealth();
    try {
      const data = await api("GET", "/api/sessions");
      state.sessions = data.sessions || [];
      if (!state.activeSid && state.sessions.length > 0) {
        state.activeSid = state.sessions[0].session_id;
      }
      if (state.activeSid && !state.sessions.some((s) => s.session_id === state.activeSid)) {
        state.activeSid = state.sessions.length ? state.sessions[0].session_id : null;
      }
      renderSessions();
      if (state.activeSid) {
        await refreshActiveSession();
      } else {
        renderEmptyActive();
      }
    } catch (err) {
      if (!silent) showToast("加载失败：" + err.message);
    }
  }

  async function refreshActiveSession() {
    const sid = state.activeSid;
    if (!sid) return;
    const [detail, cardsRes, traceRes] = await Promise.all([
      api("GET", `/api/sessions/${sid}`),
      api("GET", `/api/sessions/${sid}/cards`),
      api("GET", `/api/sessions/${sid}/trace`),
    ]);
    state.activeSession = detail.session;
    state.family = detail.family;
    state.cards = cardsRes.cards || [];
    state.traceEvents = traceRes.events || [];

    if (state.cards.length > 0) {
      const pending = state.cards.find((c) => c.decision?.status === "pending");
      if (!state.activeCardId || !state.cards.some((c) => c.card_id === state.activeCardId)) {
        state.activeCardId = pending ? pending.card_id : state.cards[state.cards.length - 1].card_id;
      }
    } else {
      state.activeCardId = null;
    }

    renderTopbar();
    renderCardList();
    renderInspector();
    renderTrace();
    renderFamily();
  }

  function renderSessions() {
    $("session-count").textContent = String(state.sessions.length);
    const box = $("session-list");
    box.replaceChildren();
    if (!state.sessions.length) {
      box.appendChild(el("div", "muted", "暂无会话，等待 Agent 接入..."));
      return;
    }
    for (const s of state.sessions) {
      const item = el("div", "session-item" + (s.session_id === state.activeSid ? " active" : ""));
      const top = el("div", "session-item-top");
      const prefix = s.parent_session_id ? "⑂ " : "";
      top.appendChild(el("div", "session-item-title", prefix + (s.title || s.session_id)));
      const st = s.breakpoint?.status || "running";
      top.appendChild(el("span", "pill " + st, st));
      item.appendChild(top);
      const meta = el("div", "session-item-meta");
      meta.appendChild(el("span", "", `${s.agent_kind || "dsh"} · ${s.card_count || 0} 卡`));
      meta.appendChild(el("span", "", s.session_id));
      item.appendChild(meta);
      item.addEventListener("click", () => {
        state.activeSid = s.session_id;
        state.activeCardId = null;
        renderSessions();
        refreshActiveSession().catch((e) => showToast(e.message));
      });
      box.appendChild(item);
    }
  }

  function renderEmptyActive() {
    $("active-title").textContent = "未选择会话";
    $("active-status").classList.add("hidden");
    $("active-meta").textContent = "在 dsh 或外部 Agent 中调用 hl_attach / hl_checkpoint 后将自动出现。";
    $("mode-select").disabled = true;
    $("btn-init-hooks").disabled = true;
    $("btn-pause").disabled = true;
    $("live-counters").replaceChildren();
    $("card-list").replaceChildren();
    $("inspector-body").classList.add("hidden");
    $("inspector-empty").classList.remove("hidden");
  }

  function renderTopbar() {
    const s = state.activeSession;
    if (!s) return renderEmptyActive();
    const bp = s.breakpoint || {};
    $("active-title").textContent = s.title || s.session_id;
    const stPill = $("active-status");
    stPill.textContent = bp.status || "running";
    stPill.className = "pill " + (bp.status || "running");
    $("active-meta").textContent = `${s.session_id}  |  ${s.workspace_dir || "无绑定目录"}`;

    const modeSel = $("mode-select");
    modeSel.disabled = false;
    modeSel.value = bp.mode || "card";
    $("btn-init-hooks").disabled = false;
    $("btn-pause").disabled = false;

    const counters = $("live-counters");
    counters.replaceChildren();
    counters.appendChild(el("span", "", `写/执行步数: ${bp.ops_since_card || 0}`));
    counters.appendChild(el("span", "", `只读步数: ${bp.readonly_ops_since_card || 0}`));
    counters.appendChild(el("span", "", `连续报错: ${bp.consecutive_errors || 0}`));
    if (s.transcript_path && !$("dsh-log-input").value) {
      $("dsh-log-input").value = s.transcript_path;
    }
  }

  function renderCardList() {
    $("cards-count").textContent = `${state.cards.length} 张`;
    const list = $("card-list");
    list.replaceChildren();
    if (!state.cards.length) {
      list.appendChild(el("div", "empty-state", "该会话尚未提交检查点卡片。"));
      return;
    }
    for (const c of state.cards) {
      const decStatus = c.decision?.status || "pending";
      const cls = "card-tile" + (c.card_id === state.activeCardId ? " active" : "") + (decStatus === "pending" ? " pending" : "");
      const tile = el("div", cls);
      const top = el("div", "card-tile-top");
      top.appendChild(el("span", "card-id-badge", c.card_id));
      top.appendChild(el("span", "pill " + decStatus, decStatus === "pending" ? "待审批" : (c.decision?.action || decStatus)));
      tile.appendChild(top);
      tile.appendChild(el("div", "card-tile-title", c.title || "未命名卡片"));
      const flags = c.objective_evidence?.discrepancy_flags || [];
      const tools = c.objective_evidence?.tools || {};
      const foot = el("div", "card-tile-foot");
      foot.appendChild(el("span", "", `工具 ${tools.total || 0} / 错 ${tools.error_count || 0}`));
      foot.appendChild(el("span", "", flags.length ? `⚠ ${flags.length} 项偏差` : (c.claimed_outcome || "")));
      tile.appendChild(foot);
      tile.addEventListener("click", () => {
        state.activeCardId = c.card_id;
        renderCardList();
        renderInspector();
      });
      list.appendChild(tile);
    }
  }

  function renderInspector() {
    const card = state.cards.find((c) => c.card_id === state.activeCardId);
    if (!card) {
      $("inspector-body").classList.add("hidden");
      $("inspector-empty").classList.remove("hidden");
      return;
    }
    $("inspector-empty").classList.add("hidden");
    $("inspector-body").classList.remove("hidden");

    $("ins-card-id").textContent = card.card_id;
    $("ins-title").textContent = card.title || "";
    const out = card.claimed_outcome || "in_progress";
    const outPill = $("ins-outcome");
    outPill.textContent = out;
    outPill.className = "pill " + out;
    $("ins-sub").textContent = `创建于 ${card.created_at || ""} · 快照文件 ${card.snapshot?.file_count ?? 0} 个`;

    const isPending = card.decision?.status === "pending";
    $("decision-box").classList.toggle("hidden", !isPending);
    const decSum = $("decision-summary");
    if (!isPending && card.decision) {
      decSum.classList.remove("hidden");
      const g = card.decision.guidance ? ` ｜ 指导：${card.decision.guidance}` : "";
      decSum.textContent = `已审批：${card.decision.action || card.decision.status}${g}`;
    } else {
      decSum.classList.add("hidden");
    }

    renderEvidence(card.objective_evidence || {});

    $("ins-problem").textContent = card.problem || "";
    $("ins-plan").textContent = card.plan || "";

    const facts = card.verified_facts || [];
    $("ins-facts-wrap").classList.toggle("hidden", !facts.length);
    const factsUl = $("ins-facts");
    factsUl.replaceChildren();
    for (const f of facts) factsUl.appendChild(el("li", "", f));

    const qs = card.open_questions || [];
    $("ins-questions-wrap").classList.toggle("hidden", !qs.length);
    const qsUl = $("ins-questions");
    qsUl.replaceChildren();
    for (const q of qs) qsUl.appendChild(el("li", "", q));

    const summary = (card.evidence_summary || "").trim();
    $("ins-summary-wrap").classList.toggle("hidden", !summary);
    $("ins-summary").textContent = summary;
  }

  function renderEvidence(ev) {
    const span = ev.span || {};
    $("ev-span-meta").textContent = `区间 ${span.since_card_id || "起点"} → 当前 · ${span.task_tool_calls || 0} 次任务工具`;

    const flagsBox = $("ev-flags");
    flagsBox.replaceChildren();
    const flags = ev.discrepancy_flags || [];
    for (const f of flags) {
      const sev = f.severity || "info";
      const ids = (f.source_event_ids || []).join(", ");
      const item = el("div", "flag-item " + sev, `[${sev.toUpperCase()} · ${f.code}] ${f.message}` + (ids ? ` (${ids})` : ""));
      flagsBox.appendChild(item);
    }

    const toolsBox = $("ev-tools");
    toolsBox.replaceChildren();
    const tools = ev.tools || {};
    toolsBox.appendChild(el("div", "kv-label", `区间工具执行（总计 ${tools.total || 0}，失败 ${tools.error_count || 0}）`));
    const chips = el("div", "ev-chips");
    for (const [name, cnt] of Object.entries(tools.by_tool || {})) {
      chips.appendChild(el("span", "ev-chip", `${name}: ${cnt}`));
    }
    if (!chips.childNodes.length) chips.appendChild(el("span", "muted", "本区间暂无 Hook 工具记录"));
    toolsBox.appendChild(chips);

    for (const err of tools.recent_errors || []) {
      const line = `[${err.event_id}] ${err.tool} (exit=${err.exit_code ?? "?"}) ${err.target || ""} — ${err.excerpt || ""}`;
      toolsBox.appendChild(el("div", "flag-item high", line));
    }

    const diffBox = $("ev-diff");
    diffBox.replaceChildren();
    const diff = ev.workspace_diff || {};
    const added = diff.added || [];
    const modified = diff.modified || [];
    const deleted = diff.deleted || [];
    diffBox.appendChild(
      el("div", "kv-label", `工作区文件变化 (basis=${diff.basis || "unknown"}): +${added.length} / ~${modified.length} / -${deleted.length}`)
    );
    for (const p of diff.patches || []) {
      const det = document.createElement("details");
      det.className = "diff-details";
      det.appendChild(el("summary", "", `[${p.change}] ${p.path}` + (p.binary ? " (binary)" : "")));
      if (!p.binary && p.diff) {
        det.appendChild(el("pre", "diff-pre", p.diff));
      }
      diffBox.appendChild(det);
    }
  }

  function renderTrace() {
    const box = $("trace-list");
    box.replaceChildren();
    const events = state.traceEvents.filter((e) => {
      const t = e.type || "";
      if (state.traceFilter === "hook") return t.startsWith("hook_");
      if (state.traceFilter === "card") return t === "card_submitted" || t === "decision" || t.startsWith("branch_") || t === "manual_pause_requested";
      if (state.traceFilter === "dsh") return t.startsWith("dsh_");
      return true;
    });
    if (!events.length) {
      box.appendChild(el("div", "empty-state", "暂无匹配的轨迹事件。"));
      return;
    }
    for (const e of events.slice().reverse()) {
      const p = e.payload || {};
      const row = el("div", "trace-row" + (p.failed || p.decision === "block" ? " failed" : ""));
      row.appendChild(el("div", "trace-id", e.event_id || `#${e.seq}`));
      row.appendChild(el("div", "trace-type", e.type || ""));
      let detail = "";
      if (e.type === "hook_post") {
        detail = `${p.tool_name} [${p.category}] failed=${p.failed} exit=${p.exit_code ?? "-"} ${p.target || ""}\n${p.excerpt || ""}`.trim();
      } else if (e.type === "hook_pre") {
        detail = `${p.tool_name} -> ${p.decision}` + (p.reason ? ` (${p.reason})` : "");
      } else if (e.type === "dsh_event") {
        detail = `[${p.dsh_type}] ${p.summary || ""}`;
      } else {
        detail = JSON.stringify(p);
      }
      row.appendChild(el("div", "trace-detail", detail));
      box.appendChild(row);
    }
  }

  function renderFamily() {
    const box = $("family-view");
    box.replaceChildren();
    const nodes = state.family?.nodes || [];
    if (!nodes.length) {
      box.appendChild(el("div", "empty-state", "暂无谱系信息。"));
      return;
    }
    for (const n of nodes) {
      const card = el("div", "family-node" + (n.session_id === state.activeSid ? " current" : ""));
      const left = el("div");
      const title = (n.parent_session_id ? `⑂ 源自 ${n.parent_session_id} @ ${n.parent_checkpoint_id} → ` : "● 根会话 · ") + (n.title || n.session_id);
      left.appendChild(el("div", "", title));
      left.appendChild(el("div", "muted", `${n.session_id} · ${n.workspace_dir || ""}`));
      card.appendChild(left);
      const right = el("div");
      right.appendChild(el("span", "pill " + (n.status || "running"), `${n.status || "running"} · ${n.card_count || 0} 卡`));
      card.appendChild(right);
      card.addEventListener("click", () => {
        state.activeSid = n.session_id;
        state.activeCardId = null;
        renderSessions();
        refreshActiveSession().catch((e) => showToast(e.message));
      });
      box.appendChild(card);
    }
  }

  // ---------- Event Bindings ----------

  $("btn-refresh").addEventListener("click", () => refreshAll(false));

  $("btn-auth").addEventListener("click", () => {
    $("auth-token-input").value = state.token;
    $("auth-dialog").showModal();
  });
  $("btn-auth-cancel").addEventListener("click", () => $("auth-dialog").close());
  $("auth-dialog").querySelector("form").addEventListener("submit", (e) => {
    e.preventDefault();
    state.token = $("auth-token-input").value.trim();
    localStorage.setItem("hlb_token", state.token);
    $("auth-dialog").close();
    refreshAll(false);
  });

  $("mode-select").addEventListener("change", async (e) => {
    if (!state.activeSid) return;
    try {
      await api("POST", `/api/sessions/${state.activeSid}/mode`, { mode: e.target.value });
      showToast("已切换断点模式：" + e.target.value);
      await refreshActiveSession();
    } catch (err) {
      showToast(err.message);
    }
  });

  $("btn-pause").addEventListener("click", async () => {
    if (!state.activeSid) return;
    try {
      await api("POST", `/api/sessions/${state.activeSid}/pause`, { reason: "操作员在 Web UI 点击手动下断点" });
      showToast("已下发手动断点：Agent 下一次工具调用将被拦停打卡");
      await refreshActiveSession();
    } catch (err) {
      showToast(err.message);
    }
  });

  async function submitDecision(action) {
    if (!state.activeSid || !state.activeCardId) return;
    try {
      const guidance = $("guidance-input").value.trim();
      await api("POST", `/api/sessions/${state.activeSid}/checkpoints/${state.activeCardId}/decide`, { action, guidance });
      $("guidance-input").value = "";
      showToast(`已提交审批：${action}`);
      await refreshActiveSession();
    } catch (err) {
      showToast(err.message);
    }
  }
  $("btn-decide-continue").addEventListener("click", () => submitDecision("continue"));
  $("btn-decide-guide").addEventListener("click", () => submitDecision("guide"));
  $("btn-decide-abort").addEventListener("click", () => submitDecision("abort"));

  // Branch dialog
  $("btn-branch").addEventListener("click", () => {
    if (!state.activeCardId) return;
    $("branch-card-label").textContent = state.activeCardId;
    $("branch-title-input").value = "";
    $("branch-guidance-input").value = "";
    $("branch-result").classList.add("hidden");
    $("branch-dialog").showModal();
  });
  $("btn-branch-close").addEventListener("click", () => $("branch-dialog").close());
  $("branch-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeSid || !state.activeCardId) return;
    try {
      const res = await api("POST", `/api/sessions/${state.activeSid}/cards/${state.activeCardId}/branch`, {
        title: $("branch-title-input").value.trim() || undefined,
        guidance: $("branch-guidance-input").value.trim(),
        strategy: $("branch-strategy-select").value,
      });
      const out = $("branch-result");
      out.textContent = [
        `新分支会话: ${res.session_id}`,
        `工作区路径: ${res.workspace_dir}`,
        `交接文档: ${res.handoff_path}`,
        `DSH 交互命令:\n${res.commands?.dsh_interactive || ""}`,
      ].join("\n\n");
      out.classList.remove("hidden");
      showToast("分支已创建：" + res.session_id);
      await refreshAll(true);
    } catch (err) {
      showToast("创建分支失败：" + err.message);
    }
  });

  async function copyText(text, label) {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      showToast(`已复制${label}`);
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
      showToast(`已复制${label}`);
    }
  }

  function formatBytes(n) {
    const val = Number(n) || 0;
    if (val < 1024) return `${val}B`;
    if (val < 1024 * 1024) return `${(val / 1024).toFixed(1)}KB`;
    return `${(val / (1024 * 1024)).toFixed(1)}MB`;
  }

  function renderLogSelect() {
    const sel = $("dsh-log-select");
    const prevVal = sel.value;
    sel.replaceChildren();
    const logs = state.discoveredLogs || [];
    const headOpt = document.createElement("option");
    headOpt.value = "";
    headOpt.textContent = logs.length
      ? `已发现 ${logs.length} 个本机 DSH 日志（点击选择）`
      : "未扫描到本机 DSH 日志（可手动粘贴路径）";
    sel.appendChild(headOpt);
    for (const item of logs) {
      const opt = document.createElement("option");
      opt.value = item.path;
      const folder = item.parent ? `${item.parent}/` : "";
      opt.textContent = `${folder}${item.filename} · ${formatBytes(item.size)} · ${item.mtime_iso}`;
      sel.appendChild(opt);
    }
    if (prevVal && logs.some((x) => x.path === prevVal)) {
      sel.value = prevVal;
    }
  }

  async function scanDshLogs(showFeedback = false) {
    try {
      const res = await api("GET", "/api/dsh/logs?limit=25");
      state.discoveredLogs = res.logs || [];
      state.logsScanned = true;
      renderLogSelect();
      if (state.discoveredLogs.length > 0 && !$("dsh-log-input").value.trim()) {
        $("dsh-log-select").value = state.discoveredLogs[0].path;
        $("dsh-log-input").value = state.discoveredLogs[0].path;
      }
      if (showFeedback) {
        if (state.discoveredLogs.length > 0) {
          showToast(`扫描到 ${state.discoveredLogs.length} 个 DSH 日志，已自动选中最新一条`);
        } else {
          const roots = (res.searched_roots || []).join(", ") || "未检测到默认 dsh 目录";
          showToast(`未找到 .jsonl.zstd 日志（已查：${roots}）`);
        }
      }
    } catch (err) {
      if (showFeedback) showToast("扫描日志失败：" + err.message);
    }
  }

  // Init Hooks dialog
  $("btn-init-hooks").addEventListener("click", () => {
    if (!state.activeSession) return;
    $("hooks-project-input").value = state.activeSession.workspace_dir || "";
    $("hooks-fail-closed").checked = false;
    $("hooks-result").classList.add("hidden");
    state.lastHooksInit = null;
    $("hooks-dialog").showModal();
  });
  $("btn-hooks-close").addEventListener("click", () => $("hooks-dialog").close());
  $("hooks-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeSid) return;
    const projectDir = $("hooks-project-input").value.trim();
    try {
      const res = await api("POST", `/api/sessions/${state.activeSid}/init-dsh-hooks`, {
        project_dir: projectDir || undefined,
        fail_closed: $("hooks-fail-closed").checked,
      });
      state.lastHooksInit = res;
      $("hooks-files-meta").textContent = [
        `项目目录: ${res.project_dir}`,
        `hooks.json: ${res.hooks_json}`,
        `仅 Hook 片段: ${res.cordis_hooks_only_yml}`,
        `Python 解释器: ${res.python_executable}`,
      ].join("\n");
      $("hooks-prompt-pre").textContent = res.dsh_merge_prompt || "";
      $("hooks-yaml-pre").textContent = res.hooks_only_yaml || "";
      $("hooks-result").classList.remove("hidden");
      showToast("已生成 Hook 配置文件");
    } catch (err) {
      showToast("生成失败：" + err.message);
    }
  });
  $("btn-copy-hooks-prompt").addEventListener("click", () => {
    copyText(state.lastHooksInit?.dsh_merge_prompt || "", "给 dsh 的合并指令");
  });
  $("btn-copy-hooks-yaml").addEventListener("click", () => {
    copyText(state.lastHooksInit?.hooks_only_yaml || "", "Hook YAML 片段");
  });

  // Scan & Import dsh log
  $("btn-scan-logs").addEventListener("click", () => scanDshLogs(true));
  $("dsh-log-select").addEventListener("change", (e) => {
    if (e.target.value) {
      $("dsh-log-input").value = e.target.value;
    }
  });
  $("btn-import-log").addEventListener("click", async () => {
    if (!state.activeSid) return;
    const logPath = $("dsh-log-input").value.trim() || $("dsh-log-select").value.trim();
    try {
      const payload = logPath ? { path: logPath } : { auto_latest: true };
      const res = await api("POST", `/api/sessions/${state.activeSid}/import-dsh-log`, payload);
      if (res.path) $("dsh-log-input").value = res.path;
      showToast(res.unchanged ? "日志无新变更" : `已导入 ${res.imported_count} 条 DSH 日志事件`);
      await refreshActiveSession();
    } catch (err) {
      showToast("导入失败：" + err.message);
    }
  });

  // Tabs & Trace Filters
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.tab = btn.dataset.tab;
      document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === "panel-" + state.tab));
      if (state.tab === "trace" && !state.logsScanned) {
        scanDshLogs(false);
      }
    });
  });

  document.querySelectorAll(".chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.traceFilter = btn.dataset.filter;
      document.querySelectorAll(".chip").forEach((b) => b.classList.toggle("active", b === btn));
      renderTrace();
    });
  });

  refreshAll(false);
  state.pollTimer = setInterval(() => refreshAll(true), 2500);
})();
