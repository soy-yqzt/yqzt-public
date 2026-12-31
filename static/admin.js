(() => {
  "use strict";

  const state = {
    token: localStorage.getItem("yqzt_admin_token") || "",
    entities: [],
    currentDetail: null,
    levelEntity: null,
    batchJobId: Number(localStorage.getItem("yqzt_batch_job") || 0) || null,
    batchTimer: null,
    hotSources: [],
    hotScanSettings: {},
    hotScans: [],
    hotAlerts: [],
    hotAlertStats: {},
    reviewItems: [],
    reviewSelected: new Set(),
    reviewEvent: null,
    entityTotal: 0,
    rules: null,
    eventDetail: null,
    editEntity: null,
  };

  const LEVEL_LABEL = { red: "红·重大", orange: "橙·较大", yellow: "黄·关注", blue: "蓝·常规" };
  const LEVEL_SHORT = { red: "红色", orange: "橙色", yellow: "黄色", blue: "蓝色" };
  const AI_MODE_LABEL = { rule: "关闭 · 仅规则引擎", api: "开启 · API 直连", trae_agent: "TRAE 队列模式" };
  const CATEGORY_LABEL = { celebrity: "艺人 / 名人", sports: "体育明星", ip: "知名 IP", show: "节目 / 剧集" };
  const ALERT_STATUS = {
    pending: "待收录",
    collecting: "收录中",
    archived: "已归档",
    collected: "已建档",
    failed: "收录失败",
    ignored: "已忽略",
  };

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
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

  function levelBadge(level) {
    const cls = ["red", "orange", "yellow", "blue"].includes(level) ? level : "none";
    return `<span class="level-badge level-${cls}">${esc(LEVEL_SHORT[level] || "未定级")}</span>`;
  }

  function safeUrl(url) {
    const text = String(url == null ? "" : url).trim();
    return /^https?:\/\//i.test(text) ? text : "";
  }

  function splitList(value) {
    return String(value || "")
      .split(/[\r\n,，;；]+/)
      .map((item) => item.trim())
      .filter(Boolean);
  }

  function statusPill(status) {
    const text = status || "unknown";
    const cls = text === "ok" || text === "completed" ? "ok"
      : text === "pending_agent" || text === "running" ? "run"
      : text === "failed" || text === "error" ? "fail" : "";
    return `<span class="status-pill ${cls}">${esc(text)}</span>`;
  }

  function alertStatusPill(status) {
    const cls = status === "archived" || status === "collected" ? "ok"
      : status === "collecting" ? "run"
      : status === "failed" ? "fail" : "";
    return `<span class="status-pill ${cls}">${esc(ALERT_STATUS[status] || status || "未知")}</span>`;
  }

  function toast(message, type = "") {
    const el = $("#toast");
    el.textContent = message;
    el.className = "toast show" + (type ? " " + type : "");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => { el.className = "toast"; }, 4200);
  }

  function formatApiDetail(detail, status) {
    // FastAPI 校验错误 detail 是对象数组，直接放进 Error 会显示 [object Object]。
    if (typeof detail === "string" && detail) return detail;
    if (Array.isArray(detail)) {
      const parts = detail.map((item) => {
        if (typeof item === "string") return item;
        if (!item || typeof item !== "object") return String(item);
        const loc = Array.isArray(item.loc)
          ? item.loc.filter((part) => part !== "body").join(".")
          : "";
        const msg = item.msg || item.message || JSON.stringify(item);
        return loc ? `${loc}：${msg}` : msg;
      }).filter(Boolean);
      if (parts.length) return parts.join("；");
    }
    if (detail && typeof detail === "object") {
      return detail.message || detail.msg || JSON.stringify(detail);
    }
    return `请求失败（HTTP ${status}）`;
  }

  async function api(path, options = {}, retried = false) {
    const headers = Object.assign({ "Content-Type": "application/json" }, options.headers || {});
    if (state.token) headers["X-Admin-Token"] = state.token;
    const response = await fetch(path, Object.assign({}, options, { headers }));
    const text = await response.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
    if (response.status === 401 && !retried) {
      openTokenModal();
      throw new Error("需要管理员令牌，请在右上角设置后重试");
    }
    if (!response.ok) {
      throw new Error(formatApiDetail(data.detail, response.status));
    }
    return data;
  }

  // ------------------------------------------------------------------
  // token
  // ------------------------------------------------------------------
  function updateAuthPill() {
    const pill = $("#adminAuthPill");
    if (state.token) {
      pill.textContent = "管理员令牌已设置";
      pill.className = "pill pill-ok";
    } else {
      pill.textContent = "未设置令牌 · 开发模式";
      pill.className = "pill pill-warn";
    }
  }

  function openTokenModal() {
    $("#tokenInput").value = state.token;
    $("#tokenModal").classList.remove("hidden");
  }

  function closeTokenModal() { $("#tokenModal").classList.add("hidden"); }

  function saveToken() {
    const token = $("#tokenInput").value.trim();
    state.token = token;
    if (token) localStorage.setItem("yqzt_admin_token", token);
    else localStorage.removeItem("yqzt_admin_token");
    updateAuthPill();
    closeTokenModal();
    refreshCurrentTab();
  }

  function clearToken() {
    state.token = "";
    localStorage.removeItem("yqzt_admin_token");
    updateAuthPill();
    closeTokenModal();
    toast("已清除本地令牌");
  }

  // ------------------------------------------------------------------
  // tabs
  // ------------------------------------------------------------------
  function switchTab(name) {
    $$(".admin-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === name);
    });
    $$(".admin-tab-panel").forEach((panel) => {
      panel.classList.toggle("hidden", panel.dataset.panel !== name);
    });
    refreshCurrentTab();
  }

  function currentTab() {
    const active = $(".admin-tab.active");
    return active ? active.dataset.tab : "entities";
  }

  function refreshCurrentTab() {
    const tab = currentTab();
    if (tab === "ai") loadAi();
    else if (tab === "ai-config") loadAiConfig();
    else if (tab === "hot") loadHot();
    else if (tab === "review") loadReview();
    else if (tab === "rules") loadRules();
    else loadEntities();
  }

  // ------------------------------------------------------------------
  // entities
  // ------------------------------------------------------------------
  async function loadEntities() {
    try {
      const data = await api("/api/admin/entities?limit=5000");
      state.entities = data.items || [];
      state.entityTotal = Number(data.total ?? state.entities.length);
      renderEntityRows();
    } catch (err) {
      $("#entityRows").innerHTML = `<tr><td colspan="6" class="hint">加载失败：${esc(err.message)}</td></tr>`;
    }
  }

  function renderEntityRows() {
    const root = $("#entityRows");
    const keyword = ($("#adminEntityNameFilter")?.value || "").trim().toLowerCase();
    const level = $("#adminEntityLevelFilter")?.value || "";
    const filtered = state.entities.filter((entity) => {
      if (level && entity.overall_level !== level) return false;
      if (!keyword) return true;
      const names = [entity.name, ...(entity.aliases || [])].filter(Boolean).map((x) => String(x).toLowerCase());
      return names.some((name) => name.includes(keyword));
    });
    const total = state.entityTotal || state.entities.length;
    $("#entityCount").textContent = `共收录 ${total} 个，当前显示 ${filtered.length} 个`
      + (total > state.entities.length ? `（已加载 ${state.entities.length} 个）` : "");
    if (!filtered.length) {
      root.innerHTML = `<tr><td colspan="6" class="hint">${state.entities.length ? "没有符合筛选条件的实体。" : "暂无已收录实体。"}</td></tr>`;
      return;
    }
    root.innerHTML = filtered.map((entity) => `
      <tr>
        <td data-view-entity="${entity.id}" title="查看舆情档案">
          <div class="cell-title">${esc(entity.name)}</div>
          <div class="cell-sub">${esc((entity.aliases || []).join(" / ") || "无别名")}</div>
        </td>
        <td>${esc(CATEGORY_LABEL[entity.category] || entity.category || "名人")}</td>
        <td>
          ${levelBadge(entity.overall_level)}
          ${entity.levelOverride ? '<span class="badge-manual">人工</span>' : ""}
        </td>
        <td>${esc(entity.event_count || 0)}</td>
        <td>${formatTime(entity.updated_at)}</td>
        <td>
          <div class="row-actions">
            <button class="btn btn-ghost" type="button" data-view-entity="${entity.id}">舆情详情</button>
            <button class="btn btn-ghost" type="button" data-edit-entity="${entity.id}">编辑档案</button>
            <button class="btn btn-ghost" type="button" data-level-entity="${entity.id}">修改定级</button>
            <button class="btn btn-danger" type="button" data-delete-entity="${entity.id}">删除</button>
          </div>
        </td>
      </tr>
    `).join("");
  }

  function findEntity(id) {
    return state.entities.find((entity) => entity.id === Number(id)) || null;
  }

  async function openEntityDetail(entityId) {
    try {
      const detail = await api(`/api/entities/${entityId}`);
      state.currentDetail = detail;
      renderEntityDetail();
      $("#entityDetailPanel").classList.remove("hidden");
      $("#entityDetailPanel").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function renderEntityDetail() {
    const detail = state.currentDetail;
    if (!detail) return;
    $("#detailName").textContent = detail.name;
    $("#detailMeta").textContent = [
      CATEGORY_LABEL[detail.category] || detail.category || "名人",
      `${(detail.events || []).length} 个舆情事件`,
      `当前定级 ${LEVEL_LABEL[detail.overall_level] || "未定级"}`,
      detail.levelOverride ? `人工定级：${detail.levelOverride.reason || "—"}` : "规则自动定级",
    ].join(" · ");
    const events = detail.events || [];
    $("#entityEventRows").innerHTML = events.length ? events.map((event) => `
      <tr>
        <td>
          <div class="cell-title">${esc(event.title)}</div>
          <div class="cell-sub">${esc((event.tags || []).join(" / ") || "无标签")}</div>
        </td>
        <td>${levelBadge(event.level)}</td>
        <td>${formatTime(event.occurred_at || event.first_seen_at, true)}</td>
        <td>${(event.documents || []).length} 个信源 · ${(event.level_basis || []).length} 条依据</td>
        <td>
          <div class="row-actions">
            <button class="btn btn-ghost" type="button" data-view-event="${event.id}">查看详情</button>
            <button class="btn btn-danger" type="button" data-delete-event="${event.id}">删除事件</button>
          </div>
        </td>
      </tr>
    `).join("") : `<tr><td colspan="5" class="hint">该实体当前没有舆情事件。</td></tr>`;
  }

  async function deleteEntity(entityId) {
    const entity = findEntity(entityId) || state.currentDetail;
    if (!entity) return;
    if (!window.confirm(`确认删除「${entity.name}」及其全部舆情事件、平台状态与 AI 任务？此操作不可恢复。`)) return;
    try {
      await api(`/api/admin/entities/${entityId}`, { method: "DELETE" });
      if (state.currentDetail && state.currentDetail.id === Number(entityId)) {
        state.currentDetail = null;
        $("#entityDetailPanel").classList.add("hidden");
      }
      toast(`已删除「${entity.name}」`, "ok");
      await loadEntities();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function deleteEventById(eventId, title) {
    if (!window.confirm(`确认删除事件「${title}」？相关信源与定级依据将一并删除。`)) return;
    try {
      const updated = await api(`/api/admin/events/${eventId}`, { method: "DELETE" });
      closeEventDetail();
      const levelLabel = LEVEL_LABEL[updated.overall_level] || "未定级";
      toast(`舆情事件已删除，实体等级已重新计算为「${levelLabel}」`, "ok");
      await loadEntities();
      if (currentTab() === "review") await loadReview();
      if (state.currentDetail && updated.id === state.currentDetail.id) {
        state.currentDetail = updated;
        renderEntityDetail();
      }
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function deleteEvent(eventId) {
    const detail = state.currentDetail;
    if (!detail) return;
    const event = (detail.events || []).find((item) => item.id === Number(eventId));
    if (!event) return;
    await deleteEventById(eventId, event.title);
  }

  // ------------------------------------------------------------------
  // entity profile editing
  // ------------------------------------------------------------------
  function openEntityEditModal(entity) {
    if (!entity) return;
    state.editEntity = entity;
    $("#editEntityName").value = entity.name || "";
    $("#editEntityCategory").value = entity.category || "celebrity";
    $("#editEntityScope").value = entity.market_scope === "global" ? "global" : "domestic";
    $("#editEntityAliases").value = (entity.aliases || []).join(", ");
    $("#entityEditHint").textContent = `实体 #${entity.id} · 可补充别名、调整类型与市场范围`;
    $("#entityEditModal").classList.remove("hidden");
  }

  function closeEntityEditModal() {
    $("#entityEditModal").classList.add("hidden");
    state.editEntity = null;
  }

  async function saveEntityProfile() {
    const entity = state.editEntity;
    if (!entity) return;
    const payload = {
      name: $("#editEntityName").value.trim(),
      category: $("#editEntityCategory").value,
      market_scope: $("#editEntityScope").value,
      aliases: splitList($("#editEntityAliases").value),
    };
    if (!payload.name) { toast("实体名称不能为空", "error"); return; }
    try {
      const detail = await api(`/api/admin/entities/${entity.id}/profile`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      closeEntityEditModal();
      state.currentDetail = detail;
      renderEntityDetail();
      $("#entityDetailPanel").classList.remove("hidden");
      toast(`「${detail.name}」档案已更新`, "ok");
      await loadEntities();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ------------------------------------------------------------------
  // event detail / tags
  // ------------------------------------------------------------------
  async function openEventDetail(eventId) {
    try {
      const detail = await api(`/api/admin/events/${eventId}`);
      state.eventDetail = detail;
      renderEventDetail();
      $("#eventDetailModal").classList.remove("hidden");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function eventDocHtml(doc) {
    const url = safeUrl(doc.url);
    const title = doc.title || "（无标题）";
    const meta = [doc.source || "", formatTime(doc.published_at, true), doc.is_primary ? "主信源" : ""]
      .filter(Boolean).join(" · ");
    const metaHtml = meta ? `<span class="cell-sub">${esc(meta)}</span>` : "";
    if (!url) {
      return `<div class="event-doc"><span class="event-doc-title">${esc(title)}</span>${metaHtml}</div>`;
    }
    return `<a class="event-doc" href="${esc(url)}" target="_blank" rel="noopener noreferrer">
      <span class="event-doc-title">${esc(title)}</span>
      ${metaHtml}
      <span class="event-doc-link">打开原文 ↗</span>
    </a>`;
  }

  function renderEventDetail() {
    const detail = state.eventDetail;
    if (!detail) return;
    $("#eventDetailTitle").textContent = detail.title || "事件详情";
    $("#eventDetailMeta").textContent = [
      detail.entityName || "",
      LEVEL_LABEL[detail.level] || "未定级",
      formatTime(detail.occurred_at || detail.first_seen_at, true),
      `${(detail.documents || []).length} 个信源`,
    ].filter(Boolean).join(" · ");
    $("#eventDetailSummary").textContent = detail.summary || "暂无事件摘要。";
    const docs = detail.documents || [];
    $("#eventDetailDocs").innerHTML = docs.length
      ? docs.map(eventDocHtml).join("")
      : `<div class="hint">暂无原文信源。</div>`;
    const basis = (detail.level_basis || []).filter((item) => item && item.title);
    $("#eventDetailBasis").innerHTML = basis.length
      ? basis.map((item) => eventDocHtml({
          title: item.title,
          url: item.url,
          source: item.source,
          published_at: item.date,
        })).join("")
      : `<div class="hint">暂无定级依据。</div>`;
    $("#eventTagsInput").value = (detail.tags || []).join(", ");
  }

  function closeEventDetail() {
    $("#eventDetailModal").classList.add("hidden");
    state.eventDetail = null;
  }

  async function saveEventTags() {
    const detail = state.eventDetail;
    if (!detail) return;
    try {
      const updated = await api(`/api/admin/events/${detail.id}/tags`, {
        method: "POST",
        body: JSON.stringify({ tags: splitList($("#eventTagsInput").value) }),
      });
      state.eventDetail = updated;
      renderEventDetail();
      if (state.currentDetail && state.currentDetail.events) {
        const target = state.currentDetail.events.find((item) => item.id === updated.id);
        if (target) {
          target.tags = updated.tags;
          renderEntityDetail();
        }
      }
      if (currentTab() === "review") await loadReview();
      toast("事件标签已保存", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function deleteReviewEvent(eventId) {
    const item = state.reviewItems.find((row) => row.id === Number(eventId));
    if (!item) return;
    if (!window.confirm(`确认删除事件「${item.title}」？删除后会同步从「${item.entity_name}」档案中移除并重新计算等级。`)) return;
    try {
      const updated = await api(`/api/admin/events/${eventId}`, { method: "DELETE" });
      const levelLabel = LEVEL_LABEL[updated.overall_level] || "未定级";
      toast(`事件已删除，「${item.entity_name}」等级已重新计算为「${levelLabel}」`, "ok");
      await Promise.all([loadReview(), loadEntities()]);
      if (state.currentDetail && state.currentDetail.id === updated.id) {
        state.currentDetail = updated;
        renderEntityDetail();
      }
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ------------------------------------------------------------------
  // entity level override
  // ------------------------------------------------------------------
  function openLevelModal(entity) {
    if (!entity) return;
    state.levelEntity = entity;
    $("#levelEntityName").textContent = `${entity.name}（当前 ${LEVEL_LABEL[entity.overall_level] || "未定级"}）`;
    $("#levelSelect").value = entity.overall_level || "blue";
    $("#levelReason").value = (entity.levelOverride && entity.levelOverride.reason) || "";
    $("#levelOverrideInfo").textContent = entity.levelOverride
      ? `当前为人工定级，操作人 ${entity.levelOverride.operator || "admin"}，时间 ${formatTime(entity.levelOverride.created_at)}。保存将覆盖人工定级。`
      : "当前为规则自动定级。保存后将固定为人工等级，直至恢复自动定级。";
    $("#clearLevelBtn").disabled = !entity.levelOverride;
    $("#levelModal").classList.remove("hidden");
  }

  function closeLevelModal() {
    $("#levelModal").classList.add("hidden");
    state.levelEntity = null;
  }

  async function saveEntityLevel() {
    const entity = state.levelEntity;
    if (!entity) return;
    const level = $("#levelSelect").value;
    const reason = $("#levelReason").value.trim();
    if (!reason) { toast("请填写人工定级理由", "error"); return; }
    try {
      const detail = await api(`/api/admin/entities/${entity.id}/level/override`, {
        method: "POST",
        body: JSON.stringify({ level, reason, operator: "admin" }),
      });
      closeLevelModal();
      toast(`「${detail.name}」定级已更新为 ${LEVEL_LABEL[detail.overall_level]}`, "ok");
      await loadEntities();
      if (state.currentDetail && state.currentDetail.id === detail.id) {
        state.currentDetail = detail;
        renderEntityDetail();
      }
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function clearEntityLevel() {
    const entity = state.levelEntity;
    if (!entity) return;
    if (!window.confirm(`确认恢复「${entity.name}」为规则自动定级？`)) return;
    try {
      const detail = await api(`/api/admin/entities/${entity.id}/level/override`, { method: "DELETE" });
      closeLevelModal();
      toast(`「${detail.name}」已恢复自动定级`, "ok");
      await loadEntities();
      if (state.currentDetail && state.currentDetail.id === detail.id) {
        state.currentDetail = detail;
        renderEntityDetail();
      }
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ------------------------------------------------------------------
  // pending review adjudication
  // ------------------------------------------------------------------
  async function loadReview() {
    try {
      const data = await api("/api/admin/review-queue");
      state.reviewItems = data.items || [];
      state.reviewSelected = new Set(
        [...state.reviewSelected].filter((id) =>
          state.reviewItems.some((item) => item.id === id)),
      );
      renderReview();
    } catch (err) {
      $("#reviewTable").innerHTML = `<div class="hint">加载失败：${esc(err.message)}</div>`;
    }
  }

  function renderReview() {
    const items = state.reviewItems;
    $("#reviewSummary").textContent = items.length
      ? `共 ${items.length} 个待复核事件。红 / 橙归档需要已有或补充可核实依据。`
      : "当前没有待复核事件。";
    updateReviewBatchBar();
    if (!items.length) {
      $("#reviewTable").innerHTML = `<div class="hint">队列已清空。</div>`;
      return;
    }
    $("#reviewTable").innerHTML = `
      <table class="admin-table">
        <thead><tr>
          <th class="review-check-col"><input type="checkbox" id="reviewCheckAll" title="全选 / 反选" /></th>
          <th>实体 / 事件</th><th>当前等级</th><th>依据</th><th>补证截止</th><th>更新时间</th><th>操作</th>
        </tr></thead>
        <tbody>
          ${items.map((item) => {
            const basis = item.level_basis || [];
            const basisUrl = (basis.find((row) => row && safeUrl(row.url)) || {}).url || "";
            const docUrl = ((item.documents || []).find((doc) => doc && safeUrl(doc.url)) || {}).url || "";
            const original = safeUrl(item.primaryUrl) || safeUrl(basisUrl) || safeUrl(docUrl);
            return `
              <tr data-review-row="${item.id}">
                <td class="review-check-col">
                  <input type="checkbox" data-review-check="${item.id}" ${state.reviewSelected.has(item.id) ? "checked" : ""} />
                </td>
                <td>
                  <div class="cell-title">${esc(item.entity_name || "—")}</div>
                  <div class="cell-sub">${esc(item.title || "")}</div>
                  ${item.unrelated_flag ? `<span class="tag tag-unrelated">与实体无关</span>` : ""}
                </td>
                <td>${levelBadge(item.level)}</td>
                <td>${esc(basis.length)} 条</td>
                <td>${formatTime(item.basis_due_at)}</td>
                <td>${formatTime(item.updated_at)}</td>
                <td>
                  <div class="row-actions">
                    ${original
                      ? `<a class="btn btn-ghost" href="${esc(original)}" target="_blank" rel="noopener noreferrer">打开原文</a>`
                      : `<button class="btn btn-ghost" type="button" disabled title="暂无可用原文链接">打开原文</button>`}
                    <button class="btn btn-primary" type="button" data-review-event="${item.id}">判定归档</button>
                    <button class="btn btn-ghost" type="button" data-review-entity="${item.entity_id}">查看档案</button>
                    <button class="btn btn-danger" type="button" data-review-delete="${item.id}">删除事件</button>
                  </div>
                </td>
              </tr>`;
          }).join("")}
        </tbody>
      </table>`;
    $("#reviewCheckAll").addEventListener("change", (event) => {
      const checked = event.target.checked;
      state.reviewSelected = checked
        ? new Set(items.map((item) => item.id))
        : new Set();
      renderReview();
    });
  }

  function updateReviewBatchBar() {
    const count = state.reviewSelected.size;
    $("#reviewBatchInfo").textContent = count
      ? `已选择 ${count} 个事件；归档将按各自当前定级写入，删除将一并移除信源与依据。`
      : "勾选事件后可批量归档或删除。";
    $("#reviewArchiveSelectedBtn").disabled = count === 0;
    $("#reviewDeleteSelectedBtn").disabled = count === 0;
  }

  async function batchReview(action) {
    const eventIds = [...state.reviewSelected];
    if (!eventIds.length) return;
    const label = action === "archive" ? "按原定级归档" : "删除";
    if (!window.confirm(`确认${label}选中的 ${eventIds.length} 个事件？`)) return;
    try {
      const result = await api("/api/admin/review/batch", {
        method: "POST",
        body: JSON.stringify({ action, event_ids: eventIds, operator: "admin" }),
      });
      const okIds = result.archived || result.deleted || [];
      const failed = result.failed || [];
      let message = `已${label} ${okIds.length} 个事件`;
      if (failed.length) {
        message += `，${failed.length} 个失败（首个：${failed[0].error}）`;
      }
      toast(message, failed.length && !okIds.length ? "error" : "ok");
      state.reviewSelected = new Set();
      await Promise.all([loadReview(), loadEntities()]);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function openReviewModal(eventId) {
    const item = state.reviewItems.find((row) => row.id === Number(eventId));
    if (!item) return;
    state.reviewEvent = item;
    $("#reviewEventTitle").textContent = `${item.entity_name || ""} · ${item.title || ""}`;
    $("#reviewLevel").value = item.level || "blue";
    $("#reviewReason").value = "";
    $("#reviewBasisType").value = "official_statement";
    $("#reviewBasisTitle").value = "";
    $("#reviewBasisSource").value = "";
    $("#reviewBasisUrl").value = "";
    $("#reviewBasisDate").value = (item.evidence_at || "").slice(0, 10)
      || new Date().toISOString().slice(0, 10);
    const count = (item.level_basis || []).length;
    const hint = count
      ? `该事件已有 ${count} 条定级依据；如需沿用可直接判定归档，也可补充新依据。`
      : "该事件尚无定级依据；判定为红色 / 橙色时必须填写依据标题与来源或链接。";
    const links = [];
    const seenLinks = new Set();
    const pushLink = (url, title) => {
      const target = safeUrl(url);
      if (target && !seenLinks.has(target)) {
        seenLinks.add(target);
        links.push({ url: target, title: title || "打开原文" });
      }
    };
    pushLink(item.primaryUrl, item.primaryTitle || "打开原文");
    (item.level_basis || []).forEach((basis) => pushLink(basis && basis.url, basis && (basis.title || basis.source)));
    (item.documents || []).slice(0, 6).forEach((doc) => pushLink(doc && doc.url, doc && doc.title));
    $("#reviewBasisInfo").innerHTML = esc(hint) + (links.length
      ? `<div class="review-links">${links.map((link) => `<a href="${esc(link.url)}" target="_blank" rel="noopener noreferrer">${esc(link.title)} ↗</a>`).join("")}</div>`
      : "");
    $("#reviewModal").classList.remove("hidden");
  }

  function closeReviewModal() {
    $("#reviewModal").classList.add("hidden");
    state.reviewEvent = null;
  }

  async function saveReview() {
    const item = state.reviewEvent;
    if (!item) return;
    const level = $("#reviewLevel").value;
    const reason = $("#reviewReason").value.trim();
    if (!reason) { toast("请填写判定理由", "error"); return; }
    const basis = {
      type: $("#reviewBasisType").value,
      title: $("#reviewBasisTitle").value.trim(),
      source: $("#reviewBasisSource").value.trim(),
      url: $("#reviewBasisUrl").value.trim(),
      date: $("#reviewBasisDate").value,
      verified: true,
    };
    if (["red", "orange"].includes(level) && !basis.title && !(item.level_basis || []).length) {
      toast("红色 / 橙色归档必须填写定级依据", "error");
      return;
    }
    try {
      await api(`/api/admin/events/${item.id}/adjudicate`, {
        method: "POST",
        body: JSON.stringify({
          level,
          reason,
          basis: basis.title ? basis : null,
          operator: "admin",
        }),
      });
      closeReviewModal();
      toast("已按判定结果归档，并写回定级依据", "ok");
      await Promise.all([loadReview(), loadEntities()]);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ------------------------------------------------------------------
  // rules revision
  // ------------------------------------------------------------------
  async function loadRules() {
    try {
      const data = await api("/api/admin/rules/config");
      state.rules = data;
      renderRules();
    } catch (err) {
      $("#rulesHint").textContent = `规则加载失败：${err.message}`;
    }
  }

  function renderRuleTerms(terms) {
    const groups = { A: [], B: [], C: [] };
    Object.keys(terms || {}).forEach((code) => {
      const item = terms[code] || {};
      const group = groups[item.group] ? item.group : "A";
      groups[group].push({ code, ...item });
    });
    const groupLabel = { A: "事件性质", B: "处置后果", C: "传播影响" };
    $("#ruleTermsEditor").innerHTML = ["A", "B", "C"].map((group) => {
      if (!groups[group].length) return "";
      const cards = groups[group].map((item) => `
        <div class="rule-term-card">
          <div class="rule-term-head">
            <strong><span class="rule-term-code">${esc(item.code)}</span>${esc(item.label || "")}</strong>
            <label class="hint">分值 <input type="number" min="-20" max="100" data-term-score="${esc(item.code)}" value="${esc(item.score)}" /></label>
          </div>
          <textarea class="admin-batch-input" data-term-terms="${esc(item.code)}" placeholder="多个关键词用逗号或换行分隔">${esc((item.terms || []).join(", "))}</textarea>
        </div>`).join("");
      return `<div class="rule-term-group"><h3 class="rule-subtitle">${group} · ${groupLabel[group]}</h3>${cards}</div>`;
    }).join("");
  }

  function renderTaintedRules(tainted, labels) {
    const meta = labels || {};
    const keys = Object.keys(meta).length ? Object.keys(meta) : Object.keys(tainted || {});
    $("#taintedRulesEditor").innerHTML = keys.map((key) => `
      <label class="rule-toggle-item">
        <input type="checkbox" data-tainted-key="${esc(key)}" ${tainted && tainted[key] === false ? "" : "checked"} />
        <span>${esc(meta[key] || key)}</span>
      </label>`).join("");
  }

  function renderTagRules(rules) {
    const list = rules || [];
    $("#tagRulesEditor").innerHTML = list.map((item) => `
      <div class="rule-tag-card" data-tag-key="${esc(item.key || "")}">
        <div class="rule-tag-head">
          <input type="text" data-tag-label value="${esc(item.label || "")}" placeholder="标签名" maxlength="20" />
          <label class="hint"><input type="checkbox" data-tag-enabled ${item.enabled === false ? "" : "checked"} /> 启用</label>
        </div>
        <span class="rule-tag-key">标识：${esc(item.key || "")}</span>
        <textarea class="admin-batch-input" data-tag-keywords placeholder="多个关键词用逗号或换行分隔">${esc((item.keywords || []).join(", "))}</textarea>
      </div>`).join("");
  }

  function renderRules() {
    const data = state.rules;
    if (!data) return;
    const thresholds = data.thresholds || {};
    const floors = data.floors || {};
    $("#ruleBlockedSources").value = (data.blockedSources || []).join("\n");
    $("#ruleBlockedKeywords").value = (data.blockedKeywords || []).join("\n");
    $("#ruleRed").value = thresholds.red ?? 70;
    $("#ruleOrange").value = thresholds.orange ?? 42;
    $("#ruleYellow").value = thresholds.yellow ?? 20;
    $("#floorNationalHeat").value = floors.nationalHeat ?? 20;
    $("#floorSeriousAllegation").value = floors.seriousAllegation ?? 42;
    $("#floorOfficialAcademic").value = floors.officialAcademic ?? 42;
    $("#floorUnclarifiedRumor").value = floors.unclarifiedRumor ?? 20;
    $("#floorOfficialAction").value = floors.officialAction ?? 42;
    renderRuleTerms(data.terms || {});
    renderTaintedRules(data.tainted || {}, data.taintedLabels || {});
    renderTagRules(data.tagRules || data.tagDefaults || []);
    $("#ruleMeta").textContent = `规则版本 ${data.ruleVersion || "—"} · `
      + `${data.source === "database" ? "已保存自定义规则" : "默认规则"}`
      + (data.updatedAt ? ` · 最近保存 ${formatTime(data.updatedAt)}` : "");
    $("#rulesHint").textContent = "";
  }

  function rulesPayload() {
    return {
      thresholds: {
        red: Number($("#ruleRed").value),
        orange: Number($("#ruleOrange").value),
        yellow: Number($("#ruleYellow").value),
      },
      floors: {
        nationalHeat: Number($("#floorNationalHeat").value),
        seriousAllegation: Number($("#floorSeriousAllegation").value),
        officialAcademic: Number($("#floorOfficialAcademic").value),
        unclarifiedRumor: Number($("#floorUnclarifiedRumor").value),
        officialAction: Number($("#floorOfficialAction").value),
      },
      blockedSources: splitList($("#ruleBlockedSources").value),
      blockedKeywords: splitList($("#ruleBlockedKeywords").value),
      terms: (() => {
        const terms = {};
        $$("[data-term-terms]").forEach((el) => {
          const code = el.dataset.termTerms;
          const scoreInput = $(`[data-term-score="${code}"]`);
          const score = Number(scoreInput ? scoreInput.value : 0);
          terms[code] = {
            terms: splitList(el.value),
            score: Number.isFinite(score) ? score : 0,
          };
        });
        return terms;
      })(),
      tainted: (() => {
        const tainted = {};
        $$("[data-tainted-key]").forEach((el) => {
          tainted[el.dataset.taintedKey] = !!el.checked;
        });
        return tainted;
      })(),
      tagRules: $$("#tagRulesEditor .rule-tag-card").map((card) => ({
        key: card.dataset.tagKey,
        label: ((card.querySelector("[data-tag-label]") || {}).value || "").trim(),
        enabled: !!((card.querySelector("[data-tag-enabled]") || {}).checked),
        keywords: splitList(((card.querySelector("[data-tag-keywords]") || {}).value || "")),
      })),
    };
  }

  async function saveRules() {
    try {
      const data = await api("/api/admin/rules/config", {
        method: "PUT",
        body: JSON.stringify(rulesPayload()),
      });
      state.rules = data;
      renderRules();
      $("#rulesHint").textContent = "规则已保存并立即生效";
      toast("规则已保存并立即生效", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function resetRulesForm() {
    const defaults = state.rules && state.rules.defaults;
    if (!defaults) return;
    $("#ruleBlockedSources").value = (defaults.blockedSources || []).join("\n");
    $("#ruleBlockedKeywords").value = (defaults.blockedKeywords || []).join("\n");
    $("#ruleRed").value = defaults.thresholds.red;
    $("#ruleOrange").value = defaults.thresholds.orange;
    $("#ruleYellow").value = defaults.thresholds.yellow;
    $("#floorNationalHeat").value = defaults.floors.nationalHeat;
    $("#floorSeriousAllegation").value = defaults.floors.seriousAllegation;
    $("#floorOfficialAcademic").value = defaults.floors.officialAcademic;
    $("#floorUnclarifiedRumor").value = defaults.floors.unclarifiedRumor;
    $("#floorOfficialAction").value = defaults.floors.officialAction;
    renderRuleTerms(defaults.terms || (state.rules && state.rules.termDefaults) || {});
    renderTaintedRules(defaults.tainted || {}, state.rules && state.rules.taintedLabels);
    renderTagRules(defaults.tagRules || (state.rules && state.rules.tagDefaults) || []);
    $("#rulesHint").textContent = "已填入默认值，点击「保存规则」后生效";
  }

  // ------------------------------------------------------------------
  // batch collect
  // ------------------------------------------------------------------
  async function startBatch() {
    const names = $("#batchNames").value.split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
    if (!names.length) { toast("请至少填写一个名称", "error"); return; }
    const btn = $("#batchStartBtn");
    btn.disabled = true;
    try {
      const job = await api("/api/admin/entities/batch-collect", {
        method: "POST",
        body: JSON.stringify({ names, category: $("#batchCategory").value }),
      });
      state.batchJobId = job.id;
      localStorage.setItem("yqzt_batch_job", String(job.id));
      renderBatchJob(job);
      pollBatch(job.id);
      toast(`批量收录任务 #${job.id} 已启动`, "ok");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  }

  async function pollBatch(jobId) {
    clearTimeout(state.batchTimer);
    try {
      const job = await api(`/api/admin/batch-jobs/${jobId}`);
      renderBatchJob(job);
      if (job.status === "running") {
        state.batchTimer = setTimeout(() => pollBatch(jobId), 2500);
      } else {
        state.batchJobId = null;
        localStorage.removeItem("yqzt_batch_job");
        await loadEntities();
      }
    } catch (err) {
      $("#batchStatus").textContent = `批量任务读取失败：${err.message}`;
    }
  }

  function renderBatchJob(job) {
    const statusText = job.status === "running"
      ? `运行中：已完成 ${job.done || 0} / ${job.total || 0}`
      : job.status === "completed" ? `已完成：共 ${job.total || 0} 个` : `失败：${job.error || job.status}`;
    $("#batchStatus").textContent = `任务 #${job.id} · ${statusText}`;
    const results = job.results || [];
    $("#batchResults").innerHTML = results.length ? `
      <table class="admin-table">
        <thead><tr><th>名称</th><th>结果</th><th>事件数 / 等级</th></tr></thead>
        <tbody>
          ${results.map((item) => `
            <tr>
              <td class="cell-title">${esc(item.name)}</td>
              <td>${item.ok ? '<span class="status-pill ok">成功</span>' : `<span class="status-pill fail">失败</span>`}</td>
              <td>${item.ok ? `${esc(item.events || 0)} 个 · ${esc(LEVEL_SHORT[item.level] || item.level || "—")}` : esc(item.error || "")}</td>
            </tr>
          `).join("")}
        </tbody>
      </table>` : "";
  }

  // ------------------------------------------------------------------
  // AI monitoring
  // ------------------------------------------------------------------
  async function loadAi() {
    try {
      const data = await api("/api/admin/ai/stats?limit=30");
      $("#aiStats").innerHTML = [
        ["分析任务总量", data.total],
        ["待处理队列", data.pendingAgent],
        ["近 24 小时", data.last24h],
        ["平均耗时", `${data.avgLatencyMs} ms`],
        ["规则兜底", data.fallback],
        ["真实错误", data.errors],
      ].map(([label, value]) => `
        <div class="admin-stat"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>
      `).join("");
      $("#aiStatusTable").innerHTML = kvTable(data.byStatus);
      $("#aiProviderTable").innerHTML = kvTable(data.byProvider);
      const recent = data.recent || [];
      $("#aiRecent").innerHTML = recent.length ? `
        <table class="admin-table">
          <thead><tr><th>时间</th><th>实体 / 事件</th><th>能力</th><th>状态</th><th>提供方 / 模型</th><th>耗时</th></tr></thead>
          <tbody>
            ${recent.map((task) => `
              <tr>
                <td>${formatTime(task.created_at)}</td>
                <td>
                  <div class="cell-title">${esc(task.entity_name || "—")}</div>
                  <div class="cell-sub">${esc(task.event_title || "")}</div>
                </td>
                <td>${esc(task.capability || "")}</td>
                <td>${statusPill(task.status)}</td>
                <td>${esc(task.provider || "")} · ${esc(task.model || "")}</td>
                <td>${esc(task.latency_ms || 0)} ms</td>
              </tr>
            `).join("")}
          </tbody>
        </table>` : `<div class="hint">暂无 AI 调用记录。</div>`;
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function kvTable(mapping) {
    const entries = Object.entries(mapping || {});
    if (!entries.length) return `<div class="hint">暂无数据。</div>`;
    return `
      <table class="admin-table">
        <thead><tr><th>项目</th><th>数量</th></tr></thead>
        <tbody>
          ${entries.map(([key, value]) => `<tr><td>${esc(key)}</td><td>${esc(value)}</td></tr>`).join("")}
        </tbody>
      </table>`;
  }

  // ------------------------------------------------------------------
  // AI API 接入
  // ------------------------------------------------------------------
  async function loadAiConfig() {
    try {
      const data = await api("/api/admin/ai/settings");
      $("#aiMode").value = data.mode || "rule";
      $("#aiProviderName").value = data.provider_name || "";
      $("#aiBaseUrl").value = data.base_url || "";
      $("#aiModel").value = data.model || "";
      $("#aiTimeout").value = data.timeout || 45;
      $("#aiMaxEvents").value = data.max_events || 8;
      $("#aiApiKey").value = "";
      $("#aiApiKey").placeholder = data.has_api_key
        ? `已保存 ${data.api_key_masked}，留空不修改`
        : "请输入 API Key";
      $("#aiClearKey").checked = false;
      $("#aiTestResult").textContent = "";
      $("#aiConfigStatus").textContent =
        `当前：${AI_MODE_LABEL[data.mode] || data.mode} · `
        + `${data.has_api_key ? "Key " + data.api_key_masked : "未配置 Key"} · `
        + `来源：${data.source === "database" ? "管理后台" : "环境变量"}`;
    } catch (err) {
      $("#aiConfigStatus").textContent = `加载失败：${err.message}`;
    }
  }

  function aiConfigPayload() {
    return {
      mode: $("#aiMode").value,
      provider_name: $("#aiProviderName").value.trim(),
      base_url: $("#aiBaseUrl").value.trim(),
      model: $("#aiModel").value.trim(),
      api_key: $("#aiApiKey").value.trim(),
      clear_api_key: $("#aiClearKey").checked,
      timeout: Number($("#aiTimeout").value) || 45,
      max_events: Number($("#aiMaxEvents").value) || 8,
    };
  }

  async function saveAiConfig() {
    try {
      const data = await api("/api/admin/ai/settings", {
        method: "PUT",
        body: JSON.stringify(aiConfigPayload()),
      });
      const reconsolidated = Number(data && data.reconsolidated) || 0;
      toast(
        reconsolidated > 0
          ? `AI 配置已保存并生效，已按新上限重排 ${reconsolidated} 个实体的待处理任务`
          : "AI 配置已保存并生效",
      );
      await loadAiConfig();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function testAiConfig() {
    const payload = aiConfigPayload();
    $("#aiTestResult").textContent = "正在测试连接…";
    try {
      const data = await api("/api/admin/ai/test", {
        method: "POST",
        body: JSON.stringify({
          base_url: payload.base_url,
          model: payload.model,
          api_key: payload.api_key,
        }),
      });
      $("#aiTestResult").textContent = data.ok
        ? `连接成功 · ${data.model} · ${data.latency_ms} ms${data.reply ? ` · 回复：${data.reply}` : ""}`
        : `连接失败：${data.error || "未知错误"}`;
    } catch (err) {
      $("#aiTestResult").textContent = `连接失败：${err.message}`;
    }
  }

  // ------------------------------------------------------------------
  // hot search monitoring
  // ------------------------------------------------------------------
  async function loadHot() {
    try {
      const [sources, scans, alerts] = await Promise.all([
        api("/api/admin/hot/sources"),
        api("/api/admin/hot/scans?limit=20"),
        api("/api/admin/hot/alerts?limit=50"),
      ]);
      state.hotSources = sources.items || [];
      state.hotScheduler = sources.scheduler || {};
      state.hotScanSettings = (sources.scheduler && sources.scheduler.settings)
        || sources.scanSettings || {};
      state.hotScans = scans.items || [];
      state.hotAlerts = alerts.items || [];
      state.hotAlertStats = alerts.stats || {};
      renderHotSources();
      renderHotScanSettings();
      renderHotScans();
      renderHotAlerts();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function renderHotAlerts() {
    const stats = state.hotAlertStats || {};
    const items = state.hotAlerts || [];
    $("#hotAlertStats").textContent =
      `近 24 小时 ${stats.last24h || 0} 条提示 · 待收录 ${stats.pending || 0} · 收录中 ${stats.collecting || 0}`
      + ` · 已归档 ${stats.archived || 0} · 已建档 ${stats.collected || 0} · 失败 ${stats.failed || 0}`;
    if (!items.length) {
      $("#hotAlerts").innerHTML = `<div class="hint">暂无负面舆情提示。抓取到名人 / IP 负面热搜后会自动出现在这里。</div>`;
      return;
    }
    $("#hotAlerts").innerHTML = `
      <table class="admin-table">
        <thead><tr><th>时间</th><th>实体 / 热搜标题</th><th>来源</th><th>提示等级</th><th>收录情况</th><th>档案 / 事件</th><th>操作</th></tr></thead>
        <tbody>
          ${items.map((item) => `
            <tr>
              <td>${formatTime(item.createdAt)}</td>
              <td>
                <div class="cell-title">${esc(item.entityName || "—")}</div>
                <div class="cell-sub">${esc(item.title || "")}</div>
                ${item.error ? `<div class="cell-sub hot-error">${esc(item.error)}</div>` : ""}
              </td>
              <td>${esc(item.source || "—")}</td>
              <td>${levelBadge(item.level)}</td>
              <td>${alertStatusPill(item.status)}<div class="cell-sub">收录 ${item.eventCount || 0} 个事件</div></td>
              <td>
                ${item.entityId
                  ? `<button class="btn btn-ghost" type="button" data-alert-entity="${item.entityId}">查看档案</button>`
                  : `<span class="hint">未建档</span>`}
                ${item.eventId ? `<div class="cell-sub">已匹配：${esc(item.archivedEventTitle || `事件 #${item.eventId}`)}</div>` : ""}
              </td>
              <td>
                <div class="row-actions">
                  <button class="btn btn-ghost" type="button" data-alert-recollect="${item.id}">重新收录</button>
                  <button class="btn btn-ghost" type="button" data-alert-delete="${item.id}">删除提示</button>
                  ${item.entityId
                    ? `<button class="btn btn-danger" type="button" data-alert-delete-archive="${item.id}">删除提示和档案</button>`
                    : ""}
                </div>
              </td>
            </tr>`).join("")}
        </tbody>
      </table>`;
  }

  async function recollectHotAlert(alertId) {
    const item = state.hotAlerts.find((row) => row.id === Number(alertId));
    if (!item) return;
    try {
      await api(`/api/admin/hot/alerts/${alertId}/recollect`, { method: "POST" });
      toast(`「${item.entityName}」已加入重新收录队列`, "ok");
      await loadHot();
      setTimeout(loadHot, 5000);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function deleteHotAlert(alertId, deleteArchive) {
    const item = state.hotAlerts.find((row) => row.id === Number(alertId));
    if (!item) return;
    const message = deleteArchive
      ? `确认删除「${item.entityName}」的提示，并同时删除其舆情档案与全部事件？此操作不可恢复。`
      : `确认删除「${item.entityName}」的这条负面舆情提示？档案会保留。`;
    if (!window.confirm(message)) return;
    try {
      await api(`/api/admin/hot/alerts/${alertId}?delete_archive=${deleteArchive ? "true" : "false"}`, {
        method: "DELETE",
      });
      toast(deleteArchive ? "提示与档案已删除" : "提示已删除", "ok");
      await Promise.all([loadHot(), loadEntities()]);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function viewHotAlertEntity(entityId) {
    switchTab("entities");
    setTimeout(() => openEntityDetail(Number(entityId)), 120);
  }

  function intervalOptions(current) {
    const values = [5, 10, 15, 30, 60, 120, 360, 1440];
    if (!values.includes(current)) values.push(current);
    return values.sort((a, b) => a - b)
      .map((value) => `<option value="${value}" ${value === current ? "selected" : ""}>${value} 分钟</option>`)
      .join("");
  }

  function renderHotSources() {
    $("#hotSources").innerHTML = state.hotSources.map((source) => {
      const statusText = source.lastStatus
        ? `${source.lastStatus}${source.lastItemCount ? ` · ${source.lastItemCount} 条` : ""}`
        : "未抓取";
      return `
      <div class="hot-source-row">
        <div class="source-copy">
          <strong>${esc(source.name)}</strong>
          <span class="hint">${esc(source.note || "")}</span>
          <span class="hint">上次：${formatTime(source.lastFetchAt)} · ${esc(statusText)} · 下次：${formatTime(source.nextFetchAt)}</span>
          ${source.lastError ? `<span class="hint hot-error">最近错误：${esc(source.lastError)}</span>` : ""}
        </div>
        <div class="hot-source-controls">
          <label class="hot-interval">
            <span>间隔</span>
            <select data-hot-interval="${esc(source.key)}">${intervalOptions(source.intervalMinutes)}</select>
          </label>
          <label class="switch">
            <input type="checkbox" data-hot-source="${esc(source.key)}" ${source.enabled ? "checked" : ""} />
            <span></span>
          </label>
        </div>
      </div>
    `;
    }).join("") || `<div class="hint">没有可配置的热搜源。</div>`;
  }

  async function saveHotSources() {
    const boxes = $$("[data-hot-source]");
    const intervals = new Map($$("[data-hot-interval]").map((select) => [
      select.dataset.hotInterval, Number(select.value),
    ]));
    try {
      await Promise.all(boxes.map((box) => api(`/api/admin/hot/sources/${box.dataset.hotSource}`, {
        method: "POST",
        body: JSON.stringify({
          enabled: box.checked,
          interval_minutes: intervals.get(box.dataset.hotSource),
        }),
      })));
      toast("热搜抓取配置已保存", "ok");
      await loadHot();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function runHotScan() {
    const btn = $("#runHotScan");
    btn.disabled = true;
    btn.textContent = "抓取中…";
    try {
      const data = await api("/api/hot/scan", {
        method: "POST",
        body: JSON.stringify({ ai_recognize: false }),
      });
      toast(`抓取完成，共 ${(data.items || []).length} 条热搜`, "ok");
      await loadHot();
    } catch (err) {
      toast(`抓取失败：${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "立即抓取";
    }
  }

  function renderHotScanSettings() {
    const settings = state.hotScanSettings || {};
    $("#hotScanEnabled").checked = settings.enabled !== false;
    $("#hotScanAutoArchive").checked = settings.autoArchive !== false;
    $("#hotScanAutoLimit").value = settings.autoArchiveLimit || 6;
  }

  async function saveHotScanSettings() {
    try {
      const data = await api("/api/admin/hot/scan-settings", {
        method: "PUT",
        body: JSON.stringify({
          enabled: $("#hotScanEnabled").checked,
          autoArchive: $("#hotScanAutoArchive").checked,
          autoArchiveLimit: Number($("#hotScanAutoLimit").value),
        }),
      });
      state.hotScanSettings = data.scanSettings || {};
      state.hotScheduler = data.scheduler || state.hotScheduler;
      renderHotScanSettings();
      renderHotScans();
      toast("抓取监测设置已保存", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function renderHotScans() {
    const latest = state.hotScans[0];
    const scheduler = state.hotScheduler || {};
    const settings = state.hotScanSettings || {};
    let schedulerText;
    if (settings.enabled === false) {
      schedulerText = "定时抓取已关闭（「立即抓取」仍可用）";
    } else if (scheduler.enabled) {
      schedulerText = `${scheduler.running ? "容器内定时调度运行中" : "容器内定时调度未启动"} · 每 ${scheduler.tickSeconds || 60} 秒检查`;
    } else {
      schedulerText = "定时抓取由外部定时任务（GitHub Actions）驱动 · 容器内调度未启用";
    }
    const archiveText = settings.autoArchive === false
      ? "自动建档已关闭"
      : `命中负面自动建档，单次最多 ${settings.autoArchiveLimit || 6} 个`;
    const latestText = latest
      ? `最近一次：${formatTime(latest.started_at)} · ${latest.trigger === "scheduled" ? "定时" : "手动"} · ${latest.status} · ${latest.item_count || 0} 条 · ${latest.error_count || 0} 个源失败`
      : "暂无抓取记录。";
    $("#hotScanHint").textContent = `${schedulerText}\n${archiveText}\n${latestText}`;
    $("#hotScanHistory").innerHTML = state.hotScans.length ? `
      <table class="admin-table">
        <thead><tr><th>开始时间</th><th>触发</th><th>状态</th><th>条数</th><th>各源数量</th><th>失败源</th></tr></thead>
        <tbody>
          ${state.hotScans.map((scan) => {
            const stats = scan.stats || {};
            const bySource = stats.bySource || {};
            const errors = scan.errors || [];
            return `
              <tr>
                <td>${formatTime(scan.started_at)}</td>
                <td>${scan.trigger === "scheduled" ? "定时" : "手动"}</td>
                <td>${statusPill(scan.status)}</td>
                <td>${esc(scan.item_count || 0)}</td>
                <td>${esc(Object.entries(bySource).map(([key, count]) => `${key}:${count}`).join(" · ") || "—")}</td>
                <td>${errors.length
                  ? `<span class="status-pill fail">${errors.length} 个</span><div class="cell-sub">${esc(errors.map((item) => `${item.source || "源"}: ${item.error}`).join("；"))}</div>`
                  : "—"}</td>
              </tr>`;
          }).join("")}
        </tbody>
      </table>` : `<div class="hint">暂无抓取历史。</div>`;
  }

  // ------------------------------------------------------------------
  // events
  // ------------------------------------------------------------------
  function bindEvents() {
    $("#setTokenBtn").addEventListener("click", openTokenModal);
    $("#saveTokenBtn").addEventListener("click", saveToken);
    $("#clearTokenBtn").addEventListener("click", clearToken);
    $$("[data-close-token]").forEach((el) => el.addEventListener("click", closeTokenModal));
    $$("[data-close-level]").forEach((el) => el.addEventListener("click", closeLevelModal));
    $$("[data-close-entity-edit]").forEach((el) => el.addEventListener("click", closeEntityEditModal));
    $$("[data-close-event-detail]").forEach((el) => el.addEventListener("click", closeEventDetail));

    $("#adminTabs").addEventListener("click", (event) => {
      const btn = event.target.closest("[data-tab]");
      if (btn) switchTab(btn.dataset.tab);
    });

    $("#reloadEntities").addEventListener("click", loadEntities);
    $("#adminEntityNameFilter").addEventListener("input", renderEntityRows);
    $("#adminEntityLevelFilter").addEventListener("change", renderEntityRows);
    $("#batchStartBtn").addEventListener("click", startBatch);
    $("#saveLevelBtn").addEventListener("click", saveEntityLevel);
    $("#clearLevelBtn").addEventListener("click", clearEntityLevel);
    $("#closeEntityDetail").addEventListener("click", () => {
      $("#entityDetailPanel").classList.add("hidden");
      state.currentDetail = null;
    });

    $("#entityRows").addEventListener("click", (event) => {
      const viewBtn = event.target.closest("[data-view-entity]");
      if (viewBtn) { openEntityDetail(Number(viewBtn.dataset.viewEntity)); return; }
      const editBtn = event.target.closest("[data-edit-entity]");
      if (editBtn) { openEntityEditModal(findEntity(editBtn.dataset.editEntity)); return; }
      const levelBtn = event.target.closest("[data-level-entity]");
      if (levelBtn) { openLevelModal(findEntity(levelBtn.dataset.levelEntity)); return; }
      const deleteBtn = event.target.closest("[data-delete-entity]");
      if (deleteBtn) { deleteEntity(Number(deleteBtn.dataset.deleteEntity)); }
    });

    $("#entityEventRows").addEventListener("click", (event) => {
      const viewBtn = event.target.closest("[data-view-event]");
      if (viewBtn) { openEventDetail(Number(viewBtn.dataset.viewEvent)); return; }
      const btn = event.target.closest("[data-delete-event]");
      if (btn) deleteEvent(Number(btn.dataset.deleteEvent));
    });

    $("#entityDetailPanel").addEventListener("click", (event) => {
      const editBtn = event.target.closest("#detailEditBtn");
      if (editBtn && state.currentDetail) {
        openEntityEditModal(state.currentDetail);
        return;
      }
      const levelBtn = event.target.closest("#detailLevelBtn");
      if (levelBtn && state.currentDetail) {
        openLevelModal(state.currentDetail);
        return;
      }
      const deleteBtn = event.target.closest("#detailDeleteBtn");
      if (deleteBtn && state.currentDetail) deleteEntity(state.currentDetail.id);
    });

    $("#saveEntityProfileBtn").addEventListener("click", saveEntityProfile);
    $("#saveEventTagsBtn").addEventListener("click", saveEventTags);
    $("#deleteEventBtn").addEventListener("click", () => {
      if (state.eventDetail) deleteEventById(state.eventDetail.id, state.eventDetail.title);
    });
    $("#saveRulesBtn").addEventListener("click", saveRules);
    $("#resetRulesBtn").addEventListener("click", resetRulesForm);

    $("#saveAiConfig").addEventListener("click", saveAiConfig);
    $("#testAiConfig").addEventListener("click", testAiConfig);
    $("#saveHotSources").addEventListener("click", saveHotSources);
    $("#saveHotScanSettings").addEventListener("click", saveHotScanSettings);
    $("#runHotScan").addEventListener("click", runHotScan);
    $("#reloadHotAlerts").addEventListener("click", loadHot);
    $("#reloadReview").addEventListener("click", loadReview);
    $("#saveReviewBtn").addEventListener("click", saveReview);
    $$("[data-close-review-modal]").forEach((el) => el.addEventListener("click", closeReviewModal));

    $("#reviewTable").addEventListener("click", (event) => {
      const adjudicateBtn = event.target.closest("[data-review-event]");
      if (adjudicateBtn) { openReviewModal(Number(adjudicateBtn.dataset.reviewEvent)); return; }
      const entityBtn = event.target.closest("[data-review-entity]");
      if (entityBtn) viewHotAlertEntity(Number(entityBtn.dataset.reviewEntity));
      const deleteBtn = event.target.closest("[data-review-delete]");
      if (deleteBtn) deleteReviewEvent(Number(deleteBtn.dataset.reviewDelete));
    });

    $("#reviewTable").addEventListener("change", (event) => {
      const check = event.target.closest("[data-review-check]");
      if (!check) return;
      const id = Number(check.dataset.reviewCheck);
      if (check.checked) state.reviewSelected.add(id);
      else state.reviewSelected.delete(id);
      updateReviewBatchBar();
    });

    $("#reviewArchiveSelectedBtn").addEventListener("click", () => batchReview("archive"));
    $("#reviewDeleteSelectedBtn").addEventListener("click", () => batchReview("delete"));

    $("#hotAlerts").addEventListener("click", (event) => {
      const entityBtn = event.target.closest("[data-alert-entity]");
      if (entityBtn) { viewHotAlertEntity(Number(entityBtn.dataset.alertEntity)); return; }
      const recollectBtn = event.target.closest("[data-alert-recollect]");
      if (recollectBtn) { recollectHotAlert(Number(recollectBtn.dataset.alertRecollect)); return; }
      const deleteArchiveBtn = event.target.closest("[data-alert-delete-archive]");
      if (deleteArchiveBtn) { deleteHotAlert(Number(deleteArchiveBtn.dataset.alertDeleteArchive), true); return; }
      const deleteBtn = event.target.closest("[data-alert-delete]");
      if (deleteBtn) deleteHotAlert(Number(deleteBtn.dataset.alertDelete), false);
    });

    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      closeLevelModal();
      closeReviewModal();
      closeTokenModal();
      closeEntityEditModal();
      closeEventDetail();
    });
  }

  async function init() {
    bindEvents();
    updateAuthPill();
    await loadEntities();
    if (state.batchJobId) {
      try {
        const job = await api(`/api/admin/batch-jobs/${state.batchJobId}`);
        renderBatchJob(job);
        if (job.status === "running") pollBatch(state.batchJobId);
      } catch {
        localStorage.removeItem("yqzt_batch_job");
        state.batchJobId = null;
      }
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
