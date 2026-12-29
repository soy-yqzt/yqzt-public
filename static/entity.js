(() => {
  "use strict";

  const LEVEL_LABEL = { red: "红·重大", orange: "橙·较大", yellow: "黄·关注", blue: "蓝·常规" };
  const LEVEL_SHORT = { red: "红色", orange: "橙色", yellow: "黄色", blue: "蓝色" };
  const CATEGORY_LABEL = { celebrity: "艺人 / 名人", sports: "体育明星", ip: "知名 IP", show: "节目 / 剧集" };
  const STATUS_CLASS = {
    VERIFIED_AVAILABLE: "status-verified_available",
    RELATED_ONLY: "status-related",
    VERIFIED_NONE: "status-verified_none",
    VERIFIED_REMOVED: "status-verified_removed",
    UNVERIFIED: "status-unverified",
    PENDING: "status-pending",
  };
  const RED_FLAG_LABEL = {
    R1: "境内司法判决有罪",
    R2: "境内行政处罚",
    R3: "政治立场实锤 + 平台下架",
    R4: "辱华 / 歧视内容 + 官媒点名",
    R5: "官媒点名 + 行业抵制 + 平台下架",
    R6: "纪检监察通报严重违纪违法",
  };

  const $ = (sel, root = document) => root.querySelector(sel);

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

  function levelBadge(level) {
    const cls = ["red", "orange", "yellow", "blue"].includes(level) ? level : "none";
    return `<span class="level-badge level-${cls}">${esc(LEVEL_LABEL[level] || "未定级")}</span>`;
  }

  function safeHref(url) {
    const value = String(url || "").trim();
    return /^https?:\/\//i.test(value) ? value : "";
  }

  function entityId() {
    const match = location.pathname.match(/\/entity\/(\d+)/);
    return match ? Number(match[1]) : 0;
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

  function renderEventCard(event) {
    const docs = event.documents || [];
    const primary = docs[0] || {};
    const basis = event.level_basis || [];
    const tags = event.tags || [];
    const redFlag = event.red_flag
      ? `<span class="badge badge-tainted">${esc(RED_FLAG_LABEL[event.red_flag] || event.red_flag)}</span>`
      : "";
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

    const badges = [];
    if (event.eval_status === "pending_review") badges.push('<span class="badge badge-pending">待复核</span>');
    if (event.cleared) badges.push('<span class="badge badge-cleared">已澄清 / 胜诉</span>');
    if (event.tainted) badges.push('<span class="badge badge-tainted">高风险标记</span>');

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
              ${badges.join("")}
              ${redFlag}
              <span>${docs.length || event.source_count || 0} 个信源</span>
            </div>
          </div>
        </div>
        ${summary ? `<p class="event-summary">${esc(truncate(summary))}</p>` : ""}
        ${tags.length ? `<div class="tag-row">${tags.map((tag) => `<span class="tag accent">${esc(tag)}</span>`).join("")}</div>` : ""}
        <details class="basis-box" ${["red", "orange"].includes(event.level) ? "open" : ""}>
          <summary>定级依据（${basis.length}）</summary>
          ${basisHTML}
        </details>
        ${docsHTML}
      </article>
    `;
  }

  function renderDetail(detail) {
    const root = $("#archive");
    const badges = [];
    if (detail.eval_status === "pending_review") badges.push('<span class="badge badge-pending">风险待复核</span>');
    if (detail.cleared) badges.push('<span class="badge badge-cleared">已澄清</span>');
    if (detail.tainted) badges.push('<span class="badge badge-tainted">劣迹</span>');

    const basisCount = (detail.events || []).reduce((sum, e) => sum + (e.level_basis || []).length, 0);
    const pendingBanner = detail.eval_status === "pending_review"
      ? `<div class="pending-banner">该档案的红色 / 橙色等级缺少可核实依据，已进入待复核队列；访客端显示“风险待复核”。</div>`
      : "";

    const platformHTML = (detail.platforms || []).map((p) => {
      const samples = (p.samples || []).slice(0, 2);
      return `
      <div class="platform-card">
        <div class="platform-top">
          <span class="platform-name">${esc(p.name)}</span>
          <span class="status-dot ${STATUS_CLASS[p.status] || "status-unverified"}">${esc(p.statusLabel)}</span>
        </div>
        <div class="platform-note">${esc(p.note || "尚未查询平台在线情况。")}</div>
        ${samples.length
          ? `<div class="platform-samples">${samples.map((s) => `<span>${esc(s)}</span>`).join("")}</div>`
          : ""}
        <div class="platform-actions">
          <a class="btn btn-ghost" href="${esc(p.url)}" target="_blank" rel="noopener">去平台查询</a>
        </div>
      </div>`;
    }).join("");

    const events = detail.events || [];
    const eventsHTML = events.length
      ? `<div class="timeline">${events.map(renderEventCard).join("")}</div>`
      : `<div class="panel" style="text-align:center;color:var(--muted);padding:34px 18px;">
          本轮未检索到明确负面舆情，可回到首页点击「更新收录」重试。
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

    document.title = `${detail.name} · 实体档案 · 舆情侦探`;
    $("#archiveTitle").textContent = detail.name;
    $("#archiveLevelPill").textContent = `${LEVEL_SHORT[detail.overall_level] || "未定级"} · 规则 ${detail.ruleVersion || ""}`;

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
              规则版本 ${esc(detail.ruleVersion || "")} ·
              最近收录 ${formatTime(detail.last_collected_at)}
            </p>
            <div class="badge-row">${badges.join("")}</div>
          </div>
          <div class="entity-actions">
            <a class="btn btn-primary" href="/">返回首页更新收录</a>
          </div>
        </div>
        <div class="metric-row">
          <div class="metric"><span>舆情事件</span><strong>${events.length}</strong></div>
          <div class="metric"><span>最高等级</span><strong>${esc(LEVEL_SHORT[detail.overall_level] || "蓝色")}</strong></div>
          <div class="metric"><span>定级依据</span><strong>${basisCount}</strong></div>
          <div class="metric"><span>最近证据日期</span><strong>${esc(detail.evidence_at || "—")}</strong></div>
        </div>
        ${riskProfileHTML(detail.riskProfile)}
        ${pendingBanner}
      </section>

      <section class="section">
        <div class="section-head"><h3>平台在线情况</h3><span class="hint">自动查询结果仅代表“可检索到内容”，不直接等同于版权作品在架</span></div>
        <div class="platform-grid">${platformHTML}</div>
      </section>

      <section class="section">
        <div class="section-head"><h3>舆情时间线</h3><span class="hint">同一事件已聚合，主信源优先展示权威版本</span></div>
        ${eventsHTML}
      </section>

      ${logsHTML}
    `;
  }

  async function load() {
    const id = entityId();
    if (!id) {
      $("#archive").innerHTML = `<div class="empty-state">
        <h2>缺少实体编号</h2>
        <p>请从首页「已建档实体」点击卡片进入档案。</p>
        <p><a class="btn btn-primary" href="/">返回首页</a></p>
      </div>`;
      return;
    }
    try {
      const res = await fetch(`/api/entities/${id}`, { headers: { Accept: "application/json" } });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `档案加载失败（HTTP ${res.status}）`);
      }
      renderDetail(await res.json());
    } catch (err) {
      $("#archive").innerHTML = `<div class="empty-state">
        <h2>档案加载失败</h2>
        <p>${esc(err.message || "请稍后重试")}</p>
        <p><a class="btn btn-primary" href="/">返回首页</a></p>
      </div>`;
    }
  }

  load();
})();
