(() => {
  "use strict";

  const state = {
    entityId: null,
    detail: null,
    entities: [],
    adminEventId: null,
    adminToken: localStorage.getItem("yqzt_admin_token") || "",
    hot: null,
    hotCollapsed: new Set(),
    hotAlerts: [],
    hotAlertStats: {},
    levelFilter: "",
    aiTasks: [],
    loadingTimer: null,
    loadingIndex: 0,
  };

  // /entity/{id} 与 /?entity={id} 以「档案独立页」模式打开：复用同一套详情面板，
  // 保留原有的全部按键与标签，同时避免在主页面加载档案造成阻塞。
  const FOCUS_ENTITY_ID = (() => {
    const match = location.pathname.match(/^\/entity\/(\d+)/);
    if (match) return Number(match[1]);
    const query = new URLSearchParams(location.search).get("entity");
    return query && /^\d+$/.test(query) ? Number(query) : 0;
  })();

  const LEVEL_LABEL = { red: "红·重大", orange: "橙·较大", yellow: "黄·关注", blue: "蓝·常规" };
  const LEVEL_SHORT = { red: "红色", orange: "橙色", yellow: "黄色", blue: "蓝色" };
  const CATEGORY_LABEL = { celebrity: "艺人 / 名人", sports: "体育明星", ip: "知名 IP", show: "节目 / 剧集" };
  const ALERT_STATUS_LABEL = {
    pending: "待收录",
    collecting: "收录中",
    archived: "已归档",
    collected: "已建档",
    failed: "收录失败",
    ignored: "已忽略",
  };
  const RED_FLAG_LABEL = {
    R1: "境内司法判决有罪",
    R2: "境内行政处罚",
    R3: "政治立场实锤 + 平台下架",
    R4: "辱华 / 歧视内容 + 官媒点名",
    R5: "官媒点名 + 行业抵制 + 平台下架",
    R6: "纪检监察通报严重违纪违法",
  };
  const STATUS_CLASS = {
    VERIFIED_AVAILABLE: "status-verified_available",
    RELATED_ONLY: "status-related",
    VERIFIED_NONE: "status-verified_none",
    VERIFIED_REMOVED: "status-verified_removed",
    UNVERIFIED: "status-unverified",
    PENDING: "status-pending",
  };

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
  }

  function truncate(text, max = 360) {
    const value = String(text || "");
    return value.length > max ? value.slice(0, max) + "…" : value;
  }

  function formatTime(value, dateOnly = false) {
    if (!value) return "—";
    const text = String(value);
    if (dateOnly || /^\d{4}-\d{2}-\d{2}$/.test(text)) return text.slice(0, 10);
    const date = new Date(text);
    if (Number.isNaN(date.getTime())) return text.slice(0, 16).replace("T", " ");
    const pad = (n) => String(n).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
  }

  function levelBadge(level, label) {
    const cls = ["red", "orange", "yellow", "blue"].includes(level) ? level : "none";
    return `<span class="level-badge level-${cls}">${esc(label || LEVEL_LABEL[level] || "未定级")}</span>`;
  }

  const FLOOR_LABELS = {
    nationalHeat: "全国性热度（保底 20）",
    seriousAllegation: "严重指控（保底 42）",
    officialAcademic: "官方学术认定（保底 42）",
    unclarifiedRumor: "未澄清谣言（保底 20）",
    officialAction: "官方处置（保底 42）",
    "policy:COOPERATION_TABLE": "政策核查表（合作风险）",
    "policy:ADMIN_OR_POLITICAL": "政策核查表（行政处罚/政治类）",
  };
  const SIGNAL_LABELS = {
    tax: "涉税指控", tax_confirmed: "税务已定案",
    prostitution: "涉嫖娼指控", prostitution_confirmed: "嫖娼已定案",
    drug: "涉毒", drug_confirmed: "涉毒已定案", drug_pending: "涉毒待查",
    political: "政治争议", political_confirmed: "政治立场实锤",
    academic: "学术违规", exam: "考试违规",
    business: "商业违规", professional: "职业违规", sports: "体育违规",
    moral: "道德失范", sexual: "性相关指控",
    conviction: "刑事定罪", conviction_overturned: "定罪被推翻",
    administrative_penalty: "行政处罚", discipline_inspection: "纪检监察",
    cleared: "澄清", dui: "酒驾", dishonesty: "失信",
  };

  function eventBadges(event) {
    const badges = [];
    if (event.eval_status === "pending_review") badges.push('<span class="badge badge-pending">待复核</span>');
    if (event.unrelated_flag) badges.push('<span class="badge badge-pending">与实体无关</span>');
    if (event.cleared) badges.push('<span class="badge badge-cleared">已澄清 / 胜诉</span>');
    if (event.tainted) badges.push('<span class="badge badge-tainted">高风险标记</span>');
    if (event.red_flag) {
      const prefix = event.level === "red" ? "红线" : "风险";
      badges.push(`<span class="badge badge-tainted">${prefix} ${esc(event.red_flag)} · ${esc(RED_FLAG_LABEL[event.red_flag] || "官方定性")}</span>`);
    }
    const ai = event.ai_status || "pending";
    if (ai === "ai") badges.push('<span class="badge badge-ai">AI 分析</span>');
    else if (ai === "pending_agent") badges.push('<span class="badge badge-pending">AI 待处理</span>');
    else if (ai === "rule_fallback") badges.push('<span class="badge badge-rule">规则兜底</span>');
    else if (ai === "skipped") badges.push('<span class="badge badge-neutral">未分析</span>');
    else badges.push('<span class="badge badge-neutral">待分析</span>');
    return badges.join("");
  }

  function safeHref(url) {
    const value = String(url || "").trim();
    return /^https?:\/\//i.test(value) ? value : "";
  }

  function riskProfileHTML(profile) {
    if (!profile) return "";
    const categories = profile.categories || [];
    const points = profile.mainRiskPoints || [];
    const conclusion = profile.officialConclusion || "";
    if (!categories.length && !points.length && !conclusion) return "";
    const caseStatus = profile.caseStatus || "";
    const statusClass = caseStatus === "已定案" ? "settled"
      : caseStatus === "已澄清" ? "cleared" : "watching";
    const meta = [];
    if (profile.statusDate) meta.push(`<span>状态日期 ${esc(profile.statusDate)}</span>`);
    if (caseStatus) meta.push(`<span class="risk-case risk-case-${statusClass}">${esc(caseStatus)}</span>`);
    if (profile.sourceOrg) meta.push(`<span>来源 ${esc(profile.sourceOrg)}</span>`);
    const href = safeHref(profile.sourceUrl);
    if (href) meta.push(`<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">查看来源链接</a>`);
    return `
        <div class="risk-profile">
          ${categories.length ? `<div class="risk-profile-row">
            <span class="risk-kicker">风险类别</span>
            <div class="risk-chips">${categories.map((item) =>
              `<span class="risk-chip risk-chip-${esc(item.level || "yellow")}">${esc(item.label)}</span>`
            ).join("")}</div>
          </div>` : ""}
          ${points.length ? `<div class="risk-profile-row">
            <span class="risk-kicker">主要风险点</span>
            <p class="risk-points">${points.map((item) => esc(item)).join("；")}</p>
          </div>` : ""}
          ${conclusion ? `<div class="risk-official">
            <span class="risk-kicker">官方结论 / 处理</span>
            <p class="risk-conclusion">${esc(conclusion)}</p>
            ${meta.length ? `<div class="risk-meta">${meta.join('<span class="risk-sep">·</span>')}</div>` : ""}
          </div>` : ""}
        </div>`;
  }


  function toast(message, type = "") {
    const el = $("#toast");
    el.textContent = message;
    el.className = "toast show" + (type ? " " + type : "");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => { el.className = "toast"; }, 4200);
  }

  let inputDialogResolve = null;

  function askText(options = {}) {
    const {
      title = "请输入",
      label = "",
      tip = "",
      value = "",
      placeholder = "",
      password = false,
      multiline = false,
      confirmText = "确定",
    } = options;
    const modal = $("#inputModal");
    const input = $("#inputField");
    const area = $("#inputArea");
    $("#inputTitle").textContent = title;
    $("#inputLabel").textContent = label || "内容";
    $("#inputTip").textContent = tip;
    $("#inputOkBtn").textContent = confirmText;
    input.type = password ? "password" : "text";
    if (multiline) {
      area.value = value;
      area.placeholder = placeholder;
      area.classList.remove("hidden");
      input.classList.add("hidden");
    } else {
      input.value = value;
      input.placeholder = placeholder;
      input.classList.remove("hidden");
      area.classList.add("hidden");
    }
    modal.classList.remove("hidden");
    modal.setAttribute("aria-hidden", "false");
    setTimeout(() => (multiline ? area : input).focus(), 0);
    return new Promise((resolve) => { inputDialogResolve = resolve; });
  }

  function closeInputDialog(value = null) {
    const modal = $("#inputModal");
    if (!modal || modal.classList.contains("hidden")) return;
    modal.classList.add("hidden");
    modal.setAttribute("aria-hidden", "true");
    const resolve = inputDialogResolve;
    inputDialogResolve = null;
    if (resolve) resolve(value);
  }

  function submitInputDialog() {
    const input = $("#inputField");
    const area = $("#inputArea");
    closeInputDialog(area.classList.contains("hidden") ? input.value : area.value);
  }

  async function api(path, options = {}, retried = false) {
    const headers = Object.assign({ "Content-Type": "application/json" }, options.headers || {});
    if (state.adminToken) headers["X-Admin-Token"] = state.adminToken;
    const response = await fetch(path, Object.assign({}, options, { headers }));
    const text = await response.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
    if (response.status === 401) {
      if (!retried) {
        const token = await askText({
          title: "管理员令牌",
          label: "请输入管理员令牌（ADMIN_TOKEN）",
          tip: "令牌配置在服务端 .env 的 ADMIN_TOKEN；保存后仅存于本机浏览器。",
          value: state.adminToken || "",
          placeholder: "ADMIN_TOKEN",
          password: true,
        });
        if (token) {
          state.adminToken = token.trim();
          localStorage.setItem("yqzt_admin_token", state.adminToken);
          return api(path, options, true);
        }
      }
      const authError = new Error("管理员令牌无效，请重新设置");
      authError.authRequired = true;
      throw authError;
    }
    if (!response.ok) {
      throw new Error(data.detail || `请求失败（HTTP ${response.status}）`);
    }
    return data;
  }

  function showLoading(title, messages) {
    state.loadingIndex = 0;
    $("#loadingTitle").textContent = title || "正在处理";
    $("#loadingText").textContent = messages[0] || "正在抓取公开信息…";
    $("#loading").classList.remove("hidden");
    clearInterval(state.loadingTimer);
    state.loadingTimer = setInterval(() => {
      state.loadingIndex = (state.loadingIndex + 1) % messages.length;
      $("#loadingText").textContent = messages[state.loadingIndex];
    }, 3200);
  }

  function hideLoading() {
    clearInterval(state.loadingTimer);
    $("#loading").classList.add("hidden");
  }

  // ------------------------------------------------------------------
  // dashboard / entities
  // ------------------------------------------------------------------
  async function loadDashboard() {
    try {
      const data = await api("/api/dashboard");
      const stats = data.stats || {};
      $("#statEntities").textContent = stats.entities ?? 0;
      $("#statEvents").textContent = stats.events ?? 0;
      $("#statRed").textContent = stats.red ?? 0;
      $("#statPending").textContent = stats.pending ?? 0;
      const ai = data.ai || {};
      const aiPill = $("#aiPill");
      if (ai.enabled && ai.mode === "trae_agent") {
        aiPill.textContent = "TRAE Agent · 队列模式";
      } else {
        aiPill.textContent = ai.enabled ? `AI 已配置 · ${ai.model || ""}` : "AI 未配置 · 规则兜底";
      }
      aiPill.className = "pill " + (ai.enabled ? "pill-ok" : "pill-warn");
      $("#aiTaskCount").textContent = stats.aiPending ?? 0;
      $("#rulePill").textContent = `规则 V${data.ruleVersion || "3.1.0"}`;
      renderSources(data.sources || []);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function renderSources(sources) {
    const root = $("#sourceList");
    if (!root) return;
    const order = ["baidu_hot", "toutiao_hot", "bilibili_hot", "so", "sogou", "bing", "bilibili_search", "weibo", "zhihu", "douyin", "xiaohongshu"];
    const sorted = [...sources].sort((a, b) => order.indexOf(a.key) - order.indexOf(b.key));
    root.innerHTML = sorted.map((item) => `
      <div class="source-row ${item.available ? "ok" : "off"}">
        <i class="source-dot"></i>
        <div>
          <strong>${esc(item.name)}</strong>
          <span class="source-note">${esc(item.note || (item.available ? "可实时抓取" : "预留 / 需授权"))}</span>
        </div>
      </div>
    `).join("");
  }

  async function loadEntities() {
    try {
      const data = await api("/api/entities");
      state.entities = data.items || [];
      renderEntityList();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function renderEntityList() {
    const root = $("#entityList");
    const keyword = ($("#entityFilter").value || "").trim();
    const items = state.entities.filter((e) => {
      if (keyword && !(e.name || "").includes(keyword)) return false;
      if (state.levelFilter && e.overall_level !== state.levelFilter) return false;
      return true;
    });
    if (!items.length) {
      const hint = keyword || state.levelFilter
        ? "没有符合筛选条件的档案。"
        : "暂无档案，先在左侧收录一个目标。";
      root.innerHTML = `<div class="list-empty">${hint}</div>`;
      return;
    }
    root.innerHTML = items.map((entity) => `
      <a class="entity-item" href="/entity/${entity.id}" target="_blank" rel="noopener"
         title="在新标签页打开完整档案">
        <span>
          <span class="name">${esc(entity.name)}</span>
          <span class="meta">${esc(CATEGORY_LABEL[entity.category] || entity.category || "名人")} · ${entity.event_count || 0} 个事件</span>
        </span>
        ${levelBadge(entity.overall_level)}
      </a>
    `).join("");
  }

  // ------------------------------------------------------------------
  // hot negative alerts
  // ------------------------------------------------------------------
  async function loadHotAlerts() {
    try {
      const data = await api("/api/hot/alerts?limit=6");
      state.hotAlerts = data.items || [];
      state.hotAlertStats = data.stats || {};
      renderHotAlerts();
    } catch (err) {
      // 首页提示不应阻断主流程
      console.warn("hot alerts load failed", err);
    }
  }

  function renderHotAlerts() {
    const banner = $("#hotAlertBanner");
    const items = (state.hotAlerts || []).filter((item) => item.status !== "ignored");
    if (!items.length) {
      banner.classList.add("hidden");
      return;
    }
    const stats = state.hotAlertStats || {};
    banner.classList.remove("hidden");
    $("#hotAlertTitle").textContent = `发现 ${items.length} 条名人 / IP 负面热搜`;
    $("#hotAlertMeta").textContent =
      `待收录 ${stats.pending || 0} · 收录中 ${stats.collecting || 0}`
      + ` · 已归档 ${stats.archived || 0} · 已建档 ${stats.collected || 0}`
      + (stats.failed ? ` · 失败 ${stats.failed}` : "");
    $("#hotAlertList").innerHTML = items.map((item) => {
      const level = ["red", "orange", "yellow", "blue"].includes(item.level) ? item.level : "yellow";
      const status = item.status || "pending";
      const statusCls = status === "archived" || status === "collected" ? "ok"
        : status === "collecting" ? "run"
        : status === "failed" ? "fail" : "";
      return `
        <div class="hot-alert-item level-${level}">
          <div class="hot-alert-main">
            <div class="hot-alert-line">
              <span class="level-badge level-${level}">${esc(LEVEL_SHORT[level] || "提示")}</span>
              <strong>${esc(item.entityName || "未知实体")}</strong>
              <span class="hot-alert-status ${statusCls}">${esc(ALERT_STATUS_LABEL[status] || status)}</span>
              <span class="hot-alert-source">${esc(item.source || "")} · ${formatTime(item.createdAt)}</span>
            </div>
            <p class="hot-alert-title-text">${esc(item.title || "")}</p>
            <div class="hot-alert-sub">
              收录 ${item.eventCount || 0} 个事件
              ${item.eventId ? ` · 已匹配：${esc(item.archivedEventTitle || `事件 #${item.eventId}`)}` : ""}
              ${item.error ? ` · <span class="hot-alert-error">${esc(item.error)}</span>` : ""}
            </div>
          </div>
          <div class="hot-alert-ops">
            ${item.entityId
              ? `<button class="btn btn-ghost" type="button" data-alert-open="${item.entityId}">查看档案</button>`
              : `<span class="hint">建档中</span>`}
            ${item.url ? `<a class="btn btn-ghost" href="${esc(item.url)}" target="_blank" rel="noopener">原文</a>` : ""}
          </div>
        </div>`;
    }).join("");
  }

  // ------------------------------------------------------------------
  // collect / detail
  // ------------------------------------------------------------------
  async function collect(form) {
    const name = $("#entityName").value.trim();
    if (!name) { toast("请先填写人物或 IP 名称", "error"); return; }
    const aliases = $("#entityAliases").value.split(/[,，、\s]+/).map((x) => x.trim()).filter(Boolean);
    showLoading("正在收录并检索", [
      "正在检索 360 / 百度 / 搜狗 / 必应公开网页与 B 站…",
      "正在过滤无关结果并聚合重复事件…",
      "正在调用 AI 抽取定级事实（未配置时使用规则兜底）…",
      "正在按 V3.0 规则计算等级并写入档案…",
    ]);
    try {
      const detail = await api("/api/entities/collect", {
        method: "POST",
        body: JSON.stringify({
          name,
          category: $("#entityCategory").value,
          market_scope: $("#marketScope").value,
          aliases,
        }),
      });
      hideLoading();
      state.entityId = detail.id;
      state.detail = detail;
      renderDetail(detail);
      await Promise.all([loadEntities(), loadDashboard()]);
      toast(`已收录「${detail.name}」：${detail.events.length} 个事件，当前等级 ${LEVEL_SHORT[detail.overall_level] || "蓝色"}`, "ok");
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (err) {
      hideLoading();
      toast(err.message, "error");
    }
  }

  async function collectFromHot(name, title, category, source) {
    showLoading(`正在从热搜收录「${name}」`, [
      "正在用热搜事件检索 360 / 百度等公开网页与 B 站…",
      "正在过滤无关结果并聚合重复事件…",
      "正在按 V3.0 规则计算等级并写入档案…",
    ]);
    try {
      const detail = await api("/api/entities/collect", {
        method: "POST",
        body: JSON.stringify({
          name,
          category: category || "celebrity",
          market_scope: $("#marketScope").value || "domestic",
          aliases: [],
          hot_title: title,
          hot_source: source || "热搜",
        }),
      });
      hideLoading();
      state.entityId = detail.id;
      state.detail = detail;
      renderDetail(detail);
      await Promise.all([loadEntities(), loadDashboard(), loadHotAlerts()]);
      const count = (detail.events || []).length;
      toast(
        count
          ? `已为「${detail.name}」生成舆情档案：${count} 个事件，当前等级 ${LEVEL_SHORT[detail.overall_level] || "蓝色"}`
          : `已为「${detail.name}」建档，但暂未检索到更多公开报道，热搜事件已保留`,
        count ? "ok" : "",
      );
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (err) {
      hideLoading();
      toast(`热搜收录失败：${err.message}`, "error");
    }
  }

  async function loadDetail(entityId) {
    try {
      const detail = await api(`/api/entities/${entityId}`);
      state.entityId = detail.id;
      state.detail = detail;
      renderDetail(detail);
      renderEntityList();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function openEntityArchive(entityId) {
    const id = Number(entityId);
    if (!id) return;
    await loadDetail(id);
    if (!state.detail || state.detail.id !== id) return;
    // 新收录的实体可能尚未出现在左侧列表，补一次列表刷新并高亮档案。
    if (!state.entities.some((item) => item.id === id)) {
      await loadEntities();
      renderEntityList();
    }
    const detail = $("#detail");
    if (detail) {
      detail.scrollIntoView({ behavior: "smooth", block: "start" });
      detail.classList.add("detail-flash");
      setTimeout(() => detail.classList.remove("detail-flash"), 1600);
    }
  }

  function renderDetail(detail) {
    const root = $("#detail");
    if (!detail) {
      root.innerHTML = `<div class="empty-state"><h2>档案不存在</h2></div>`;
      return;
    }
    const entityBadges = [];
    if (detail.eval_status === "pending_review") entityBadges.push('<span class="badge badge-pending">风险待复核</span>');
    if (detail.cleared) entityBadges.push('<span class="badge badge-cleared">已澄清</span>');
    if (detail.tainted) entityBadges.push('<span class="badge badge-tainted">劣迹</span>');
    if (detail.tainted) entityBadges.push(`<span class="badge badge-neutral" title="${esc(detail.tainted_basis || "")}">劣迹依据已留痕</span>`);

    const basisCount = (detail.events || []).reduce((sum, e) => sum + (e.level_basis || []).length, 0);
    const topEvent = (detail.events || []).find((e) => e.level === detail.overall_level) || {};
    const pendingBanner = detail.eval_status === "pending_review"
      ? `<div class="pending-banner">该档案的红色 / 橙色等级缺少可核实依据，已进入待复核队列。请在 7 个工作日内补充依据或降档；访客端显示“风险待复核”。</div>`
      : "";

    const platformHTML = (detail.platforms || []).map((p) => {
      const samples = (p.samples || []).slice(0, 2);
      const counts = p.status !== "UNVERIFIED"
        ? `<div class="platform-counts">检索 ${p.resultCount || 0} 条 · 标题命中 ${p.matchedCount || 0} 条</div>`
        : "";
      return `
      <div class="platform-card">
        <div class="platform-top">
          <span class="platform-name">${esc(p.name)}</span>
          <span class="status-dot ${STATUS_CLASS[p.status] || "status-unverified"}">${esc(p.statusLabel)}</span>
        </div>
        ${counts}
        <div class="platform-note">${esc(p.note || "尚未查询，点击“自动查询”获取平台在线情况。")}</div>
        ${samples.length
          ? `<div class="platform-samples">${samples.map((s) => `<span>${esc(s)}</span>`).join("")}</div>`
          : (p.status !== "UNVERIFIED"
            ? `<div class="platform-samples platform-samples-empty"><span>未检索到标题含该人物 / IP 名称的内容</span></div>`
            : "")}
        <div class="platform-actions">
          <a class="btn btn-ghost" href="${esc(p.url)}" target="_blank" rel="noopener">去平台查询</a>
          <button class="btn btn-ghost" type="button" data-action="probe-platform" data-platform="${esc(p.key)}" data-platform-name="${esc(p.name)}">自动查询</button>
          <button class="btn btn-ghost" type="button" data-action="platform" data-platform="${esc(p.key)}" data-platform-name="${esc(p.name)}">人工核验</button>
        </div>
      </div>`;
    }).join("");

    const eventsHTML = (detail.events || []).length
      ? `<div class="timeline">${detail.events.map(renderEventCard).join("")}</div>`
      : `<div class="panel" style="text-align:center;color:var(--muted);padding:34px 18px;">
          本轮未检索到明确负面舆情。可能原因：公开搜索结果有限、该目标确实无近期负面，或需要接入微博/知乎/抖音等授权数据源。<br />
          可点击右上角“更新收录”重试，或补充别名后重新收录。
        </div>`;

    const logsHTML = (detail.logs || []).length ? `
      <section class="section">
        <div class="section-head"><h3>等级变更历史</h3><span class="hint">升级 / 降级 / 回滚 / 补证均留痕</span></div>
        <div class="panel log-list">
          ${detail.logs.slice(0, 20).map((log) => `
            <div class="log-row">
              <span class="log-time">${formatTime(log.created_at)}</span>
              ${log.from_level ? levelBadge(log.from_level) : '<span class="badge badge-neutral">无</span>'}
              <span>→</span>
              ${log.to_level ? levelBadge(log.to_level) : '<span class="badge badge-neutral">无</span>'}
              <span class="log-reason">${esc(log.action)} · ${esc(log.reason || "")}</span>
            </div>
          `).join("")}
        </div>
      </section>` : "";

    const aiTasks = detail.aiTasks || [];
    const aiHTML = aiTasks.length ? `
      <section class="section">
        <div class="section-head"><h3>AI 调用记录</h3><span class="hint">每次 AI / 规则兜底分析均可追溯</span></div>
        <div class="panel">
          ${aiTasks.slice(0, 8).map((task) => `
            <div class="ai-task-row">
              <span>${esc(task.capability)} · ${esc(task.provider)} · ${esc(task.model || "")}</span>
              <span>${esc(task.status)} · ${task.latency_ms || 0}ms · ${formatTime(task.created_at)}</span>
            </div>
            ${task.error ? `<div class="ai-task-row" style="color:#b42318">${esc(task.error)}</div>` : ""}
          `).join("")}
        </div>
      </section>` : "";

    root.innerHTML = `
      <section class="entity-header">
        <div class="entity-head-top">
          <div>
            <div class="entity-title-row">
              <h2>${esc(detail.name)}</h2>
              ${levelBadge(detail.overall_level)}
            </div>
            <p class="entity-sub">
              ${esc(CATEGORY_LABEL[detail.category] || detail.category || "名人")} ·
              ${detail.market_scope === "global" ? "境内外" : "境内"} ·
              规则版本 ${esc(detail.ruleVersion || "3.1.0")} ·
              最近收录 ${formatTime(detail.last_collected_at)}
            </p>
            <div class="badge-row">${entityBadges.join("")}</div>
          </div>
          <div class="entity-actions">
            <button class="btn btn-primary" type="button" data-action="update">更新收录</button>
            <button class="btn btn-ghost" type="button" data-action="admin-entity">档案说明</button>
          </div>
        </div>
        <div class="metric-row">
          <div class="metric"><span>舆情事件</span><strong>${detail.events.length}</strong></div>
          <div class="metric"><span>最高等级</span><strong>${esc(LEVEL_SHORT[detail.overall_level] || "蓝色")}</strong></div>
          <div class="metric"><span>定级依据</span><strong>${basisCount}</strong></div>
          <div class="metric"><span>最近证据日期</span><strong>${esc(detail.evidence_at || "—")}</strong></div>
        </div>
        ${riskProfileHTML(detail.riskProfile)}
        ${pendingBanner}
      </section>

      <section class="section">
        <div class="section-head">
          <h3>平台在线情况</h3>
          <div class="section-actions">
            <span class="hint">自动查询结果仅代表“可检索到内容”，不直接等同于版权作品在架</span>
            <button class="btn btn-ghost" type="button" data-action="probe-all-platforms">自动核验全部</button>
          </div>
        </div>
        <div class="platform-grid">${platformHTML}</div>
      </section>

      <section class="section">
        <div class="section-head">
          <h3>舆情时间线</h3>
          <span class="hint">同一事件已聚合，主信源优先展示权威版本</span>
        </div>
        ${eventsHTML}
      </section>

      ${logsHTML}
      ${aiHTML}
    `;
  }

  function renderEventCard(event) {
    const docs = event.documents || [];
    const primary = docs[0] || {};
    const basis = event.level_basis || [];
    const tags = event.tags || [];
    const redFlag = event.red_flag ? `<span class="badge badge-tainted">${esc(RED_FLAG_LABEL[event.red_flag] || event.red_flag)}</span>` : "";
    const summary = event.summary || primary.snippet || "";
    const date = event.occurred_at || event.first_seen_at;
    const basisHTML = basis.length ? `
      <div class="basis-list">
        ${basis.map((item) => `
          <div class="basis-item">
            <div class="basis-main">
              <div class="basis-title">${esc(item.title)}</div>
              <div class="basis-meta">${esc(item.source || "来源待补")} · ${esc(item.date || "日期待补")} ${item.verified ? '<span class="verified">已校验</span>' : '<span>未校验</span>'}</div>
            </div>
            ${item.url ? `<a class="btn btn-ghost" href="${esc(item.url)}" target="_blank" rel="noopener">打开</a>` : ""}
          </div>
        `).join("")}
      </div>` : `<div class="basis-meta" style="margin-top:8px;color:#b42318">暂无定级依据；红色 / 橙色将进入待复核。</div>`;

    const docsHTML = docs.length ? `
      <details class="basis-box">
        <summary>全部信源（${docs.length}）</summary>
        <div class="doc-list">
          ${docs.map((doc) => `
            <div class="doc-item">
              <div class="basis-main">
                <div class="basis-title">${esc(doc.title)}</div>
                <div class="basis-meta">${esc(doc.source || "网页")} · ${formatTime(doc.published_at, true)} · 权威度 ${doc.authority || 40}</div>
              </div>
              ${doc.url ? `<a class="btn btn-ghost" href="${esc(doc.url)}" target="_blank" rel="noopener">跳转</a>` : ""}
            </div>
          `).join("")}
        </div>
      </details>` : "";

    const sb = event.score_breakdown || {};
    const sub = sb.subScores || {};
    const floors = (sb.floors || []).map((code) => FLOOR_LABELS[code] || code);
    const floorText = floors.length
      ? floors.join(" / ")
      : (sb.noNegativeFacts ? "未识别到负面事实，不适用保底" : "无");
    const policySignals = (sb.policySignals || []).map((code) => SIGNAL_LABELS[code] || code);
    const policyText = sb.policyOrigin
      ? `政策判定：${sb.policyOrigin}${policySignals.length ? `（命中：${policySignals.join(" / ")}）` : ""}`
      : "";
    const scoreHTML = event.level_score == null ? "" : `
      <details class="basis-box">
        <summary>评分明细（内部） · 总分 ${event.level_score}</summary>
        <div class="score-grid">
          <div class="score-cell"><span>A 事件性质</span><strong>${sub.A ?? "—"}</strong></div>
          <div class="score-cell"><span>B 处置后果</span><strong>${sub.B ?? "—"}</strong></div>
          <div class="score-cell"><span>C 传播影响</span><strong>${sub.C ?? "—"}</strong></div>
          <div class="score-cell"><span>D 角色修正</span><strong>${sub.D ?? "—"}</strong></div>
          <div class="score-cell"><span>修正项</span><strong>${sub.modifier ?? "—"}</strong></div>
          <div class="score-cell"><span>保底后</span><strong>${sb.finalScore ?? event.level_score}</strong></div>
        </div>
        <div style="margin-top:8px">保底项：${esc(floorText)}；原始分 ${sb.rawTotal ?? "—"}${policyText ? `；${esc(policyText)}` : ""}。</div>
        ${factList(event.facts)}
      </details>`;

    return `
      <article class="event-card level-${esc(event.level || "none")}">
        <div class="event-head">
          <div style="min-width:0">
            <h3 class="event-title">
              ${primary.url ? `<a href="${esc(primary.url)}" target="_blank" rel="noopener">${esc(event.title)}</a>` : esc(event.title)}
            </h3>
            <div class="event-meta">
              <span>${formatTime(date, true)}</span>
              ${levelBadge(event.level)}
              ${eventBadges(event)}
              ${redFlag}
              <span>${docs.length || event.source_count || 0} 个信源</span>
            </div>
          </div>
          <div class="event-actions">
            <button class="btn btn-ghost" type="button" data-action="reanalyze" data-event-id="${event.id}">重新分析</button>
            <button class="btn btn-ghost" type="button" data-action="admin" data-event-id="${event.id}">人工校正</button>
            <button class="btn btn-ghost" type="button" data-action="clear" data-event-id="${event.id}">标记澄清</button>
          </div>
        </div>
        ${summary ? `<p class="event-summary">${esc(truncate(summary))}</p>` : ""}
        ${tags.length ? `<div class="tag-row">${tags.map((tag) => `<span class="tag accent">${esc(tag)}</span>`).join("")}</div>` : ""}
        <details class="basis-box" ${["red", "orange"].includes(event.level) ? "open" : ""}>
          <summary>定级依据（${basis.length}）</summary>
          ${basisHTML}
        </details>
        ${docsHTML}
        ${scoreHTML}
      </article>
    `;
  }

  function factList(facts) {
    if (!facts) return "";
    const groups = [];
    ["A", "B", "C", "D"].forEach((key) => {
      (facts[key] || []).forEach((fact) => {
        groups.push(`<li><strong>${esc(fact.code)}</strong> ${esc(fact.desc || "")} · ${esc(fact.score)} 分</li>`);
      });
    });
    (facts.modifiers || []).forEach((fact) => {
      groups.push(`<li><strong>${esc(fact.code)}</strong> ${esc(fact.desc || "修正项")} · ${esc(fact.score)} 分</li>`);
    });
    return groups.length ? `<ul class="fact-list">${groups.join("")}</ul>` : "";
  }

  // ------------------------------------------------------------------
  // admin
  // ------------------------------------------------------------------
  function openAdmin(eventId, focusClear = false) {
    const event = (state.detail?.events || []).find((e) => e.id === Number(eventId));
    if (!event) return;
    state.adminEventId = event.id;
    $("#adminEventTitle").textContent = event.title || "事件";
    $("#adminLevel").value = event.level || "blue";
    $("#adminReason").value = "";
    $("#basisTitle").value = "";
    $("#basisSource").value = "";
    $("#basisUrl").value = "";
    $("#basisDate").value = event.evidence_at || "";
    $("#taintedBasis").value = event.tainted_basis || "";
    $("#clearTitle").value = "";
    $("#clearSource").value = "";
    $("#clearUrl").value = "";
    $("#clearDate").value = new Date().toISOString().slice(0, 10);
    $("#doubleReviewed").checked = false;
    $("#unrelatedReason").value = "";
    $("#adminModal").classList.remove("hidden");
    if (focusClear) {
      setTimeout(() => $("#clearType").scrollIntoView({ behavior: "smooth", block: "center" }), 80);
    }
  }

  function closeAdmin() {
    $("#adminModal").classList.add("hidden");
    state.adminEventId = null;
  }

  function basisPayload() {
    return {
      type: $("#basisType").value,
      title: $("#basisTitle").value.trim(),
      source: $("#basisSource").value.trim(),
      url: $("#basisUrl").value.trim(),
      date: $("#basisDate").value,
    };
  }

  async function submitOverride() {
    const id = state.adminEventId;
    if (!id) return;
    const level = $("#adminLevel").value;
    const reason = $("#adminReason").value.trim();
    const basis = basisPayload();
    if (!reason) { toast("请填写人工校正理由", "error"); return; }
    if (["red", "orange"].includes(level) && !basis.title) { toast("红色 / 橙色必须填写定级依据标题", "error"); return; }
    showLoading("正在保存人工校正", ["正在校验依据…", "正在重算实体等级…"]);
    try {
      const detail = await api(`/api/admin/events/${id}/level/override`, {
        method: "POST",
        body: JSON.stringify({ level, reason, basis: basis.title ? basis : null, operator: "admin" }),
      });
      hideLoading();
      closeAdmin();
      state.detail = detail;
      renderDetail(detail);
      await Promise.all([loadEntities(), loadDashboard()]);
      toast("等级覆盖已保存并写入变更日志", "ok");
    } catch (err) {
      hideLoading();
      toast(err.message, "error");
    }
  }

  async function submitBasisOnly() {
    const id = state.adminEventId;
    if (!id) return;
    const basis = basisPayload();
    if (!basis.title || (!basis.source && !basis.url)) { toast("依据必须包含标题与来源 / 链接", "error"); return; }
    showLoading("正在补充依据", ["正在校验来源与日期…"]);
    try {
      const detail = await api(`/api/admin/events/${id}/basis`, {
        method: "POST",
        body: JSON.stringify({ basis, reason: "管理员补充依据", operator: "admin" }),
      });
      hideLoading();
      closeAdmin();
      state.detail = detail;
      renderDetail(detail);
      toast("依据已补充", "ok");
    } catch (err) {
      hideLoading();
      toast(err.message, "error");
    }
  }

  async function submitTainted(tainted) {
    const id = state.adminEventId;
    if (!id) return;
    const basis = $("#taintedBasis").value.trim();
    if (tainted && !basis) { toast("标记劣迹必须填写依据", "error"); return; }
    try {
      const detail = await api(`/api/admin/events/${id}/tainted`, {
        method: "POST",
        body: JSON.stringify({ tainted, basis, reason: tainted ? "管理员标记劣迹" : "管理员撤销劣迹", operator: "admin" }),
      });
      state.detail = detail;
      renderDetail(detail);
      await loadEntities();
      toast(tainted ? "已标记高风险" : "已撤销高风险标记", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function submitCleared() {
    const id = state.adminEventId;
    if (!id) return;
    const title = $("#clearTitle").value.trim();
    const source = $("#clearSource").value.trim();
    if (!title || !source) { toast("请填写硬证据标题与来源", "error"); return; }
    showLoading("正在执行硬证据降级", ["正在校验硬证据类型…", "正在重算等级并进入观察期…"]);
    try {
      const detail = await api(`/api/admin/events/${id}/cleared`, {
        method: "POST",
        body: JSON.stringify({
          evidence_type: $("#clearType").value,
          title,
          source,
          url: $("#clearUrl").value.trim(),
          date: $("#clearDate").value,
          double_reviewed: $("#doubleReviewed").checked,
          operator: "admin",
        }),
      });
      hideLoading();
      closeAdmin();
      state.detail = detail;
      renderDetail(detail);
      await Promise.all([loadEntities(), loadDashboard()]);
      toast("已标记澄清并完成降级评估", "ok");
    } catch (err) {
      hideLoading();
      toast(err.message, "error");
    }
  }

  async function probeAllPlatforms() {
    if (!state.entityId) return;
    showLoading("正在查询六个平台", [
      "央视网 / 腾讯视频 / 爱奇艺…",
      "优酷 / 芒果TV / B站…",
      "正在写入在线状态与示例内容…",
    ]);
    try {
      const data = await api(`/api/entities/${state.entityId}/platforms/probe`, { method: "POST" });
      if (state.detail) state.detail.platforms = data.items;
      renderDetail(state.detail);
      toast("六个平台在线情况已更新", "ok");
    } catch (err) {
      toast(`平台查询失败：${err.message}`, "error");
    } finally {
      hideLoading();
    }
  }

  async function probePlatform(platformKey, platformName) {
    if (!state.entityId) return;
    showLoading(`正在查询${platformName}`, ["正在请求平台搜索…", "正在解析结果与标题命中…"]);
    try {
      const data = await api(`/api/entities/${state.entityId}/platforms/${platformKey}/probe`, { method: "POST" });
      if (state.detail) state.detail.platforms = data.items;
      renderDetail(state.detail);
      toast(`${platformName}在线情况已更新`, "ok");
    } catch (err) {
      toast(`${platformName}查询失败：${err.message}`, "error");
    } finally {
      hideLoading();
    }
  }

  async function verifyPlatform(platformKey, platformName) {
    if (!state.entityId) return;
    const status = await askText({
      title: `核验「${platformName}」在线状态`,
      label: "请输入状态代码",
      tip: "VERIFIED_AVAILABLE=已核验有在架内容；VERIFIED_NONE=已核验未检索到；VERIFIED_REMOVED=已核验已下架；PENDING=待核验",
      value: "VERIFIED_NONE",
      placeholder: "VERIFIED_NONE",
    });
    if (!status) return;
    const normalized = status.trim().toUpperCase();
    let evidence = "";
    let note = "";
    if (normalized.startsWith("VERIFIED_")) {
      evidence = await askText({
        title: `核验「${platformName}」`,
        label: "请输入核验证据链接（平台页面 URL）",
        placeholder: "https://",
      }) || "";
      if (!evidence) { toast("已核验状态必须提供证据链接", "error"); return; }
      note = await askText({
        title: `核验「${platformName}」`,
        label: "备注（可选）",
        value: `人工核验于 ${new Date().toISOString().slice(0, 10)}`,
      }) || "";
    }
    try {
      const detail = await api(`/api/admin/entities/${state.entityId}/platforms/${platformKey}`, {
        method: "POST",
        body: JSON.stringify({ status: normalized, note, evidence_url: evidence, operator: "admin" }),
      });
      state.detail = detail;
      renderDetail(detail);
      toast("平台状态已更新", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ------------------------------------------------------------------
  // hot / review
  // ------------------------------------------------------------------
  async function openHot() {
    const drawer = $("#hotDrawer");
    drawer.classList.remove("hidden");
    drawer.setAttribute("aria-hidden", "false");
    $("#hotList").innerHTML = `<div class="list-empty">正在读取各平台热搜…</div>`;
    try {
      const latest = await api("/api/hot/latest?limit=500");
      if (latest.items && latest.items.length) {
        state.hot = latest;
        renderHot(latest);
      } else {
        await scanHot();
      }
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function closeHot() {
    const drawer = $("#hotDrawer");
    drawer.classList.add("hidden");
    drawer.setAttribute("aria-hidden", "true");
  }

  async function scanHot() {
    const btn = $("#scanHotBtn");
    btn.disabled = true;
    btn.textContent = "扫描中…";
    $("#hotList").innerHTML = `<div class="list-empty">正在抓取微博、百度、头条、B站、知乎、抖音等热搜…</div>`;
    try {
      const data = await api("/api/hot/scan", {
        method: "POST",
        body: JSON.stringify({ ai_recognize: $("#aiRecognize").checked }),
      });
      state.hot = data;
      renderHot(data);
      await loadHotAlerts();
      toast(`已抓取 ${data.items.length} 条热搜`, "ok");
      loadDashboard();
    } catch (err) {
      $("#hotList").innerHTML = `<div class="list-empty">抓取失败：${esc(err.message)}</div>`;
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "重新扫描";
    }
  }

  function renderHot(data) {
    $("#hotMeta").textContent = data.fetchedAt
      ? `最近抓取 ${formatTime(data.fetchedAt)} · 共 ${(data.items || []).length} 条`
      : "微博 / 百度 / 今日头条 / B站 / 知乎 / 抖音热搜";
    const errors = data.errors || [];
    $("#hotErrors").innerHTML = errors.map((item) => `
      <div class="hot-error">${esc(item.source || item.engine || "数据源")}：${esc(item.error)}</div>
    `).join("");
    const recognition = data.recognition || {};
    const recItems = recognition.items || [];
    $("#hotRecognition").innerHTML = recItems.length
      ? `<span class="tag">识别到 ${recItems.length} 个候选实体</span>` +
        recItems.slice(0, 20).map((item) => `<button type="button" class="tag tag-btn" data-hot-jump="${esc(item.title)}" title="跳转到对应热搜条目">${esc(item.entity)}</button>`).join("")
      : (recognition.status === "not_configured"
        ? `<span class="tag">AI 未配置：可直接用热搜标题作为检索词，或勾选 AI 识别（需配置）</span>`
        : "");

    const groups = {};
    (data.items || []).forEach((item) => {
      const key = item.source || item.source_key || "热搜";
      (groups[key] = groups[key] || []).push(item);
    });
    const root = $("#hotList");
    if (!Object.keys(groups).length) {
      root.innerHTML = `<div class="list-empty">当前没有热搜数据。</div>`;
      return;
    }
    root.innerHTML = Object.entries(groups).map(([source, items]) => {
      const collapsed = state.hotCollapsed.has(source);
      return `
      <div class="hot-source-block ${collapsed ? "collapsed" : ""}" data-hot-group="${esc(source)}">
        <button class="hot-source-toggle" type="button"
          data-toggle-hot-source="${esc(source)}"
          aria-expanded="${collapsed ? "false" : "true"}">
          <span class="hot-source-name">${esc(source)}</span>
          <span class="hot-source-count">${items.length} 条</span>
          <span class="hot-source-arrow" aria-hidden="true">▾</span>
        </button>
        <div class="hot-source-body">
          ${items.map((item) => {
          const recognized = recItems.find((r) => r.title && r.title === item.title);
          return `
            <div class="hot-row" data-hot-row-title="${esc(item.title)}">
              <span class="hot-rank">${esc(item.rank || "·")}</span>
              <span class="hot-title">
                ${esc(item.title)}
                <small>${item.hot_score ? "热度 " + esc(item.hot_score) : ""}${recognized ? " · 候选实体：" + esc(recognized.entity) : ""}</small>
              </span>
              <button class="btn btn-ghost" type="button"
                data-hot-title="${esc(item.title)}"
                data-hot-entity="${esc(recognized ? recognized.entity : "")}"
                data-hot-category="${esc(recognized ? recognized.category : "celebrity")}"
                data-hot-source="${esc(source)}">以此收录</button>
            </div>`;
        }).join("")}
        </div>
      </div>`;
    }).join("");
  }

  function setAllHotGroups(collapsed) {
    $$("#hotList .hot-source-block").forEach((block) => {
      const source = block.dataset.hotGroup || "";
      const toggle = block.querySelector(".hot-source-toggle");
      block.classList.toggle("collapsed", collapsed);
      if (toggle) toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
      if (collapsed) state.hotCollapsed.add(source);
      else state.hotCollapsed.delete(source);
    });
  }

  function jumpToHotRow(rowTitle) {
    if (!rowTitle) return;
    const row = $$("#hotList .hot-row").find(
      (item) => item.dataset.hotRowTitle === rowTitle,
    );
    if (!row) return;
    const block = row.closest(".hot-source-block");
    if (block && block.classList.contains("collapsed")) {
      block.classList.remove("collapsed");
      const groupToggle = block.querySelector(".hot-source-toggle");
      if (groupToggle) groupToggle.setAttribute("aria-expanded", "true");
      state.hotCollapsed.delete(block.dataset.hotGroup || "");
    }
    row.scrollIntoView({ behavior: "smooth", block: "center" });
    row.classList.add("hot-row-flash");
    setTimeout(() => row.classList.remove("hot-row-flash"), 1800);
  }

  async function openReview() {
    $("#reviewDrawer").classList.remove("hidden");
    $("#reviewList").innerHTML = `<div class="list-empty">加载中…</div>`;
    try {
      const data = await api("/api/admin/review-queue");
      const items = data.items || [];
      $("#reviewList").innerHTML = items.length ? items.map((item) => `
        <div class="review-item">
          <div class="review-title">${esc(item.entity_name)} · ${esc(item.title)}</div>
          <div class="review-meta">${levelBadge(item.level)} · 依据 ${(item.level_basis || []).length} 条 · 更新 ${formatTime(item.updated_at)}</div>
          <div class="event-actions">
            <button class="btn btn-ghost" type="button" data-review-entity="${item.entity_id}">定位档案</button>
          </div>
        </div>
      `).join("") : `<div class="list-empty">当前没有待复核事件。</div>`;
    } catch (err) {
      $("#reviewList").innerHTML = `<div class="list-empty">加载失败：${esc(err.message)}</div>`;
    }
  }

  function closeReview() { $("#reviewDrawer").classList.add("hidden"); }

  // ------------------------------------------------------------------
  // TRAE Agent 任务队列
  // ------------------------------------------------------------------
  function taskPrompt(task) {
    const meta = task.request_meta || {};
    if (meta.system && meta.user) return `${meta.system}\n\n${meta.user}`;
    return JSON.stringify(meta, null, 2);
  }

  function openAiTasks() {
    const drawer = $("#aiTaskDrawer");
    drawer.classList.remove("hidden");
    drawer.setAttribute("aria-hidden", "false");
    loadAiTasks();
  }

  function closeAiTasks() {
    const drawer = $("#aiTaskDrawer");
    drawer.classList.add("hidden");
    drawer.setAttribute("aria-hidden", "true");
  }

  function aiDraftKey(taskId) {
    return `yqzt.aiDraft.${taskId}`;
  }

  function loadAiDraft(taskId) {
    try {
      return localStorage.getItem(aiDraftKey(taskId)) || "";
    } catch (err) {
      return "";
    }
  }

  function saveAiDraft(taskId, value) {
    try {
      if (value.trim()) localStorage.setItem(aiDraftKey(taskId), value);
      else localStorage.removeItem(aiDraftKey(taskId));
    } catch (err) {
      // 本地草稿不可用时不影响正常提交。
    }
  }

  function clearAiDraft(taskId) {
    try {
      localStorage.removeItem(aiDraftKey(taskId));
    } catch (err) {
      // ignore
    }
  }

  async function loadAiTasks() {
    const root = $("#aiTaskList");
    root.innerHTML = `<div class="list-empty">加载中…</div>`;
    try {
      const data = await api("/api/ai/tasks?status=pending_agent&limit=50");
      state.aiTasks = (data.tasks || []).slice().sort((a, b) => a.id - b.id);
      $("#aiTaskCount").textContent = state.aiTasks.length;
      const eventTotal = state.aiTasks.reduce((sum, task) => sum + (task.event_count || 1), 0);
      $("#aiTaskHint").textContent = state.aiTasks.length
        ? `共 ${state.aiTasks.length} 项待处理（${eventTotal} 条事件）；按提交顺序处理，同一实体的剩余事件排到队尾`
        : "队列已清空";
      if (!state.aiTasks.length) {
        $("#aiAllTasksPanel").classList.add("hidden");
        root.innerHTML = `<div class="list-empty">当前没有待处理任务。</div>`;
        return;
      }
      root.innerHTML = state.aiTasks.map((task) => {
        const draft = loadAiDraft(task.id);
        return `
        <article class="ai-task-card" data-task-id="${task.id}">
          <div class="ai-task-head">
            <div>
              <strong>${esc(task.entity_name || "")} · ${esc(task.event_title || "")}</strong>
              ${task.merged ? `<span class="badge badge-pending">合并 ${task.event_count} 条事件</span>` : ""}
              ${task.remaining_events > 0 ? `<span class="badge badge-pending">还有下一批（剩余 ${task.remaining_events} 条）</span>` : ""}
              <div class="muted">任务 #${task.id} · ${esc(task.provider || "TRAE Agent")} · ${formatTime(task.created_at)}</div>
            </div>
            <span class="badge badge-pending">待处理</span>
          </div>
          <div class="event-actions">
            <button class="btn btn-ghost" type="button" data-ai-copy="${task.id}">复制任务</button>
            <button class="btn btn-primary" type="button" data-ai-open="${task.id}">${draft ? "继续处理" : "处理"}</button>
          </div>
          <div class="ai-task-editor ${draft ? "" : "hidden"}" data-ai-editor="${task.id}">
            <label>第 1 步：复制任务，粘贴到 TRAE 客户端</label>
            <textarea readonly data-ai-prompt="${task.id}">${esc(taskPrompt(task))}</textarea>
            <label>第 2 步：把 TRAE 返回的 JSON 粘贴到这里</label>
            <textarea data-ai-output="${task.id}" placeholder='单事件：{"facts":[{"code":"A2","desc":"...","score":22,"evidence":["b1"]}],"flags":[]}
合并任务：{"716":{"facts":[...],"flags":[]},"717":{...}}'>${esc(draft)}</textarea>
            <div class="ai-task-tip muted">合并任务必须返回以事件ID为键的 JSON 对象，禁止 events 数组；结果草稿会自动保存在本机。</div>
            <div class="event-actions">
              <button class="btn btn-primary" type="button" data-ai-submit="${task.id}">提交结果</button>
              <button class="btn btn-ghost" type="button" data-ai-paste="${task.id}">从剪贴板粘贴</button>
              <button class="btn btn-ghost" type="button" data-ai-clear="${task.id}">清空</button>
              <button class="btn btn-ghost" type="button" data-ai-skip="${task.id}">跳过</button>
            </div>
          </div>
        </article>
      `;
      }).join("");
    } catch (err) {
      if (err.authRequired) {
        $("#aiTaskHint").textContent = "需要管理员令牌才能读取队列";
        root.innerHTML = `<div class="ai-task-auth">
          <p>读取队列需要管理员令牌。</p>
          <p class="muted">令牌配置在服务端 .env 的 ADMIN_TOKEN。</p>
          <button class="btn btn-primary" type="button" data-ai-auth>输入令牌并加载</button>
        </div>`;
        return;
      }
      root.innerHTML = `<div class="list-empty">加载失败：${esc(err.message)}</div>`;
    }
  }

  async function setAdminToken() {
    const token = await askText({
      title: "设置管理员令牌",
      label: "管理员令牌（ADMIN_TOKEN）",
      tip: "用于读取 AI 任务队列和执行人工校正；仅保存在本机浏览器。",
      value: state.adminToken || "",
      placeholder: "ADMIN_TOKEN",
      password: true,
    });
    if (token === null) return;
    state.adminToken = token.trim();
    if (state.adminToken) localStorage.setItem("yqzt_admin_token", state.adminToken);
    else localStorage.removeItem("yqzt_admin_token");
    toast(state.adminToken ? "令牌已保存" : "令牌已清除", "ok");
    loadAiTasks();
  }

  async function copyAiTask(task) {
    try {
      await navigator.clipboard.writeText(taskPrompt(task));
      toast("任务已复制，可直接粘贴到 TRAE 客户端", "ok");
    } catch (err) {
      toast("复制失败，请手动选择文本复制", "error");
    }
  }

  async function fetchAllTasksBundle() {
    // 后端合并多个实体的待处理任务并给出总指令与上限信息。
    return api("/api/ai/tasks/all-prompt");
  }

  async function copyAllAiTasks() {
    if (!state.aiTasks.length) {
      toast("当前没有待处理任务", "error");
      return;
    }
    const bundle = await openAllTasksPanel();
    if (!bundle) return;
    try {
      await navigator.clipboard.writeText(bundle.prompt || "");
      const extraParts = [];
      if (bundle.remaining_tasks) extraParts.push(`${bundle.remaining_tasks} 项任务`);
      if (bundle.remaining_events) extraParts.push(`${bundle.remaining_events} 条事件`);
      const extra = extraParts.length ? `；另有 ${extraParts.join(" / ")}将在下一批处理` : "";
      toast(
        `已复制总指令：${bundle.task_count} 项任务 / ${bundle.event_count} 条事件${extra}`,
        "ok",
      );
    } catch (err) {
      toast("复制失败，请在面板中手动复制第 1 步内容", "error");
    }
  }

  // ------------------------------------------------------------------
  // 处理全部任务：一次回填全部待处理任务
  // ------------------------------------------------------------------
  function allTasksDraftKey() {
    return "yqzt.aiAllTasksDraft";
  }

  function loadAllTasksDraft() {
    try {
      return JSON.parse(localStorage.getItem(allTasksDraftKey()) || "null") || {};
    } catch (err) {
      return {};
    }
  }

  function saveAllTasksDraft(output) {
    const bundle = state.allTasksBundle || {};
    try {
      localStorage.setItem(allTasksDraftKey(), JSON.stringify({
        event_ids: bundle.event_ids || [],
        output: output || "",
      }));
    } catch (err) {
      // 本地草稿不可用时不影响正常提交。
    }
  }

  function clearAllTasksDraft() {
    try {
      localStorage.removeItem(allTasksDraftKey());
    } catch (err) {
      // ignore
    }
  }

  async function openAllTasksPanel() {
    if (!state.aiTasks.length) {
      toast("当前没有待处理任务", "error");
      return null;
    }
    // 先展开面板再生成，避免点击后等待接口造成“没反应”的错觉。
    const panel = $("#aiAllTasksPanel");
    panel.classList.remove("hidden");
    $("#allTasksPrompt").value = "";
    $("#aiAllTasksMeta").textContent = "正在合并队列任务…";
    $("#allTasksInfo").textContent = "正在生成总指令，请稍候…";
    panel.scrollIntoView({ behavior: "smooth", block: "start" });
    let bundle;
    try {
      bundle = await fetchAllTasksBundle();
    } catch (err) {
      $("#aiAllTasksMeta").textContent = "生成失败";
      $("#allTasksInfo").textContent = err.authRequired
        ? "需要管理员令牌才能读取队列，请先点击“设置令牌”。"
        : `生成总指令失败：${err.message}`;
      toast(err.authRequired ? "需要管理员令牌才能读取队列" : `生成总指令失败：${err.message}`, "error");
      return null;
    }
    state.allTasksBundle = bundle;
    $("#allTasksPrompt").value = bundle.prompt || "";
    const caps = `单次上限 ${bundle.max_events} 条事件 / ${bundle.max_tasks} 项任务`;
    $("#aiAllTasksMeta").textContent =
      `本次合并 ${bundle.task_count} 项任务 / ${bundle.event_count} 条事件` +
      (bundle.entity_names && bundle.entity_names.length ? `，涉及实体：${bundle.entity_names.join("、")}` : "");
    $("#allTasksInfo").textContent = (bundle.remaining_tasks || bundle.remaining_events)
      ? `本批 ${bundle.event_count} 条事件（${caps}）` +
        (bundle.remaining_tasks ? `；剩余 ${bundle.remaining_tasks} 项任务` : "") +
        (bundle.remaining_events ? `；剩余 ${bundle.remaining_events} 条事件` : "") +
        "，将在本轮回填后进入下一批。"
      : `已包含全部待处理任务（${caps}）。`;
    const draft = loadAllTasksDraft();
    $("#allTasksOutput").value =
      draft.output && (draft.event_ids || []).join(",") === (bundle.event_ids || []).join(",")
        ? draft.output
        : "";
    return bundle;
  }

  function closeAllTasksPanel() {
    $("#aiAllTasksPanel").classList.add("hidden");
  }

  async function copyAllPrompt() {
    const text = $("#allTasksPrompt").value;
    if (!text) {
      toast("请先生成总任务指令", "error");
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      toast("总指令已复制，可直接粘贴到 TRAE 客户端", "ok");
    } catch (err) {
      toast("复制失败，请手动选择文本复制", "error");
    }
  }

  async function pasteAllTasksOutput() {
    try {
      const text = await navigator.clipboard.readText();
      if (!text.trim()) {
        toast("剪贴板为空", "error");
        return;
      }
      $("#allTasksOutput").value = text;
      saveAllTasksDraft(text);
      toast("已从剪贴板粘贴结果", "ok");
    } catch (err) {
      toast("浏览器未授权读取剪贴板，请手动粘贴到结果框", "error");
    }
  }

  async function submitAllTasks() {
    const bundle = state.allTasksBundle;
    if (!bundle || !bundle.event_ids || !bundle.event_ids.length) {
      toast("请先打开并复制总任务指令", "error");
      return;
    }
    const output = $("#allTasksOutput").value;
    if (!output.trim()) {
      toast("请先粘贴 TRAE 返回的 JSON", "error");
      return;
    }
    if (!output.includes("{")) {
      toast("未检测到 JSON 对象，请检查粘贴内容", "error");
      return;
    }
    if (output.includes("你是一名严谨的名人舆情定级事实抽取器") || output.trimStart().startsWith("实体：")) {
      toast("请粘贴 TRAE 返回的 JSON 结果，不要粘贴第 1 步的任务提示词", "error");
      return;
    }
    showLoading("正在回填全部任务", ["正在校验事件覆盖…", "正在写回事件结果…", "正在重算实体等级…"]);
    try {
      const result = await api("/api/ai/tasks/submit-batch", {
        method: "POST",
        body: JSON.stringify({
          output,
          event_ids: bundle.event_ids,
        }),
      });
      hideLoading();
      clearAllTasksDraft();
      $("#allTasksOutput").value = "";
      closeAllTasksPanel();
      await Promise.all([loadAiTasks(), loadEntities(), loadDashboard()]);
      if (state.entityId) await loadDetail(state.entityId);
      const applied = (result.applied_event_ids || []).length;
      let message = `已回填 ${applied} 条事件（${result.entity_count || 0} 个实体）`;
      if (result.remaining_events > 0) {
        message += `；剩余 ${result.remaining_events} 条事件，可再次“处理全部任务”`;
      } else {
        message += "，队列已清空";
      }
      toast(message, "ok");
    } catch (err) {
      hideLoading();
      toast(`批量回填失败：${err.message}`, "error");
    }
  }

  function clearAllTasksOutput() {
    $("#allTasksOutput").value = "";
    clearAllTasksDraft();
    toast("已清空结果", "ok");
  }

  async function submitUnrelated() {
    const id = state.adminEventId;
    if (!id) return;
    if (!window.confirm("确认标记“该舆情与实体无关”？该事件将进入后台待复核队列，由管理员判定删除或归档。")) return;
    const reason = $("#unrelatedReason").value.trim();
    try {
      const detail = await api(`/api/admin/events/${id}/unrelated`, {
        method: "POST",
        body: JSON.stringify({ reason, operator: "admin" }),
      });
      closeAdmin();
      state.detail = detail;
      renderDetail(detail);
      await loadEntities();
      toast("已标记为与实体无关，事件进入后台待复核队列", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function openNextAiTask() {
    const task = state.aiTasks[0];
    if (!task) {
      toast("队列已清空", "ok");
      return;
    }
    const editor = document.querySelector(`[data-ai-editor="${task.id}"]`);
    if (!editor) return;
    editor.classList.remove("hidden");
    editor.scrollIntoView({ behavior: "smooth", block: "nearest" });
    const output = editor.querySelector(`[data-ai-output="${task.id}"]`);
    if (output) output.focus({ preventScroll: true });
  }

  async function pasteAiOutput(taskId) {
    try {
      const text = await navigator.clipboard.readText();
      if (!text.trim()) {
        toast("剪贴板为空", "error");
        return;
      }
      const output = document.querySelector(`[data-ai-output="${taskId}"]`);
      if (!output) return;
      output.value = text;
      saveAiDraft(taskId, text);
      toast("已从剪贴板粘贴结果", "ok");
    } catch (err) {
      toast("浏览器未授权读取剪贴板，请手动粘贴到结果框", "error");
    }
  }

  function clearAiOutput(taskId) {
    const output = document.querySelector(`[data-ai-output="${taskId}"]`);
    if (output) output.value = "";
    clearAiDraft(taskId);
    toast("已清空结果", "ok");
  }

  async function submitAiTask(taskId, output) {
    if (!output.trim()) {
      toast("请先粘贴 AI 返回的 JSON", "error");
      return;
    }
    if (!output.includes("{")) {
      toast("未检测到 JSON 对象，请检查粘贴内容", "error");
      return;
    }
    if (!output.includes("events") && !output.includes("facts") && !/"\s*\d+\s*"\s*:/.test(output)) {
      toast("未检测到事件结果：请粘贴以事件ID为键的 JSON，如 {\"716\":{\"facts\":[...]}}", "error");
      return;
    }
    if (output.includes("你是一名严谨的名人舆情定级事实抽取器") || output.trimStart().startsWith("实体：")) {
      toast("请粘贴 TRAE 返回的 JSON 结果，不要粘贴第 1 步的任务提示词", "error");
      return;
    }
    // 不在前端做严格 JSON.parse：模型输出可能带代码块、反引号或尾逗号，
    // 统一交给后端修复与校验，避免误报“JSON 格式错误”。
    const submitted = state.aiTasks.find((task) => task.id === taskId);
    try {
      await api(`/api/ai/tasks/${taskId}/submit`, {
        method: "POST",
        body: JSON.stringify({ output }),
      });
      clearAiDraft(taskId);
      await Promise.all([loadAiTasks(), loadEntities(), loadDashboard()]);
      if (state.entityId) await loadDetail(state.entityId);
      const next = state.aiTasks[0];
      if (next) {
        const sameEntity = submitted && next.entity_name === submitted.entity_name;
        toast(sameEntity ? "本批已回填，已打开该实体的下一批" : "结果已回填，已自动打开下一条", "ok");
        openNextAiTask();
      } else {
        toast("结果已回填，队列已清空", "ok");
      }
    } catch (err) {
      toast(`回填失败：${err.message}`, "error");
    }
  }

  async function skipAiTask(taskId) {
    if (!window.confirm("确认跳过该 AI 任务？事件将保留规则兜底结果。")) return;
    try {
      await api(`/api/ai/tasks/${taskId}/skip?reason=manual`, { method: "POST" });
      clearAiDraft(taskId);
      toast("已跳过该任务", "ok");
      await Promise.all([loadAiTasks(), loadDashboard()]);
      if (state.aiTasks.length) openNextAiTask();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ------------------------------------------------------------------
  // events
  // ------------------------------------------------------------------
  function bindEvents() {
    $("#collectForm").addEventListener("submit", (e) => {
      e.preventDefault();
      collect();
    });
    $("#collectForm").addEventListener("reset", () => setTimeout(renderEntityList, 0));
    $("#refreshEntities").addEventListener("click", loadEntities);
    $("#entityFilter").addEventListener("input", renderEntityList);
    $("#levelFilter").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-level-filter]");
      if (!btn) return;
      state.levelFilter = btn.dataset.levelFilter;
      $$("#levelFilter .level-chip").forEach((chip) => {
        chip.classList.toggle("active", chip === btn);
      });
      renderEntityList();
    });
    $("#refreshHotAlerts").addEventListener("click", loadHotAlerts);
    $("#hotAlertOpenBoard").addEventListener("click", openHot);
    $("#hotAlertList").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-alert-open]");
      if (btn) openEntityArchive(Number(btn.dataset.alertOpen));
    });
    $("#openHotBtn").addEventListener("click", openHot);
    $("#openAiTasksBtn").addEventListener("click", openAiTasks);
    $("#refreshAiTasksBtn").addEventListener("click", loadAiTasks);
    $("#openAllTasksBtn").addEventListener("click", () => openAllTasksPanel());
    $("#copyAllAiTasksBtn").addEventListener("click", copyAllAiTasks);
    $("#openNextAiTaskBtn").addEventListener("click", openNextAiTask);
    $("#aiTokenBtn").addEventListener("click", setAdminToken);
    $("#copyAllPromptBtn").addEventListener("click", copyAllPrompt);
    $("#pasteAllTasksBtn").addEventListener("click", pasteAllTasksOutput);
    $("#clearAllTasksBtn").addEventListener("click", clearAllTasksOutput);
    $("#submitAllTasksBtn").addEventListener("click", submitAllTasks);
    $("#collapseAllTasksBtn").addEventListener("click", closeAllTasksPanel);
    $("#allTasksOutput").addEventListener("input", (e) => saveAllTasksDraft(e.target.value));
    document.querySelectorAll("[data-close-ai-tasks]").forEach((el) => {
      el.addEventListener("click", closeAiTasks);
    });
    $("#aiTaskList").addEventListener("input", (e) => {
      const output = e.target.closest("[data-ai-output]");
      if (output) saveAiDraft(Number(output.dataset.aiOutput), output.value);
    });
    $("#aiTaskList").addEventListener("keydown", (e) => {
      if (!(e.ctrlKey || e.metaKey) || e.key !== "Enter") return;
      const output = e.target.closest("[data-ai-output]");
      if (!output) return;
      e.preventDefault();
      submitAiTask(Number(output.dataset.aiOutput), output.value);
    });
    $("#aiTaskList").addEventListener("click", async (e) => {
      if (e.target.closest("[data-ai-auth]")) {
        await setAdminToken();
        return;
      }
      const copyBtn = e.target.closest("[data-ai-copy]");
      if (copyBtn) {
        const task = state.aiTasks.find((t) => String(t.id) === copyBtn.dataset.aiCopy);
        if (task) await copyAiTask(task);
        return;
      }
      const openBtn = e.target.closest("[data-ai-open]");
      if (openBtn) {
        const editor = document.querySelector(`[data-ai-editor="${openBtn.dataset.aiOpen}"]`);
        if (editor) editor.classList.remove("hidden");
        return;
      }
      const pasteBtn = e.target.closest("[data-ai-paste]");
      if (pasteBtn) {
        await pasteAiOutput(Number(pasteBtn.dataset.aiPaste));
        return;
      }
      const clearBtn = e.target.closest("[data-ai-clear]");
      if (clearBtn) {
        clearAiOutput(Number(clearBtn.dataset.aiClear));
        return;
      }
      const submitBtn = e.target.closest("[data-ai-submit]");
      if (submitBtn) {
        const output = document.querySelector(`[data-ai-output="${submitBtn.dataset.aiSubmit}"]`);
        if (output) await submitAiTask(Number(submitBtn.dataset.aiSubmit), output.value);
        return;
      }
      const skipBtn = e.target.closest("[data-ai-skip]");
      if (skipBtn) {
        await skipAiTask(Number(skipBtn.dataset.aiSkip));
      }
    });
    $("#scanHotBtn").addEventListener("click", scanHot);
    $("#expandHotBtn").addEventListener("click", () => setAllHotGroups(false));
    $("#collapseHotBtn").addEventListener("click", () => setAllHotGroups(true));
    $("#statPendingBtn").addEventListener("click", openReview);

    $("#detail").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-action]");
      if (!btn) return;
      const action = btn.dataset.action;
      if (action === "update") {
        if (!state.entityId) return;
        showLoading("正在更新收录", [
          "正在重新检索公开网页与 B 站…",
          "正在去重并合并已有事件…",
          "正在重新调用 AI / 规则引擎定级…",
        ]);
        try {
          const detail = await api(`/api/entities/${state.entityId}/update`, { method: "POST" });
          hideLoading();
          state.detail = detail;
          renderDetail(detail);
          await Promise.all([loadEntities(), loadDashboard()]);
          toast("更新完成：已去重并重新定级", "ok");
        } catch (err) {
          hideLoading();
          toast(err.message, "error");
        }
      } else if (action === "reanalyze") {
        const eventId = Number(btn.dataset.eventId);
        showLoading("正在重新分析事件", ["正在调用 AI 抽取事实…", "正在按 V3 规则重算…"]);
        try {
          const detail = await api(`/api/events/${eventId}/reanalyze`, { method: "POST" });
          hideLoading();
          state.detail = detail;
          renderDetail(detail);
          await Promise.all([loadEntities(), loadDashboard()]);
          toast("事件已重新分析并定级", "ok");
        } catch (err) {
          hideLoading();
          toast(err.message, "error");
        }
      } else if (action === "admin") {
        openAdmin(btn.dataset.eventId, false);
      } else if (action === "clear") {
        openAdmin(btn.dataset.eventId, true);
      } else if (action === "platform") {
        verifyPlatform(btn.dataset.platform, btn.dataset.platformName);
      } else if (action === "probe-all-platforms") {
        probeAllPlatforms();
      } else if (action === "probe-platform") {
        probePlatform(btn.dataset.platform, btn.dataset.platformName);
      } else if (action === "admin-entity") {
        toast("规则：等级与劣迹解耦；红/橙必须有依据；时间不会自动洗白；知识库只提供事实。", "");
      }
    });

    $("#hotList").addEventListener("click", async (e) => {
      const toggle = e.target.closest("[data-toggle-hot-source]");
      if (toggle) {
        const source = toggle.dataset.toggleHotSource || "";
        const block = toggle.closest(".hot-source-block");
        const collapsed = block.classList.toggle("collapsed");
        toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
        if (collapsed) state.hotCollapsed.add(source);
        else state.hotCollapsed.delete(source);
        return;
      }
      const jump = e.target.closest("[data-hot-jump]");
      if (jump) {
        jumpToHotRow(jump.dataset.hotJump || "");
        return;
      }
      const btn = e.target.closest("[data-hot-title]");
      if (!btn || btn.disabled) return;
      const title = btn.dataset.hotTitle || "";
      let entity = (btn.dataset.hotEntity || "").trim();
      let category = btn.dataset.hotCategory || "celebrity";
      const source = btn.dataset.hotSource || "热搜";
      if (!entity) {
        // 热搜标题中没有现成候选时，先调用后端提取实体名，再直接建档。
        try {
          const extracted = await api("/api/hot/extract", {
            method: "POST",
            body: JSON.stringify({ title }),
          });
          if (extracted.entity) {
            entity = extracted.entity;
            category = extracted.category || category;
          }
        } catch (err) {
          console.warn("hot entity extract failed", err);
        }
      }
      if (!entity) {
        closeHot();
        $("#entityName").value = title;
        $("#entityAliases").value = "";
        $("#collectHint").textContent = "未能从热搜标题中识别出明确的名人 / IP，已填入标题，请手动修正后收录。";
        $("#entityName").focus();
        window.scrollTo({ top: 0, behavior: "smooth" });
        return;
      }
      const original = btn.textContent;
      btn.disabled = true;
      btn.textContent = "收录中…";
      closeHot();
      try {
        await collectFromHot(entity, title, category, source);
      } finally {
        btn.disabled = false;
        btn.textContent = original;
      }
    });

    $("#hotRecognition").addEventListener("click", (e) => {
      const jump = e.target.closest("[data-hot-jump]");
      if (jump) jumpToHotRow(jump.dataset.hotJump || "");
    });

    $("#reviewList").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-review-entity]");
      if (!btn) return;
      closeReview();
      loadDetail(Number(btn.dataset.reviewEntity));
      window.scrollTo({ top: 0, behavior: "smooth" });
    });

    $$("[data-close-hot]").forEach((el) => el.addEventListener("click", closeHot));
    $$("[data-close-review]").forEach((el) => el.addEventListener("click", closeReview));
    $$("[data-close-admin]").forEach((el) => el.addEventListener("click", closeAdmin));
    $("#inputOkBtn").addEventListener("click", submitInputDialog);
    $("#inputCancelBtn").addEventListener("click", () => closeInputDialog(null));
    $$("[data-close-input]").forEach((el) => {
      el.addEventListener("click", () => closeInputDialog(null));
    });
    $("#inputField").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        submitInputDialog();
      }
    });
    $("#inputArea").addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        submitInputDialog();
      }
    });

    $("#overrideBtn").addEventListener("click", submitOverride);
    $("#basisOnlyBtn").addEventListener("click", submitBasisOnly);
    $("#taintedOnBtn").addEventListener("click", () => submitTainted(true));
    $("#taintedOffBtn").addEventListener("click", () => submitTainted(false));
    $("#clearedBtn").addEventListener("click", submitCleared);
    $("#unrelatedBtn").addEventListener("click", submitUnrelated);

    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      closeInputDialog(null);
      closeHot();
      closeReview();
      closeAllTasksPanel();
      closeAdmin();
    });
  }

  function applyFocusMode() {
    if (!FOCUS_ENTITY_ID) return;
    document.body.classList.add("focus-mode");
    document.title = "实体档案 · 舆情侦探";
    const actions = document.querySelector(".top-actions");
    if (actions && !document.getElementById("focusBackHome")) {
      const link = document.createElement("a");
      link.id = "focusBackHome";
      link.className = "btn btn-ghost";
      link.href = "/";
      link.textContent = "返回首页";
      actions.prepend(link);
    }
  }

  async function init() {
    bindEvents();
    applyFocusMode();
    if (FOCUS_ENTITY_ID) {
      await loadDetail(FOCUS_ENTITY_ID);
      return;
    }
    await Promise.all([loadDashboard(), loadEntities(), loadHotAlerts()]);
    setInterval(loadHotAlerts, 45000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
