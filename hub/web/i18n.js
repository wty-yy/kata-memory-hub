// Lightweight zero-dependency i18n module (zh-CN / en) for Kata Memory Hub.
// Resolution priority: URL ?lang= -> localStorage -> navigator.language (zh* -> zh-CN, else en).

(function (root) {
  'use strict';

  const SUPPORTED_LOCALES = ['zh-CN', 'en'];
  const LANG_STORAGE_KEY = 'memory_hub_lang';

  const MESSAGES = /* MESSAGES_JSON_START */ {
    "zh-CN": {
      "app.title": "Kata Memory Hub · 私有跨设备对话记忆控制台",

      "auth.title": "Memory Hub 登录",
      "auth.badge": "Admin Token",
      "auth.hint": "非可信来源需提供只读/管理权限 Admin Token",
      "auth.placeholder": "mh_adm_...",
      "auth.connect": "连接",
      "auth.errWriteOnly": "当前 Token 为只写权限，请输入 Admin Token",
      "auth.errRequired": "请输入 Admin Token 以访问 Memory Hub",

      "topbar.brandTitle": "回到总览",
      "topbar.connTitle": "服务端连接状态",
      "topbar.connLive": "实时同步",
      "topbar.connTrusted": "可信内网直连",
      "topbar.updatedPlaceholder": "更新 --:--",
      "topbar.updatedAt": "更新 {time}",
      "topbar.kpisAria": "关键指标",
      "topbar.todayChipTitle": "点击定位到今日新增明细",
      "topbar.kpiTodayTurns": "今日轮次",
      "topbar.kpiTodayConvos": "{n} 对话",
      "topbar.kpiTotalConvos": "累计对话",
      "topbar.kpiTotalTurns": "{n} 轮",
      "topbar.kpiActive": "活跃",
      "topbar.kpiDevices": "设备",
      "topbar.navAria": "主视图切换",
      "topbar.navOverview": "总览",
      "topbar.navDaily": "每日新增",
      "topbar.navSearch": "全文检索",
      "topbar.navAudit": "设备与流量",
      "topbar.refresh": "刷新",
      "topbar.refreshTitle": "立即刷新实时数据",
      "topbar.langToEnTitle": "切换为英文 (English)",
      "topbar.langToZhTitle": "切换为简体中文",
      "topbar.themeToLightTitle": "切换到亮色模式",
      "topbar.themeToDarkTitle": "切换到暗色模式",
      "topbar.logout": "退出",
      "topbar.logoutTitle": "清除浏览器 Token",

      "filter.device": "设备",
      "filter.allDevices": "全部设备",
      "filter.source": "来源",
      "filter.allSources": "全部工具",
      "filter.cdtPillTitle": "查看 CDT 流量与存储护栏明细",
      "filter.metricAria": "趋势指标",
      "filter.metricTurns": "轮次",
      "filter.metricConvos": "对话",
      "filter.metricIngress": "上传流量",
      "filter.rangeAria": "时间范围",
      "filter.range7d": "7天",
      "filter.range14d": "14天",
      "filter.range30d": "30天",
      "filter.range90d": "90天",

      "heat.title": "贡献热力图",
      "heat.pill": "近一年",
      "heat.sub": "点击小方块查看当日明细",
      "heat.activeSummary": "{n} 个活跃日",
      "heat.kpiActive": "近一年活跃",
      "heat.kpiActiveVal": "{n} 天",
      "heat.kpiAvg": "活跃日均",
      "heat.kpiAvgVal": "{n} 轮",
      "heat.kpiPeak": "单日峰值",
      "heat.palette": "配色",
      "heat.paletteAria": "热力图配色",
      "heat.paletteCobalt": "蓝色",
      "heat.paletteEmerald": "翠绿",
      "heat.paletteCyan": "青蓝",
      "heat.paletteAmber": "琥珀",
      "heat.low": "少",
      "heat.high": "多",
      "heat.empty": "暂无活跃记录",
      "heat.cellAria": "{day} {n} 轮",
      "heat.weekdayMon": "周一",
      "heat.weekdayWed": "周三",
      "heat.weekdayFri": "周五",
      "heat.tipDate": "{day} 周{wd}",
      "heat.tipTurns": "新增轮次",
      "heat.tipConvos": "活跃对话",
      "heat.tipIngress": "上传流量",

      "trend.titleTurns": "每日新增轮次趋势",
      "trend.titleConvos": "每日活跃对话趋势",
      "trend.titleIngress": "每日上传流量趋势（gzip）",
      "trend.totalTurns": "合计 {n} 轮",
      "trend.totalConvos": "累计 {n} 场次",
      "trend.totalIngress": "合计 {bytes}",
      "trend.tipTurns": "新增轮次",
      "trend.tipConvos": "活跃对话",
      "trend.tipArtifacts": "方案文档",
      "trend.tipIngress": "上传流量",

      "digest.overviewPrefix": "单日新增明细 · ",
      "digest.prevDay": "前一天",
      "digest.nextDay": "后一天",
      "digest.pickDay": "选择日期",
      "digest.convos": "对话",
      "digest.userTurns": "用户提问",
      "digest.assistantTurns": "助手回复",
      "digest.docsAndErrors": "文档 · 报错",
      "digest.empty": "该日期暂无归档对话",
      "digest.colConvo": "对话与工作区",
      "digest.colDeviceTool": "设备 / 工具",
      "digest.colUA": "U / A",
      "digest.colTime": "时间",
      "digest.docBadgeOne": "{n} 文档",
      "digest.docBadge": "{n} 文档",
      "digest.subtaskTag": "子任务",
      "digest.bgConvoWorkspace": "{ws} 后台对话 ({id})",
      "digest.bgConvoGeneric": "后台同步任务 ({id})",

      "dist.title": "工具与设备分布",
      "dist.rangePill": "近 {days} 天",
      "dist.donutAria": "工具分布环形图",
      "dist.donutLabel": "轮次",
      "dist.noData": "暂无数据",
      "dist.deviceTitle": "各设备活跃度（所选范围）",
      "dist.deviceMeta": "{turns} 轮 · {convos} 对话",
      "dist.deviceEmpty": "所选范围暂无活跃设备",

      "cdt.title": "CDT 流量与存储护栏",
      "cdt.statusOk": "CDT 安全余量充足",
      "cdt.statusOkShort": "CDT 正常",
      "cdt.statusWarn": "CDT 预警 (>5 GB)",
      "cdt.statusWarnShort": "CDT 预警",
      "cdt.statusBlocked": "CDT 已熔断",
      "cdt.statusBlockedShort": "CDT 熔断",
      "cdt.topPillOut": "{status} · 出 {bytes}",
      "cdt.egressLabel": "本月 CDT 出方向（{limit} 熔断）",
      "cdt.egressSub": "今日 {today} · 限额 {limit}",
      "cdt.ingressLabel": "本月入方向（多端上传 · 免费）",
      "cdt.ingressToday": "今日 {today}",
      "cdt.ingressSub": "今日原文 {raw} · 日上限 {limit}",
      "cdt.diskLabel": "SQLite 磁盘占用（上限 {limit}）",
      "cdt.diskSub": "剩余 {rem} / {limit}",

      "devices.title": "接入设备状态",
      "devices.count": "{n} 台设备",
      "devices.sub": "增量偏移同步 · 共享节点 write_only 只写隔离",
      "devices.artifactsMeta": "累计 {n} 份方案文档",
      "devices.colDevice": "设备",
      "devices.colRole": "权限",
      "devices.colStatus": "状态",
      "devices.colConvos": "对话",
      "devices.colTurns": "轮次",
      "devices.colTodayUp": "今日上传",
      "devices.colMonthUp": "本月上传",
      "devices.statusOnline": "同步正常",
      "devices.empty": "等待设备首次同步…",

      "daily.titlePrefix": "按日期浏览新增对话 · ",
      "daily.sub": "与每日摘要接口同源",
      "daily.pickDateAria": "选择查询日期",
      "daily.queryBtn": "查询",

      "search.title": "跨设备全文检索（SQLite FTS5 Trigram）",
      "search.sub": "支持中文子串、英文关键词、文件名与命令",
      "search.placeholder": "输入关键词，例如：EasyTier、FTS5、CUDA OOM、deployment...",
      "search.fromAria": "起始日期",
      "search.toAria": "结束日期",
      "search.btn": "搜索",
      "search.initialEmpty": "输入关键词并按回车开始检索全设备对话记忆",
      "search.meta": "关键词 “{q}” 共命中 {count} 条记录",
      "search.noHits": "未找到匹配内容",
      "search.colDateDev": "日期 / 设备",
      "search.colMatch": "对话与命中摘要",
      "search.colRole": "角色",
      "search.untitledConvo": "对话 {id}",
      "search.toolFallback": "命中工具调用 / 结构化字段{ws} · 点击展开对话",

      "audit.cdtTitle": "CDT 流量与存储护栏详情",
      "audit.cdtSub": "入方向免费；出方向受月度配额约束，内置硬熔断保护",
      "audit.devicesTitle": "设备列表与上传计量",
      "audit.devicesSub": "按服务端实收 HTTP 请求体统计（gzip 后）",
      "audit.batchesTitle": "近 20 次同步批次审计日志",
      "audit.batchesSub": "透明记录增量新增、幂等跳过与 gzip 压缩比",
      "audit.colTime": "时间 (CST)",
      "audit.colDevice": "设备",
      "audit.colWire": "压缩流量",
      "audit.colRaw": "原文字节",
      "audit.colRatio": "压缩比",
      "audit.colDelta": "新增 / 跳过",
      "audit.colDocs": "文档",
      "audit.colStatus": "状态",
      "audit.batchesEmpty": "暂无同步批次记录",

      "drawer.closeAria": "关闭抽屉",
      "drawer.close": "关闭 ✕",
      "drawer.turnsCount": "{n} 轮",
      "drawer.empty": "无轮次记录",

      "time.neverSynced": "从未同步",
      "time.secondsAgo": "{n} 秒前",
      "time.minutesAgo": "{n} 分钟前",
      "time.hoursAgo": "{n} 小时前",
      "time.daysAgo": "{n} 天前",

      "footer.brand": "Kata Memory Hub",
      "footer.meta": "私有内网 · SQLite WAL + FTS5 · Asia/Shanghai"
    },
    "en": {
      "app.title": "Kata Memory Hub · Private Multi-Device AI Conversation Console",

      "auth.title": "Memory Hub Sign In",
      "auth.badge": "Admin Token",
      "auth.hint": "Provide an Admin Token with read access from untrusted networks",
      "auth.placeholder": "mh_adm_...",
      "auth.connect": "Connect",
      "auth.errWriteOnly": "This token has write_only scope; enter an Admin Token",
      "auth.errRequired": "Enter an Admin Token to access Memory Hub",

      "topbar.brandTitle": "Back to Overview",
      "topbar.connTitle": "Server connection status",
      "topbar.connLive": "Live Sync",
      "topbar.connTrusted": "Trusted LAN",
      "topbar.updatedPlaceholder": "Updated --:--",
      "topbar.updatedAt": "Updated {time}",
      "topbar.kpisAria": "Key metrics",
      "topbar.todayChipTitle": "Jump to today's archived conversations",
      "topbar.kpiTodayTurns": "Today",
      "topbar.kpiTodayConvos": "{n} convos",
      "topbar.kpiTotalConvos": "Convos",
      "topbar.kpiTotalTurns": "{n} turns",
      "topbar.kpiActive": "Active",
      "topbar.kpiDevices": "Devices",
      "topbar.navAria": "Primary views",
      "topbar.navOverview": "Overview",
      "topbar.navDaily": "Daily",
      "topbar.navSearch": "Search",
      "topbar.navAudit": "Audit",
      "topbar.refresh": "Refresh",
      "topbar.refreshTitle": "Refresh live telemetry now",
      "topbar.langToEnTitle": "Switch to English",
      "topbar.langToZhTitle": "Switch to Simplified Chinese (中文)",
      "topbar.themeToLightTitle": "Switch to light mode",
      "topbar.themeToDarkTitle": "Switch to dark mode",
      "topbar.logout": "Sign out",
      "topbar.logoutTitle": "Clear stored browser token",

      "filter.device": "Device",
      "filter.allDevices": "All devices",
      "filter.source": "Source",
      "filter.allSources": "All tools",
      "filter.cdtPillTitle": "Inspect CDT traffic & storage guardrails",
      "filter.metricAria": "Trend metric",
      "filter.metricTurns": "Turns",
      "filter.metricConvos": "Convos",
      "filter.metricIngress": "Ingress",
      "filter.rangeAria": "Time range",
      "filter.range7d": "7d",
      "filter.range14d": "14d",
      "filter.range30d": "30d",
      "filter.range90d": "90d",

      "heat.title": "Activity Heatmap",
      "heat.pill": "1 Year",
      "heat.sub": "Click any square to inspect that day",
      "heat.activeSummary": "{n} active days",
      "heat.kpiActive": "Active (1y)",
      "heat.kpiActiveVal": "{n}d",
      "heat.kpiAvg": "Active Day Avg",
      "heat.kpiAvgVal": "{n} turns",
      "heat.kpiPeak": "Peak Day",
      "heat.palette": "Palette",
      "heat.paletteAria": "Heatmap color palette",
      "heat.paletteCobalt": "Cobalt",
      "heat.paletteEmerald": "Emerald",
      "heat.paletteCyan": "Cyan",
      "heat.paletteAmber": "Amber",
      "heat.low": "Low",
      "heat.high": "High",
      "heat.empty": "No activity recorded",
      "heat.cellAria": "{day}: {n} turns",
      "heat.weekdayMon": "Mon",
      "heat.weekdayWed": "Wed",
      "heat.weekdayFri": "Fri",
      "heat.tipDate": "{day} ({wd})",
      "heat.tipTurns": "New turns",
      "heat.tipConvos": "Active convos",
      "heat.tipIngress": "Ingress wire",

      "trend.titleTurns": "Daily Turns Trend",
      "trend.titleConvos": "Daily Conversations Trend",
      "trend.titleIngress": "Daily Ingress Trend (gzip)",
      "trend.totalTurns": "Total {n} turns",
      "trend.totalConvos": "Total {n} sessions",
      "trend.totalIngress": "Total {bytes}",
      "trend.tipTurns": "New turns",
      "trend.tipConvos": "Active convos",
      "trend.tipArtifacts": "Artifacts",
      "trend.tipIngress": "Ingress wire",

      "digest.overviewPrefix": "Daily Digest · ",
      "digest.prevDay": "Previous day",
      "digest.nextDay": "Next day",
      "digest.pickDay": "Select date",
      "digest.convos": "Convos",
      "digest.userTurns": "User",
      "digest.assistantTurns": "Assistant",
      "digest.docsAndErrors": "Docs · Errors",
      "digest.empty": "No archived conversations on this date",
      "digest.colConvo": "Conversation & Workspace",
      "digest.colDeviceTool": "Device / Tool",
      "digest.colUA": "U / A",
      "digest.colTime": "Time",
      "digest.docBadgeOne": "{n} doc",
      "digest.docBadge": "{n} docs",
      "digest.subtaskTag": "Subtask",
      "digest.bgConvoWorkspace": "{ws} background session ({id})",
      "digest.bgConvoGeneric": "Background sync session ({id})",

      "dist.title": "Tool & Device Breakdown",
      "dist.rangePill": "Last {days}d",
      "dist.donutAria": "Tool distribution donut chart",
      "dist.donutLabel": "TURNS",
      "dist.noData": "No data",
      "dist.deviceTitle": "Device Activity (selected range)",
      "dist.deviceMeta": "{turns} turns · {convos} convos",
      "dist.deviceEmpty": "No active devices in selected range",

      "cdt.title": "CDT Traffic & Storage Guardrails",
      "cdt.statusOk": "CDT Headroom Healthy",
      "cdt.statusOkShort": "CDT OK",
      "cdt.statusWarn": "CDT Warning (>5 GB)",
      "cdt.statusWarnShort": "CDT Warn",
      "cdt.statusBlocked": "CDT Blocked",
      "cdt.statusBlockedShort": "CDT Cap",
      "cdt.topPillOut": "{status} · Out {bytes}",
      "cdt.egressLabel": "Monthly CDT Egress ({limit} hard cap)",
      "cdt.egressSub": "Today {today} · Cap {limit}",
      "cdt.ingressLabel": "Monthly Ingress (multi-device · free)",
      "cdt.ingressToday": "Today {today}",
      "cdt.ingressSub": "Today raw {raw} · Daily cap {limit}",
      "cdt.diskLabel": "SQLite Storage ({limit} cap)",
      "cdt.diskSub": "Free {rem} / {limit}",

      "devices.title": "Connected Devices",
      "devices.count": "{n} devices",
      "devices.sub": "Incremental byte-offset sync · write_only isolation for shared nodes",
      "devices.artifactsMeta": "{n} total artifacts",
      "devices.colDevice": "Device",
      "devices.colRole": "Role",
      "devices.colStatus": "Status",
      "devices.colConvos": "Convos",
      "devices.colTurns": "Turns",
      "devices.colTodayUp": "Today Up",
      "devices.colMonthUp": "Month Up",
      "devices.statusOnline": "Synced",
      "devices.empty": "Waiting for first device sync…",

      "daily.titlePrefix": "Browse Daily Conversations · ",
      "daily.sub": "Backed by the daily digest API",
      "daily.pickDateAria": "Select date",
      "daily.queryBtn": "Load",

      "search.title": "Cross-Device Full-Text Search (SQLite FTS5 Trigram)",
      "search.sub": "Supports CJK substrings, English keywords, file paths, and commands",
      "search.placeholder": "Enter keywords, e.g. EasyTier, FTS5, CUDA OOM, deployment...",
      "search.fromAria": "Start date",
      "search.toAria": "End date",
      "search.btn": "Search",
      "search.initialEmpty": "Enter keywords and press Enter to search across all synced devices",
      "search.meta": "Query “{q}” matched {count} records",
      "search.noHits": "No matching records found",
      "search.colDateDev": "Date / Device",
      "search.colMatch": "Conversation & Matched Snippet",
      "search.colRole": "Role",
      "search.untitledConvo": "Conversation {id}",
      "search.toolFallback": "Matched tool call / structured field{ws} · click to open",

      "audit.cdtTitle": "CDT Traffic & Storage Guardrails",
      "audit.cdtSub": "Ingress is unmetered; monthly egress enforces warning and hard circuit-breaker limits",
      "audit.devicesTitle": "Devices & Upload Metering",
      "audit.devicesSub": "Measured from compressed HTTP request bodies received by the hub",
      "audit.batchesTitle": "Last 20 Sync Batches",
      "audit.batchesSub": "Incremental inserts, idempotent skips, and gzip compression ratios",
      "audit.colTime": "Time (CST)",
      "audit.colDevice": "Device",
      "audit.colWire": "Wire",
      "audit.colRaw": "Raw",
      "audit.colRatio": "Ratio",
      "audit.colDelta": "Inserted / Skipped",
      "audit.colDocs": "Docs",
      "audit.colStatus": "Status",
      "audit.batchesEmpty": "No sync batches recorded yet",

      "drawer.closeAria": "Close drawer",
      "drawer.close": "Close ✕",
      "drawer.turnsCount": "{n} turns",
      "drawer.empty": "No turns recorded",

      "time.neverSynced": "Never synced",
      "time.secondsAgo": "{n}s ago",
      "time.minutesAgo": "{n}m ago",
      "time.hoursAgo": "{n}h ago",
      "time.daysAgo": "{n}d ago",

      "footer.brand": "Kata Memory Hub",
      "footer.meta": "Private Mesh · SQLite WAL + FTS5 · Asia/Shanghai"
    }
  } /* MESSAGES_JSON_END */;

  const EN_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const EN_WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const ZH_WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六'];

  let currentLang = 'en';

  function normalizeLocale(raw) {
    if (raw === null || raw === undefined) return null;
    const val = String(raw).trim().toLowerCase().replace(/_/g, '-');
    if (!val) return null;
    if (val === 'zh' || val.startsWith('zh-')) return 'zh-CN';
    if (val === 'en' || val.startsWith('en-')) return 'en';
    return null;
  }

  function resolveLocale(opts) {
    const { search = '', stored = null, navigatorLang = '' } = opts || {};
    if (typeof search === 'string' && search.trim()) {
      try {
        const qs = search.startsWith('?') ? search.slice(1) : search;
        const params = new URLSearchParams(qs);
        const fromUrl = normalizeLocale(params.get('lang'));
        if (fromUrl) return fromUrl;
      } catch (_) {}
    }
    const fromStorage = normalizeLocale(stored);
    if (fromStorage) return fromStorage;

    const nav = String(navigatorLang || '').trim().toLowerCase().replace(/_/g, '-');
    if (nav === 'zh' || nav.startsWith('zh-')) return 'zh-CN';
    return 'en';
  }

  function initLang() {
    let stored = null;
    try {
      stored = typeof localStorage !== 'undefined' ? localStorage.getItem(LANG_STORAGE_KEY) : null;
    } catch (_) {}
    const search = typeof window !== 'undefined' && window.location ? window.location.search : '';
    const navLang = typeof navigator !== 'undefined'
      ? (navigator.languages && navigator.languages[0]) || navigator.language || ''
      : '';
    currentLang = resolveLocale({ search, stored, navigatorLang: navLang });
    if (typeof document !== 'undefined') {
      document.documentElement.lang = currentLang;
      document.title = t('app.title');
    }
    return currentLang;
  }

  function getLang() {
    return currentLang;
  }

  function setLang(nextLang, opts) {
    const { persist = false, syncUrl = false } = opts || {};
    currentLang = normalizeLocale(nextLang) || 'en';
    if (persist && typeof localStorage !== 'undefined') {
      try { localStorage.setItem(LANG_STORAGE_KEY, currentLang); } catch (_) {}
    }
    if (syncUrl && typeof window !== 'undefined' && window.history && window.history.replaceState) {
      try {
        const url = new URL(window.location.href);
        if (url.searchParams.has('lang')) {
          url.searchParams.set('lang', currentLang);
          window.history.replaceState(null, '', url.toString());
        }
      } catch (_) {}
    }
    if (typeof document !== 'undefined') {
      document.documentElement.lang = currentLang;
      document.title = t('app.title');
    }
    return currentLang;
  }

  function t(key, params, lang) {
    const locale = normalizeLocale(lang) || currentLang || 'en';
    const dict = MESSAGES[locale] || MESSAGES.en;
    let template = Object.prototype.hasOwnProperty.call(dict, key)
      ? dict[key]
      : Object.prototype.hasOwnProperty.call(MESSAGES.en, key)
        ? MESSAGES.en[key]
        : Object.prototype.hasOwnProperty.call(MESSAGES['zh-CN'], key)
          ? MESSAGES['zh-CN'][key]
          : String(key);

    if (params && typeof params === 'object') {
      template = template.replace(/\{([a-zA-Z0-9_]+)\}/g, function (_, name) {
        if (Object.prototype.hasOwnProperty.call(params, name) && params[name] !== undefined && params[name] !== null) {
          return String(params[name]);
        }
        return '';
      });
    }
    return template;
  }

  function applyDomI18n(docRoot) {
    const target = docRoot || (typeof document !== 'undefined' ? document : null);
    if (!target) return;
    if (typeof document !== 'undefined') {
      document.documentElement.lang = currentLang;
      document.title = t('app.title');
    }
    target.querySelectorAll('[data-i18n]').forEach(function (el) {
      const key = el.getAttribute('data-i18n');
      if (key) el.textContent = t(key);
    });
    target.querySelectorAll('[data-i18n-title]').forEach(function (el) {
      const key = el.getAttribute('data-i18n-title');
      if (key) el.title = t(key);
    });
    target.querySelectorAll('[data-i18n-aria-label]').forEach(function (el) {
      const key = el.getAttribute('data-i18n-aria-label');
      if (key) el.setAttribute('aria-label', t(key));
    });
    target.querySelectorAll('[data-i18n-placeholder]').forEach(function (el) {
      const key = el.getAttribute('data-i18n-placeholder');
      if (key) el.setAttribute('placeholder', t(key));
    });
  }

  function formatMonthShort(month1To12, lang) {
    const locale = normalizeLocale(lang) || currentLang;
    const idx = Math.max(1, Math.min(12, Number(month1To12) || 1));
    return locale === 'zh-CN' ? `${idx}月` : EN_MONTHS[idx - 1];
  }

  function formatWeekdayShort(dow0Sun, lang) {
    const locale = normalizeLocale(lang) || currentLang;
    const idx = ((Number(dow0Sun) || 0) % 7 + 7) % 7;
    return locale === 'zh-CN' ? ZH_WEEKDAYS[idx] : EN_WEEKDAYS[idx];
  }

  function formatDayHeading(dayStr, lang) {
    if (!dayStr) return '—';
    const locale = normalizeLocale(lang) || currentLang;
    const parts = String(dayStr).split('-').map(Number);
    if (parts.length !== 3 || parts.some(isNaN)) return String(dayStr);
    const [y, m, d] = parts;
    const dow = new Date(Date.UTC(y, m - 1, d)).getUTCDay();
    if (locale === 'zh-CN') {
      return `${y}年${m}月${d}日 星期${ZH_WEEKDAYS[dow]}`;
    }
    return `${EN_WEEKDAYS[dow]}, ${EN_MONTHS[m - 1]} ${d}, ${y}`;
  }

  function formatRelTime(iso, lang) {
    if (!iso) return t('time.neverSynced', null, lang);
    const diffSec = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 1000));
    if (diffSec < 60) return t('time.secondsAgo', { n: diffSec }, lang);
    if (diffSec < 3600) return t('time.minutesAgo', { n: Math.floor(diffSec / 60) }, lang);
    if (diffSec < 86400) return t('time.hoursAgo', { n: Math.floor(diffSec / 3600) }, lang);
    return t('time.daysAgo', { n: Math.floor(diffSec / 86400) }, lang);
  }

  const api = {
    SUPPORTED_LOCALES,
    LANG_STORAGE_KEY,
    MESSAGES,
    normalizeLocale,
    resolveLocale,
    initLang,
    getLang,
    setLang,
    t,
    applyDomI18n,
    formatMonthShort,
    formatWeekdayShort,
    formatDayHeading,
    formatRelTime,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  } else {
    root.MemoryHubI18n = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : window);
