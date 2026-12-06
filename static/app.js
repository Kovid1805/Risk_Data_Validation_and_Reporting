/* Risk Data Validation & Reporting — Distinct Carbon-Teal Terminal Frontend */

const state = {
  metadata: null,
  dashboard: null,
  selectedDate: null,
  assetClass: "ALL",
  threshold: 10.0,
  runId: null,
  trendTarget: "PORTFOLIO",
  concDim: "COUNTERPARTY",
  moveStatusFilter: "ALL",
  limitStatusFilter: "ALL",
  exposureSearch: "",
  activeCheckId: null,
  drawerPage: 1,
  drawerTotalPages: 1,
  user: null,
};

const TAB_TITLES = {
  overview: "Executive Pulse",
  dq: "QA Gate & Evidence",
  exposure: "Product & DoD Matrix",
  limits: "Limits & Counterparties",
  admin: "Rules & Admin",
};

const ASSET_COLORS = {
  Equities: "#14b8a6",
  "Fixed Income": "#eab308",
  FX: "#60a5fa",
  Commodities: "#f43f5e",
};

const fmtMoney = (v) => {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return Number(v).toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  });
};

const fmtMoney2 = (v) => {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return Number(v).toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
};

const fmtCompact = (v) => {
  if (v === null || v === undefined) return "--";
  const n = Number(v);
  const sign = n < 0 ? "-" : "";
  const abs = Math.abs(n);
  if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(2)}M`;
  if (abs >= 1e3) return `${sign}$${(abs / 1e3).toFixed(1)}K`;
  return `${sign}$${abs.toFixed(0)}`;
};

const fmtSignedPct = (v) => {
  if (v === null || v === undefined) return "N/A";
  const n = Number(v);
  return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
};

const esc = (str) =>
  String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");

function tagClass(status) {
  const s = String(status || "").toUpperCase();
  if (s === "PASS" || s === "OK") return "ok";
  if (s === "WARNING") return "warning";
  if (s === "FAIL" || s === "BREACH" || s === "ALERT" || s === "CRITICAL") return "fail";
  return "neutral";
}

const STATIC_SCENARIOS = {};
let staticScenario = "dirty";
let STATIC_CACHE = {};

async function loadStaticBundles(scenario = staticScenario) {
  const key = scenario === "clean" ? "clean" : "dirty";
  staticScenario = key;
  if (STATIC_SCENARIOS[key]) {
    STATIC_CACHE = STATIC_SCENARIOS[key];
    return;
  }
  const baseDir = key === "clean" ? "static/demo_data_clean" : "static/demo_data";
  const names = [
    "metadata",
    "dashboard",
    "dq_drilldowns",
    "product_trends",
    "admin_rules",
    "dq_trends",
    "product_day_series",
  ];
  const entries = await Promise.all(
    names.map(async (n) => {
      const r = await fetch(`${baseDir}/${n}.json`);
      if (!r.ok) {
        throw new Error(`Failed to load static bundle ${baseDir}/${n}.json`);
      }
      return [n, await r.json()];
    })
  );
  const bundle = Object.fromEntries(entries);
  bundle.ready = true;
  STATIC_SCENARIOS[key] = bundle;
  STATIC_CACHE = bundle;
  document.querySelectorAll('#export-dropdown a[href*="/exports/"]').forEach((a) => {
    const href = a.getAttribute("href") || "";
    const file = href.split("/").pop();
    a.setAttribute("href", `${baseDir}/exports/${file}`);
  });
}

function buildStaticDashboard(urlStr) {
  const u = new URL(urlStr, window.location.origin);
  const base = JSON.parse(JSON.stringify(STATIC_CACHE.dashboard));
  const reqDate = u.searchParams.get("as_of_date") || base.filters.as_of_date;
  const reqAc = u.searchParams.get("asset_class") || "ALL";
  const reqTh = Number(u.searchParams.get("threshold") ?? base.filters.threshold ?? 10.0);

  const series = STATIC_CACHE.product_day_series || [];
  const dates = Array.from(new Set(series.map((r) => r.as_of_date))).sort();
  const selIdx = dates.indexOf(reqDate);
  const prevDate = selIdx > 0 ? dates[selIdx - 1] : null;

  const filterAc = (r) => reqAc === "ALL" || r.asset_class === reqAc;
  const currRows = series.filter((r) => r.as_of_date === reqDate && filterAc(r));
  const prevMap = new Map(
    (prevDate ? series.filter((r) => r.as_of_date === prevDate && filterAc(r)) : []).map((r) => [r.product_id, r])
  );

  // Recompute DoD rows for selected date/asset_class/threshold
  const dodRows = currRows
    .map((r) => {
      const prev = prevMap.get(r.product_id);
      const currExp = Number(r.total_exposure || 0);
      const priorExp = prev ? Number(prev.total_exposure || 0) : null;
      const absChg = priorExp !== null ? Number((currExp - priorExp).toFixed(2)) : null;
      const pctChg = priorExp !== null && priorExp > 0 ? Number((((currExp - priorExp) * 100) / priorExp).toFixed(2)) : null;
      const prodHist = series.filter((x) => x.product_id === r.product_id && x.as_of_date <= reqDate).slice(-5);
      const avg5 = prodHist.length ? prodHist.reduce((a, b) => a + Number(b.total_exposure), 0) / prodHist.length : currExp;
      const max5 = prodHist.length ? Math.max(...prodHist.map((b) => Number(b.total_exposure))) : currExp;
      const moveStatus = pctChg !== null && Math.abs(pctChg) > reqTh ? "ALERT" : "OK";
      return {
        as_of_date: r.as_of_date,
        product_id: r.product_id,
        product_name: r.product_name,
        asset_class: r.asset_class,
        product_currency: r.product_currency,
        base_currency: base.filters.base_currency || "USD",
        current_exposure: currExp,
        prior_exposure: priorExp,
        abs_change: absChg,
        pct_change: pctChg,
        threshold_pct: reqTh,
        move_status: moveStatus,
        rolling_5d_avg: Number(avg5.toFixed(2)),
        rolling_5d_max: Number(max5.toFixed(2)),
      };
    })
    .sort((a, b) => Math.abs(b.abs_change || 0) - Math.abs(a.abs_change || 0));

  const topMovers = dodRows.filter((r) => r.abs_change !== null).slice(0, 5).map((r, i) => ({ ...r, mover_rank: i + 1 }));
  const totalExp = currRows.reduce((a, b) => a + Number(b.total_exposure || 0), 0);
  const priorTot = Array.from(prevMap.values()).reduce((a, b) => a + Number(b.total_exposure || 0), 0);
  const posCount = currRows.reduce((a, b) => a + Number(b.position_count || 0), 0);

  // Recompute asset class summary matrix for selected slice
  const byAc = new Map();
  currRows.forEach((r) => {
    const cur = byAc.get(r.asset_class) || {
      asset_class: r.asset_class,
      position_count: 0,
      usd_exposure: 0,
      eur_exposure: 0,
      gbp_exposure: 0,
      jpy_exposure: 0,
      chf_exposure: 0,
      other_ccy_exposure: 0,
      total_exposure: 0,
    };
    const e = Number(r.total_exposure || 0);
    cur.position_count += Number(r.position_count || 0);
    cur.total_exposure += e;
    const ccy = (r.product_currency || "").toUpperCase();
    if (ccy === "USD") cur.usd_exposure += e;
    else if (ccy === "EUR") cur.eur_exposure += e;
    else if (ccy === "GBP") cur.gbp_exposure += e;
    else if (ccy === "JPY") cur.jpy_exposure += e;
    else if (ccy === "CHF") cur.chf_exposure += e;
    else cur.other_ccy_exposure += e;
    byAc.set(r.asset_class, cur);
  });
  const matrixRows = Array.from(byAc.values())
    .map((m) => ({
      ...m,
      total_exposure: Number(m.total_exposure.toFixed(2)),
      share_of_total_pct: totalExp > 0 ? Number(((m.total_exposure * 100) / totalExp).toFixed(2)) : 0,
    }))
    .sort((a, b) => b.total_exposure - a.total_exposure);

  // Recompute daily trend for selected asset_class
  const trendMap = new Map();
  series.filter(filterAc).forEach((r) => {
    const cur = trendMap.get(r.as_of_date) || { as_of_date: r.as_of_date, total_exposure: 0, position_count: 0 };
    cur.total_exposure += Number(r.total_exposure || 0);
    cur.position_count += Number(r.position_count || 0);
    trendMap.set(r.as_of_date, cur);
  });
  const trendList = Array.from(trendMap.values()).sort((a, b) => a.as_of_date.localeCompare(b.as_of_date));
  const exposureTrend = trendList.map((pt, idx) => {
    const win = trendList.slice(Math.max(0, idx - 4), idx + 1);
    return {
      ...pt,
      total_exposure: Number(pt.total_exposure.toFixed(2)),
      rolling_5d_avg: Number((win.reduce((a, b) => a + b.total_exposure, 0) / win.length).toFixed(2)),
      rolling_5d_max: Number(Math.max(...win.map((b) => b.total_exposure)).toFixed(2)),
    };
  });

  const limFiltered = (base.limit_utilization || []).filter(filterAc);
  base.filters.as_of_date = reqDate;
  base.filters.asset_class = reqAc;
  base.filters.threshold = reqTh;
  base.kpis.total_exposure = Number(totalExp.toFixed(2));
  base.kpis.selected_position_count = posCount;
  base.kpis.portfolio_dod_abs = prevDate ? Number((totalExp - priorTot).toFixed(2)) : null;
  base.kpis.portfolio_dod_pct = prevDate && priorTot > 0 ? Number((((totalExp - priorTot) * 100) / priorTot).toFixed(2)) : null;
  base.kpis.limit_breach_count = limFiltered.filter((l) => l.limit_status === "BREACH").length;
  base.kpis.limit_warning_count = limFiltered.filter((l) => l.limit_status === "WARNING").length;
  base.kpis.limit_ok_count = limFiltered.filter((l) => l.limit_status === "OK").length;
  base.dod_change = dodRows;
  base.top_movers = topMovers;
  base.assetclass_currency = matrixRows;
  base.exposure_trend = exposureTrend;
  base.limit_utilization = limFiltered;
  return base;
}

async function fetchStaticJSON(url) {
  await loadStaticBundles();
  if (url.startsWith("/api/metadata")) return STATIC_CACHE.metadata;
  if (url.startsWith("/api/dashboard")) return buildStaticDashboard(url);
  if (url.startsWith("/api/admin/rules")) return STATIC_CACHE.admin_rules;
  if (url.startsWith("/api/dq-trends")) return STATIC_CACHE.dq_trends;
  if (url.startsWith("/api/dq-drilldown/")) {
    const u = new URL(url, window.location.origin);
    const cid = u.pathname.split("/").pop();
    const page = Number(u.searchParams.get("page") || 1);
    const pageSize = Number(u.searchParams.get("page_size") || 50);
    const full = STATIC_CACHE.dq_drilldowns[cid] || { check_id: cid, columns: [], rows: [], total_rows: 0 };
    const start = (page - 1) * pageSize;
    const slice = (full.rows || []).slice(start, start + pageSize);
    const total = full.total_rows ?? full.rows.length;
    return {
      ...full,
      rows: slice,
      returned_count: slice.length,
      page,
      page_size: pageSize,
      total_rows: total,
      total_pages: Math.max(1, Math.ceil(total / pageSize)),
    };
  }
  if (url.startsWith("/api/product-trend/")) {
    const pid = decodeURIComponent(url.split("/").pop());
    return STATIC_CACHE.product_trends[pid] || { product_id: pid, series: [] };
  }
  if (url.startsWith("/api/compare-dates")) {
    const u = new URL(url, window.location.origin);
    const da = u.searchParams.get("date_a");
    const db = u.searchParams.get("date_b");
    const series = STATIC_CACHE.product_day_series || [];
    const mapA = new Map(series.filter((r) => r.as_of_date === da).map((r) => [r.product_id, r]));
    const mapB = new Map(series.filter((r) => r.as_of_date === db).map((r) => [r.product_id, r]));
    const pids = Array.from(new Set([...mapA.keys(), ...mapB.keys()])).sort();
    const rows = pids.map((pid) => {
      const a = mapA.get(pid);
      const b = mapB.get(pid);
      const ea = Number(a?.total_exposure || 0);
      const eb = Number(b?.total_exposure || 0);
      return {
        product_id: pid,
        product_name: (a || b).product_name,
        asset_class: (a || b).asset_class,
        exposure_a: ea,
        exposure_b: eb,
        abs_diff: Number((eb - ea).toFixed(2)),
        pct_diff: ea > 0 ? Number((((eb - ea) * 100) / ea).toFixed(2)) : null,
      };
    });
    const totA = rows.reduce((s, r) => s + r.exposure_a, 0);
    const totB = rows.reduce((s, r) => s + r.exposure_b, 0);
    return { date_a: da, date_b: db, total_exposure_a: totA, total_exposure_b: totB, total_diff: totB - totA, rows };
  }
  if (url.startsWith("/api/exceptions/")) {
    return { history: [] };
  }
  if (url === "/api/pipeline/run") {
    return { status: "SUCCEEDED", static_mode: true };
  }
  throw new Error(`Action unavailable in Static GitHub Pages mode (${url})`);
}

async function fetchJSON(url, options = {}) {
  if (window.STATIC_PAGES_MODE) {
    return fetchStaticJSON(url);
  }
  const resp = await fetch(url, options);
  if (resp.status === 401) {
    showLoginModal();
    throw new Error("Authentication required");
  }
  if (!resp.ok) {
    let msg = "";
    try {
      const text = await resp.text();
      try {
        const parsed = JSON.parse(text);
        msg = parsed.detail || text;
      } catch {
        msg = text;
      }
    } catch {
      msg = "";
    }
    throw new Error(msg || `HTTP ${resp.status}`);
  }
  return resp.json();
}

function showLoginModal() {
  ["run-modal", "upload-modal", "publish-modal"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.classList.add("hidden");
  });
  document.getElementById("login-modal").classList.remove("hidden");
}

function applyRbacUI(user) {
  state.user = user;
  const badge = document.getElementById("user-role-badge");
  const logoutBtn = document.getElementById("btn-logout");
  if (!user) {
    badge.classList.add("hidden");
    logoutBtn.classList.add("hidden");
    return;
  }
  badge.textContent = `${user.username} (${user.role})`;
  badge.classList.remove("hidden");
  logoutBtn.classList.remove("hidden");

  const isAnalystPlus = user.role === "Analyst" || user.role === "Admin";
  const isAdmin = user.role === "Admin";
  document.getElementById("btn-open-upload-modal").classList.toggle("hidden", !isAnalystPlus);
  document.getElementById("btn-scan-inbox").classList.toggle("hidden", !isAnalystPlus);
  document.getElementById("btn-open-publish").classList.toggle("hidden", !isAnalystPlus);
  document.querySelectorAll(".rail-link[data-tab='admin']").forEach((el) => {
    el.classList.toggle("hidden", !isAdmin);
  });
}

async function loadMetadata() {
  const meta = await fetchJSON("/api/metadata");
  state.metadata = meta;
  if (!state.selectedDate && meta.latest_date) {
    state.selectedDate = meta.latest_date;
  }
  if (meta.config && meta.config.dod_threshold_pct !== undefined) {
    state.threshold = Number(meta.config.dod_threshold_pct);
  }

  const dateSel = document.getElementById("select-date");
  dateSel.innerHTML = meta.dates
    .map((d) => `<option value="${esc(d)}" ${d === state.selectedDate ? "selected" : ""}>${esc(d)}</option>`)
    .join("");

  const cmpA = document.getElementById("compare-date-a");
  const cmpB = document.getElementById("compare-date-b");
  if (cmpA && cmpB && meta.dates.length) {
    const opts = meta.dates.map((d) => `<option value="${esc(d)}">${esc(d)}</option>`).join("");
    cmpA.innerHTML = opts;
    cmpB.innerHTML = opts;
    cmpB.value = meta.dates[0];
    cmpA.value = meta.dates[Math.min(1, meta.dates.length - 1)];
  }

  const prodSel = document.getElementById("trend-product-select");
  const prevTarget = state.trendTarget;
  prodSel.innerHTML =
    `<option value="PORTFOLIO">All Filtered Portfolio</option>` +
    meta.products
      .map((p) => `<option value="${esc(p.product_id)}">${esc(p.product_id)} &mdash; ${esc(p.product_name)}</option>`)
      .join("");
  prodSel.value = prevTarget;

  const runSel = document.getElementById("select-run-history");
  runSel.innerHTML = meta.runs
    .map((r) => `<option value="${esc(r.run_id)}">${esc(r.run_id)} (${r.pass_count}P / ${r.fail_count}F)</option>`)
    .join("");
  if (state.runId) runSel.value = state.runId;

  syncThresholdUI(state.threshold);
}

function syncThresholdUI(val) {
  document.getElementById("threshold-slider").value = val;
  document.getElementById("threshold-value").textContent = `${Number(val).toFixed(1)}%`;
  document.querySelectorAll("#threshold-presets .preset").forEach((b) => {
    b.classList.toggle("active", Number(b.dataset.th) === Number(val));
  });
}

async function refreshDashboard() {
  const params = new URLSearchParams();
  if (state.selectedDate) params.set("as_of_date", state.selectedDate);
  if (state.assetClass) params.set("asset_class", state.assetClass);
  params.set("threshold", String(state.threshold));
  if (state.runId) params.set("run_id", state.runId);

  state.dashboard = await fetchJSON(`/api/dashboard?${params.toString()}`);
  renderAll();
}

function renderAll() {
  const d = state.dashboard;
  if (!d) return;

  document.querySelectorAll(".selected-date-lbl").forEach((el) => {
    el.textContent = d.filters.as_of_date || "--";
  });
  document.getElementById("active-run-badge").textContent = d.filters.run_id || "--";

  const showDemoBanner = Boolean(d.demo_mode || d.is_synthetic_demo);
  document.getElementById("demo-mode-banner").classList.toggle("hidden", !showDemoBanner);
  const canRunDemo = Boolean(
    d.demo_mode &&
      (window.STATIC_PAGES_MODE || state.user?.role === "Analyst" || state.user?.role === "Admin")
  );
  document.getElementById("btn-open-demo-modal").classList.toggle("hidden", !canRunDemo);

  const pubStatus = d.publication?.publish_status || "DRAFT";
  const pubEl = document.getElementById("publish-pill");
  pubEl.textContent = pubStatus;
  pubEl.className = `tag ${pubStatus === "PUBLISHED" ? "ok" : pubStatus === "PUBLISHED_WITH_WAIVERS" ? "warning" : "neutral"}`;

  renderHeaderAndHero(d);
  renderTrendSection();
  renderDivergingMovers(d.top_movers);
  renderOverviewWatchlist(d.limit_utilization);
  renderMatrix(d.assetclass_currency);
  renderDqSection(d.dq_results);
  renderDqTrends(d.dq_history || [], d.dq_check_trends || []);
  renderBridgeAndLoads(d.reconciliation_bridge || [], d.load_runs || []);
  renderDodTable(d.dod_change, d.product_sparklines || {});
  renderLimitsTable(d.limit_utilization);
  renderCounterpartyLimitsTable(d.counterparty_limit_utilization || []);
  renderConcentration(d);
}

function renderHeaderAndHero(d) {
  const k = d.kpis;
  const isPass = k.overall_dq_status === "PASS";

  const gatePill = document.getElementById("gate-pill");
  gatePill.classList.toggle("is-pass", isPass);
  gatePill.classList.toggle("is-fail", !isPass);
  document.getElementById("gate-pill-text").textContent = `DQ GATE: ${k.overall_dq_status}`;

  const callout = document.getElementById("status-banner");
  callout.classList.toggle("is-pass", isPass);
  callout.classList.toggle("is-fail", !isPass);
  document.getElementById("banner-title").textContent = isPass
    ? `QA Gate Passed on ${d.filters.as_of_date || "latest feed"} — Clean dataset promoted`
    : `QA Gate Flagged ${k.critical_fail_count} Critical & ${k.warning_fail_count} Warning Issues`;
  document.getElementById("banner-subtitle").textContent =
    `${k.promoted_row_count.toLocaleString()} clean rows promoted (${k.quarantined_row_count.toLocaleString()} defective rows quarantined). ` +
    `${k.limit_breach_count} limit breaches and ${k.limit_warning_count} warnings active.`;

  const dodBadge = document.getElementById("kpi-dod-badge");
  if (k.portfolio_dod_pct === null) {
    dodBadge.textContent = "Day 1";
    dodBadge.className = "tag neutral";
  } else {
    dodBadge.textContent = `${fmtSignedPct(k.portfolio_dod_pct)} DoD`;
    dodBadge.className = `tag ${k.portfolio_dod_pct >= 0 ? "ok" : "fail"}`;
  }

  renderAssetDonut(d.assetclass_currency, k.total_exposure);

  // 4 Bento Tiles + visual meters
  const totalChecks = Math.max(1, k.dq_pass_count + k.dq_fail_count);
  document.getElementById("kpi-dq-counts").textContent = `${k.dq_pass_count} / ${k.dq_pass_count + k.dq_fail_count}`;
  document.getElementById("kpi-dq-sub").textContent = `${k.critical_fail_count} critical, ${k.warning_fail_count} warning`;
  const dqBadge = document.getElementById("kpi-dq-badge");
  dqBadge.textContent = k.overall_dq_status;
  dqBadge.className = `tag ${tagClass(k.overall_dq_status)}`;
  document.getElementById("dq-meter").innerHTML = `
    <div class="mini-seg" style="width:${(k.dq_pass_count / totalChecks) * 100}%;background:var(--emerald);"></div>
    <div class="mini-seg" style="width:${(k.warning_fail_count / totalChecks) * 100}%;background:var(--gold);"></div>
    <div class="mini-seg" style="width:${(k.critical_fail_count / totalChecks) * 100}%;background:var(--crimson);"></div>
  `;

  document.getElementById("kpi-promoted").textContent = k.promoted_row_count.toLocaleString();
  document.getElementById("kpi-quarantined").textContent = `${k.quarantined_row_count.toLocaleString()} quarantined (${k.selected_position_count.toLocaleString()} on date)`;
  document.getElementById("kpi-clean-rate").textContent = `${k.clean_rate_pct.toFixed(2)}%`;
  document.getElementById("promo-meter").innerHTML = `
    <div class="mini-seg" style="width:${k.clean_rate_pct}%;background:var(--teal);"></div>
    <div class="mini-seg" style="width:${Math.max(0, 100 - k.clean_rate_pct)}%;background:var(--crimson);"></div>
  `;

  const totalLimits = Math.max(1, k.limit_breach_count + k.limit_warning_count + k.limit_ok_count);
  document.getElementById("kpi-limit-counts").textContent = `${k.limit_breach_count} Breaches`;
  document.getElementById("kpi-limit-sub").textContent = `${k.limit_warning_count} warnings, ${k.limit_ok_count} OK`;
  const limBadge = document.getElementById("kpi-limit-badge");
  if (k.limit_breach_count > 0) {
    limBadge.textContent = "BREACH";
    limBadge.className = "tag fail";
  } else if (k.limit_warning_count > 0) {
    limBadge.textContent = "WARNING";
    limBadge.className = "tag warning";
  } else {
    limBadge.textContent = "OK";
    limBadge.className = "tag ok";
  }
  document.getElementById("limit-meter").innerHTML = `
    <div class="mini-seg" style="width:${(k.limit_ok_count / totalLimits) * 100}%;background:var(--emerald);"></div>
    <div class="mini-seg" style="width:${(k.limit_warning_count / totalLimits) * 100}%;background:var(--gold);"></div>
    <div class="mini-seg" style="width:${(k.limit_breach_count / totalLimits) * 100}%;background:var(--crimson);"></div>
  `;

  document.getElementById("kpi-top-cpty-share").textContent = `${Number(k.top_cpty_share_pct).toFixed(2)}%`;
  document.getElementById("kpi-top-cpty-name").textContent = k.top_cpty_name;
  document.getElementById("cpty-meter").innerHTML = `
    <div class="mini-seg" style="width:${Math.min(100, Number(k.top_cpty_share_pct) * 3)}%;background:var(--blue);"></div>
  `;

  document.getElementById("tab-dq-pill").textContent = k.dq_fail_count;
  document.getElementById("tab-limit-pill").textContent = k.limit_breach_count + k.limit_warning_count;
}

function renderAssetDonut(rows, totalExposure) {
  const wrap = document.getElementById("asset-donut-wrap");
  if (!rows || !rows.length) {
    wrap.innerHTML = `<div class="muted-lbl">No exposure data for this slice.</div>`;
    return;
  }
  const r = 64;
  const cx = 86;
  const cy = 86;
  const circ = 2 * Math.PI * r;
  let offset = 0;

  const slices = rows
    .map((row) => {
      const pct = Math.max(0, Number(row.share_of_total_pct || 0));
      const dash = (pct / 100) * circ;
      const color = ASSET_COLORS[row.asset_class] || "#14b8a6";
      const seg = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${color}" stroke-width="18" stroke-dasharray="${dash.toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 ${cx} ${cy})" />`;
      offset += dash;
      return seg;
    })
    .join("");

  const legend = rows
    .map((row) => {
      const color = ASSET_COLORS[row.asset_class] || "#14b8a6";
      return `
        <div class="legend-item">
          <div class="legend-left">
            <span class="legend-dot" style="background:${color};"></span>
            <span>${esc(row.asset_class)}</span>
          </div>
          <span class="mono">${fmtCompact(row.total_exposure)} <span class="muted-lbl">(${Number(row.share_of_total_pct).toFixed(1)}%)</span></span>
        </div>
      `;
    })
    .join("");

  wrap.innerHTML = `
    <svg viewBox="0 0 172 172" style="width:172px;height:172px;">
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="#151c26" stroke-width="18" />
      ${slices}
      <text x="${cx}" y="${cy - 4}" text-anchor="middle" fill="#eef2f6" font-size="16" font-weight="700">${fmtCompact(totalExposure)}</text>
      <text x="${cx}" y="${cy + 13}" text-anchor="middle" fill="#66758a" font-size="10">TOTAL EXPOSURE</text>
    </svg>
    <div class="donut-legend">${legend}</div>
  `;
}

async function renderTrendSection() {
  const wrap = document.getElementById("trend-chart-wrap");
  if (state.trendTarget === "PORTFOLIO") {
    drawTrendSVG(wrap, state.dashboard.exposure_trend || []);
  } else {
    const res = await fetchJSON(`/api/product-trend/${encodeURIComponent(state.trendTarget)}`);
    drawTrendSVG(wrap, res.series || []);
  }
}

function drawTrendSVG(container, series) {
  if (!series.length) {
    container.innerHTML = `<div class="muted-lbl" style="padding:20px;">No historical data available.</div>`;
    return;
  }
  const W = 900;
  const H = 240;
  const pad = { top: 24, right: 36, bottom: 30, left: 68 };
  const innerW = W - pad.left - pad.right;
  const innerH = H - pad.top - pad.bottom;

  const vals = series.flatMap((s) => [Number(s.total_exposure), Number(s.rolling_5d_avg), Number(s.rolling_5d_max)]);
  const minVal = Math.min(...vals) * 0.94;
  const maxVal = Math.max(...vals) * 1.03 || 1;
  const span = Math.max(1e-6, maxVal - minVal);

  const xFor = (i) => pad.left + (series.length === 1 ? innerW / 2 : (i / (series.length - 1)) * innerW);
  const yFor = (v) => pad.top + innerH - ((v - minVal) / span) * innerH;

  const pathFor = (key) =>
    series.map((pt, i) => `${i === 0 ? "M" : "L"}${xFor(i).toFixed(1)},${yFor(Number(pt[key])).toFixed(1)}`).join(" ");

  const expPath = pathFor("total_exposure");
  const avgPath = pathFor("rolling_5d_avg");
  const maxPath = pathFor("rolling_5d_max");
  const bandPath =
    series.map((pt, i) => `${i === 0 ? "M" : "L"}${xFor(i).toFixed(1)},${yFor(Number(pt.rolling_5d_max)).toFixed(1)}`).join(" ") +
    " " +
    series
      .slice()
      .reverse()
      .map((pt, ri) => {
        const i = series.length - 1 - ri;
        return `L${xFor(i).toFixed(1)},${yFor(Number(pt.rolling_5d_avg)).toFixed(1)}`;
      })
      .join(" ") +
    " Z";

  const gridLines = [0, 0.25, 0.5, 0.75, 1]
    .map((t) => {
      const y = pad.top + innerH * (1 - t);
      return `
        <line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" stroke="#1e2736" stroke-dasharray="3,3" />
        <text x="${pad.left - 8}" y="${y + 4}" text-anchor="end" fill="#66758a" font-size="10.5">${fmtCompact(minVal + span * t)}</text>
      `;
    })
    .join("");

  const labelIdxs = [0, Math.floor((series.length - 1) / 2), series.length - 1].filter((v, i, a) => a.indexOf(v) === i);
  const xLabels = labelIdxs
    .map((idx, pos) => {
      const anchor = pos === 0 ? "start" : pos === labelIdxs.length - 1 ? "end" : "middle";
      return `<text x="${xFor(idx)}" y="${H - 8}" text-anchor="${anchor}" fill="#66758a" font-size="10.5">${esc(series[idx].as_of_date)}</text>`;
    })
    .join("");

  const hoverPts = series
    .map(
      (pt, i) =>
        `<circle class="trend-pt" data-idx="${i}" cx="${xFor(i)}" cy="${yFor(Number(pt.total_exposure))}" r="5.5" fill="#2dd4bf" fill-opacity="0" style="cursor:pointer" />`
    )
    .join("");

  container.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
      ${gridLines}
      <path d="${bandPath}" fill="rgba(234,179,8,0.08)" />
      <path d="${maxPath}" fill="none" stroke="#66758a" stroke-width="1.2" stroke-dasharray="4,3" />
      <path d="${avgPath}" fill="none" stroke="#eab308" stroke-width="1.8" />
      <path d="${expPath}" fill="none" stroke="#14b8a6" stroke-width="2.4" />
      ${xLabels}
      ${hoverPts}
      <g transform="translate(${pad.left + 6}, 8)">
        <rect width="10" height="3" y="4" fill="#14b8a6" /><text x="15" y="9" fill="#9aa7b8" font-size="10.5">Exposure</text>
        <rect width="10" height="3" x="82" y="4" fill="#eab308" /><text x="97" y="9" fill="#9aa7b8" font-size="10.5">5D Rolling Avg</text>
        <rect width="10" height="3" x="195" y="4" fill="#66758a" /><text x="210" y="9" fill="#9aa7b8" font-size="10.5">5D Peak Band</text>
      </g>
    </svg>
  `;

  const tooltip = document.getElementById("chart-tooltip");
  container.querySelectorAll(".trend-pt").forEach((el) => {
    el.addEventListener("mouseenter", (ev) => {
      const pt = series[Number(el.dataset.idx)];
      el.setAttribute("fill-opacity", "1");
      tooltip.innerHTML = `
        <div style="font-weight:700;color:#2dd4bf;margin-bottom:4px;">${esc(pt.as_of_date)}</div>
        <div>Exposure: <strong class="mono">${fmtMoney(pt.total_exposure)}</strong></div>
        <div>5D Avg: <span class="mono">${fmtMoney(pt.rolling_5d_avg)}</span></div>
        <div>5D Peak: <span class="mono">${fmtMoney(pt.rolling_5d_max)}</span></div>
      `;
      tooltip.classList.remove("hidden");
      tooltip.style.left = `${Math.min(window.innerWidth - 200, ev.clientX + 14)}px`;
      tooltip.style.top = `${Math.max(12, ev.clientY - 52)}px`;
    });
    el.addEventListener("mouseleave", () => {
      el.setAttribute("fill-opacity", "0");
      tooltip.classList.add("hidden");
    });
  });
}

function renderDivergingMovers(movers) {
  const wrap = document.getElementById("top-movers-list");
  if (!movers || !movers.length) {
    wrap.innerHTML = `<div class="muted-lbl">No prior-day comparison available.</div>`;
    return;
  }
  const maxAbs = Math.max(...movers.map((m) => Math.abs(Number(m.abs_change || 0))), 1);
  wrap.innerHTML = movers
    .map((m) => {
      const v = Number(m.abs_change || 0);
      const halfPct = Math.max(3, (Math.abs(v) / maxAbs) * 48);
      const isPos = v >= 0;
      const leftPct = isPos ? 50 : 50 - halfPct;
      const color = isPos ? "var(--emerald)" : "var(--crimson)";
      return `
        <div class="div-row">
          <div class="div-head">
            <span><strong>#${m.mover_rank} ${esc(m.product_id)}</strong> &middot; ${esc(m.product_name)}</span>
            <span class="mono ${isPos ? "pos-val" : "neg-val"}">
              ${isPos ? "+" : ""}${fmtCompact(v)} (${fmtSignedPct(m.pct_change)})
              <span class="tag ${tagClass(m.move_status)}">${esc(m.move_status)}</span>
            </span>
          </div>
          <div class="div-track">
            <div class="div-center"></div>
            <div class="div-bar" style="left:${leftPct}%;width:${halfPct}%;background:${color};"></div>
          </div>
        </div>
      `;
    })
    .join("");
}

function renderOverviewWatchlist(limits) {
  const wrap = document.getElementById("overview-limits-bars");
  const top = (limits || []).slice(0, 5);
  if (!top.length) {
    wrap.innerHTML = `<div class="muted-lbl">No limits matched filter.</div>`;
    return;
  }
  wrap.innerHTML = top
    .map((l) => {
      const util = Number(l.utilization_pct);
      const width = Math.min(100, (util / 125) * 100);
      const color =
        l.limit_status === "BREACH" ? "var(--crimson)" : l.limit_status === "WARNING" ? "var(--gold)" : "var(--emerald)";
      return `
        <div class="watch-row">
          <div class="watch-head">
            <span><strong>${esc(l.product_id)}</strong> &middot; ${esc(l.product_name)}</span>
            <span class="mono">${util.toFixed(1)}% <span class="tag ${tagClass(l.limit_status)}">${esc(l.limit_status)}</span></span>
          </div>
          <div class="bar-track">
            <div class="bar-fill" style="width:${width}%;background:${color};"></div>
            <div class="bar-marker" style="left:${(80 / 125) * 100}%;"></div>
            <div class="bar-marker" style="left:${(100 / 125) * 100}%;"></div>
          </div>
        </div>
      `;
    })
    .join("");
}

function renderMatrix(rows) {
  const tbody = document.querySelector("#matrix-table tbody");
  if (!rows || !rows.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="muted-lbl">No positions for current filter.</td></tr>`;
    return;
  }
  tbody.innerHTML = rows
    .map((r) => {
      const chfOther = Number(r.chf_exposure || 0) + Number(r.other_ccy_exposure || 0);
      return `
        <tr>
          <td><strong>${esc(r.asset_class)}</strong></td>
          <td class="num">${Number(r.position_count).toLocaleString()}</td>
          <td class="num">${fmtCompact(r.usd_exposure)}</td>
          <td class="num">${fmtCompact(r.eur_exposure)}</td>
          <td class="num">${fmtCompact(r.gbp_exposure)}</td>
          <td class="num">${fmtCompact(r.jpy_exposure)}</td>
          <td class="num">${fmtCompact(chfOther)}</td>
          <td class="num"><strong>${fmtMoney(r.total_exposure)}</strong></td>
          <td class="num">${Number(r.share_of_total_pct).toFixed(2)}%</td>
        </tr>
      `;
    })
    .join("");
}

function renderDqSection(dqRows) {
  const strip = document.getElementById("dq-health-strip");
  strip.innerHTML = (dqRows || [])
    .map((r) => {
      const cls = r.status === "PASS" ? "is-pass" : r.severity === "CRITICAL" ? "is-fail" : "is-warn-fail";
      return `
        <button class="dq-chip ${cls}" data-check="${esc(r.check_id)}">
          <span class="mono" style="font-weight:700;">${esc(r.check_id)}</span>
          <span class="tag ${tagClass(r.status)}">${esc(r.status)}</span>
          <span class="mono muted-lbl">${Number(r.failed_row_count).toLocaleString()}</span>
        </button>
      `;
    })
    .join("");
  strip.querySelectorAll(".dq-chip").forEach((el) =>
    el.addEventListener("click", () => openDqDrawer(el.dataset.check))
  );

  const tbody = document.querySelector("#dq-table tbody");
  if (!dqRows || !dqRows.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="muted-lbl">No DQ audit records.</td></tr>`;
    return;
  }
  tbody.innerHTML = dqRows
    .map((r) => {
      const exc = r.exception;
      const excTag = exc
        ? `<span class="tag ${exc.status === "WAIVED" ? "info" : exc.status === "RESOLVED" ? "ok" : "warning"}">${esc(exc.status)}</span>`
        : `<span class="muted-lbl">--</span>`;
      return `
      <tr data-check="${esc(r.check_id)}" class="${state.activeCheckId === r.check_id ? "selected-row" : ""}">
        <td class="mono"><strong>${esc(r.check_id)}</strong></td>
        <td>${esc(r.check_name)}</td>
        <td><span class="tag ${tagClass(r.severity)}">${esc(r.severity)}</span></td>
        <td><span class="tag ${tagClass(r.status)}">${esc(r.status)}</span></td>
        <td>${excTag}</td>
        <td class="num"><strong>${Number(r.failed_row_count).toLocaleString()}</strong></td>
        <td>
          <div>${esc(r.business_impact)}</div>
          <div class="mono muted-lbl">${esc(r.details)}</div>
        </td>
        <td><button class="btn-term btn-subtle btn-xs">Inspect</button></td>
      </tr>
    `;
    })
    .join("");
  tbody.querySelectorAll("tr[data-check]").forEach((tr) =>
    tr.addEventListener("click", () => openDqDrawer(tr.dataset.check))
  );
}

function renderDqTrends(history, checkTrends) {
  const chartWrap = document.getElementById("dq-history-chart");
  if (!history.length) {
    chartWrap.innerHTML = `<div class="muted-lbl">No 30-day history yet.</div>`;
  } else {
    const W = 520;
    const H = 180;
    const pad = { top: 18, right: 20, bottom: 28, left: 42 };
    const innerW = W - pad.left - pad.right;
    const innerH = H - pad.top - pad.bottom;
    const pts = history
      .map((h, i) => {
        const x = pad.left + (history.length === 1 ? innerW / 2 : (i / (history.length - 1)) * innerW);
        const y = pad.top + innerH - (Number(h.pass_rate_pct) / 100) * innerH;
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
    const dots = history
      .map((h, i) => {
        const x = pad.left + (history.length === 1 ? innerW / 2 : (i / (history.length - 1)) * innerW);
        const y = pad.top + innerH - (Number(h.pass_rate_pct) / 100) * innerH;
        return `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.5" fill="#14b8a6" />`;
      })
      .join("");
    chartWrap.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
        <line x1="${pad.left}" y1="${pad.top}" x2="${W - pad.right}" y2="${pad.top}" stroke="#1e2736" stroke-dasharray="3,3"/>
        <line x1="${pad.left}" y1="${pad.top + innerH}" x2="${W - pad.right}" y2="${pad.top + innerH}" stroke="#2d3b4f"/>
        <text x="${pad.left - 6}" y="${pad.top + 4}" text-anchor="end" fill="#66758a" font-size="10">100%</text>
        <text x="${pad.left - 6}" y="${pad.top + innerH}" text-anchor="end" fill="#66758a" font-size="10">0%</text>
        <polyline fill="none" stroke="#14b8a6" stroke-width="2" points="${pts}" />
        ${dots}
      </svg>
    `;
  }

  const tBody = document.querySelector("#dq-trends-table tbody");
  if (!checkTrends.length) {
    tBody.innerHTML = `<tr><td colspan="5" class="muted-lbl">No trend rows yet.</td></tr>`;
  } else {
    tBody.innerHTML = checkTrends
      .map(
        (t) => `
        <tr>
          <td class="mono"><strong>${esc(t.check_id)}</strong></td>
          <td class="num">${t.run_count}</td>
          <td class="num">${t.fail_runs}</td>
          <td class="num">${Number(t.avg_failed_rows).toFixed(1)}</td>
          <td class="num"><strong>${Number(t.check_pass_rate_pct).toFixed(1)}%</strong></td>
        </tr>
      `
      )
      .join("");
  }
}

function renderBridgeAndLoads(bridgeRows, loadRuns) {
  const bBody = document.querySelector("#bridge-table tbody");
  if (!bridgeRows.length) {
    bBody.innerHTML = `<tr><td colspan="5" class="muted-lbl">No reconciliation bridge rows yet.</td></tr>`;
  } else {
    bBody.innerHTML = bridgeRows
      .map((r) => {
        const isUnexp = r.bridge_step === "UNEXPLAINED_VARIANCE";
        const cls = isUnexp && Math.abs(Number(r.native_exposure || 0)) > 0.01 ? "neg-val" : isUnexp ? "pos-val" : "";
        return `
          <tr>
            <td><strong>${esc(r.bridge_step)}</strong></td>
            <td class="mono">${esc(r.reason_code)}</td>
            <td class="num">${Number(r.row_count).toLocaleString()}</td>
            <td class="num ${cls}">${fmtMoney2(r.native_exposure)}</td>
            <td class="num">${r.base_exposure === null ? "--" : fmtMoney2(r.base_exposure)}</td>
          </tr>
        `;
      })
      .join("");
  }

  const lBody = document.querySelector("#loads-table tbody");
  if (!loadRuns.length) {
    lBody.innerHTML = `<tr><td colspan="5" class="muted-lbl">No files loaded yet.</td></tr>`;
  } else {
    lBody.innerHTML = loadRuns
      .map(
        (lr) => `
        <tr>
          <td><span class="tag info">${esc(lr.dataset_type)}</span></td>
          <td class="mono">${esc(lr.file_name)}</td>
          <td class="num">${Number(lr.row_count).toLocaleString()}</td>
          <td>${esc(lr.loaded_by)}</td>
          <td class="mono muted-lbl">${esc(String(lr.sha256 || "").slice(0, 12))}...</td>
        </tr>
      `
      )
      .join("");
  }
}

function buildMiniSparkline(values) {
  if (!values || values.length < 2) return `<span class="muted-lbl">--</span>`;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = Math.max(1e-6, max - min);
  const W = 88;
  const H = 22;
  const pts = values
    .map((v, i) => `${((i / (values.length - 1)) * W).toFixed(1)},${(H - 2 - ((v - min) / span) * (H - 4)).toFixed(1)}`)
    .join(" ");
  const up = values[values.length - 1] >= values[0];
  return `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}"><polyline fill="none" stroke="${up ? "#10b981" : "#f43f5e"}" stroke-width="1.7" points="${pts}" /></svg>`;
}

function renderDodTable(rows, sparklines) {
  const tbody = document.querySelector("#dod-table tbody");
  const q = state.exposureSearch.trim().toLowerCase();
  const filtered = (rows || []).filter((r) => {
    if (state.moveStatusFilter !== "ALL" && r.move_status !== state.moveStatusFilter) return false;
    if (q && !`${r.product_id} ${r.product_name} ${r.asset_class}`.toLowerCase().includes(q)) return false;
    return true;
  });

  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="10" class="muted-lbl">No matching products.</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map((r) => {
      const absChg = r.abs_change === null ? "--" : `${r.abs_change >= 0 ? "+" : ""}${fmtMoney(r.abs_change)}`;
      const cls = r.abs_change === null ? "" : r.abs_change >= 0 ? "pos-val" : "neg-val";
      return `
        <tr data-prod="${esc(r.product_id)}">
          <td><strong>${esc(r.product_id)}</strong> &middot; ${esc(r.product_name)}</td>
          <td>${esc(r.asset_class)}</td>
          <td class="mono">${esc(r.product_currency)}</td>
          <td class="spark-cell">${buildMiniSparkline(sparklines[r.product_id])}</td>
          <td class="num"><strong>${fmtMoney(r.current_exposure)}</strong></td>
          <td class="num">${fmtMoney(r.prior_exposure)}</td>
          <td class="num ${cls}">${absChg}</td>
          <td class="num ${cls}">${fmtSignedPct(r.pct_change)}</td>
          <td class="num">${fmtMoney(r.rolling_5d_avg)}</td>
          <td><span class="tag ${tagClass(r.move_status)}">${esc(r.move_status)}</span></td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("tr[data-prod]").forEach((tr) =>
    tr.addEventListener("click", () => openProductDrawer(tr.dataset.prod))
  );
}

function renderLimitsTable(limits) {
  const tbody = document.querySelector("#limits-table tbody");
  const filtered = (limits || []).filter(
    (l) => state.limitStatusFilter === "ALL" || l.limit_status === state.limitStatusFilter
  );
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="muted-lbl">No limits match filter.</td></tr>`;
    return;
  }
  tbody.innerHTML = filtered
    .map((l) => {
      const util = Number(l.utilization_pct);
      const width = Math.min(100, (util / 125) * 100);
      const color =
        l.limit_status === "BREACH" ? "var(--crimson)" : l.limit_status === "WARNING" ? "var(--gold)" : "var(--emerald)";
      return `
        <tr>
          <td><strong>${esc(l.product_id)}</strong> &middot; ${esc(l.product_name)}</td>
          <td class="num">${fmtCompact(l.current_exposure)}</td>
          <td class="num">${fmtCompact(l.limit_amount)}</td>
          <td class="num ${l.headroom_amount < 0 ? "neg-val" : "pos-val"}">${fmtCompact(l.headroom_amount)}</td>
          <td style="min-width:96px;">
            <div style="display:flex;align-items:center;gap:5px;">
              <div class="bar-track" style="flex:1;min-width:44px;">
                <div class="bar-fill" style="width:${width}%;background:${color};"></div>
                <div class="bar-marker" style="left:${(80 / 125) * 100}%;"></div>
                <div class="bar-marker" style="left:${(100 / 125) * 100}%;"></div>
              </div>
              <span class="mono" style="width:42px;text-align:right;font-size:11.5px;">${util.toFixed(1)}%</span>
            </div>
          </td>
          <td><span class="tag ${tagClass(l.limit_status)}">${esc(l.limit_status)}</span></td>
        </tr>
      `;
    })
    .join("");
}

function renderCounterpartyLimitsTable(rows) {
  const tbody = document.querySelector("#cpty-limits-table tbody");
  if (!tbody) return;
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="muted-lbl">No counterparty limits configured. Add one under Rules &amp; Admin.</td></tr>`;
    return;
  }
  tbody.innerHTML = rows
    .map(
      (r) => `
      <tr>
        <td><strong>${esc(r.counterparty_id)}</strong> &middot; ${esc(r.counterparty_name)}</td>
        <td class="mono">${esc(r.rating)} / ${esc(r.country)}</td>
        <td class="mono muted-lbl">${esc(r.effective_from)}..${esc(r.effective_to || "open")}</td>
        <td class="num">${fmtCompact(r.current_exposure)}</td>
        <td class="num">${fmtCompact(r.limit_amount)}</td>
        <td class="num"><strong>${Number(r.utilization_pct).toFixed(2)}%</strong></td>
        <td><span class="tag ${tagClass(r.limit_status)}">${esc(r.limit_status)}</span></td>
      </tr>
    `
    )
    .join("");
}

function renderConcentration(d) {
  const rows = state.concDim === "COUNTERPARTY" ? d.concentration_counterparties : d.concentration_products;
  drawParetoSVG(document.getElementById("conc-chart-wrap"), (rows || []).slice(0, 10));

  const tbody = document.querySelector("#conc-table tbody");
  if (!rows || !rows.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="muted-lbl">No concentration data.</td></tr>`;
    return;
  }
  tbody.innerHTML = rows
    .map(
      (r) => `
      <tr>
        <td class="num">${r.concentration_rank}</td>
        <td><strong>${esc(r.entity_id)}</strong> &middot; ${esc(r.entity_name)}</td>
        <td class="mono">${esc(r.entity_category)}</td>
        <td class="num">${fmtMoney2(r.total_exposure)}</td>
        <td class="num"><strong>${Number(r.share_of_total_pct).toFixed(2)}%</strong></td>
        <td>${r.is_top_10_counterparty === "YES" || Number(r.concentration_rank) <= 10 ? '<span class="tag info">TOP 10</span>' : "--"}</td>
      </tr>
    `
    )
    .join("");
}

function drawParetoSVG(container, items) {
  if (!items.length) {
    container.innerHTML = `<div class="muted-lbl">No entities to chart.</div>`;
    return;
  }
  const W = 540;
  const H = 190;
  const pad = { top: 20, right: 34, bottom: 32, left: 38 };
  const innerW = W - pad.left - pad.right;
  const innerH = H - pad.top - pad.bottom;

  const maxShare = Math.max(...items.map((i) => Number(i.share_of_total_pct)), 5) * 1.18;
  const barW = Math.max(12, innerW / items.length - 8);

  let cum = 0;
  const cumPoints = [];
  const bars = items
    .map((item, idx) => {
      const share = Number(item.share_of_total_pct);
      cum += share;
      const slotW = innerW / items.length;
      const x = pad.left + idx * slotW + 4;
      const h = (share / maxShare) * innerH;
      const y = pad.top + innerH - h;
      const cx = x + barW / 2;
      const cy = pad.top + innerH - (Math.min(100, cum) / 100) * innerH;
      cumPoints.push(`${idx === 0 ? "M" : "L"}${cx.toFixed(1)},${cy.toFixed(1)}`);
      return `
        <rect x="${x}" y="${y}" width="${barW}" height="${h}" rx="2" fill="#14b8a6" fill-opacity="0.78" />
        <text x="${cx}" y="${H - 12}" text-anchor="middle" fill="#9aa7b8" font-size="9.5">${esc(item.entity_id)}</text>
      `;
    })
    .join("");

  container.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
      <line x1="${pad.left}" y1="${pad.top + innerH}" x2="${W - pad.right}" y2="${pad.top + innerH}" stroke="#2d3b4f" />
      ${bars}
      <path d="${cumPoints.join(" ")}" fill="none" stroke="#eab308" stroke-width="2" />
      <text x="${W - pad.right}" y="14" text-anchor="end" fill="#eab308" font-size="10.5">
        Cumulative Top ${items.length}: ${cum.toFixed(2)}%
      </text>
    </svg>
  `;
}

async function openDqDrawer(checkId, page = 1) {
  state.activeCheckId = checkId;
  state.drawerPage = page;
  renderDqSection(state.dashboard.dq_results);

  const drawer = document.getElementById("inspector-drawer");
  const backdrop = document.getElementById("drawer-backdrop");
  const body = document.getElementById("drawer-body");
  const sqlBtn = document.getElementById("btn-toggle-sql");
  const sqlBox = document.getElementById("drawer-sql");
  const pagEl = document.getElementById("drawer-pagination");

  drawer.classList.remove("hidden");
  backdrop.classList.remove("hidden");
  sqlBox.classList.add("hidden");
  sqlBtn.classList.remove("hidden");

  document.getElementById("drawer-kicker").textContent = "SQL DQ AUDIT EVIDENCE";
  document.getElementById("drawer-title").textContent = `Loading ${checkId}...`;
  body.innerHTML = `<div class="muted-lbl">Executing SQL rule ${esc(checkId)}...</div>`;

  const res = await fetchJSON(`/api/dq-drilldown/${encodeURIComponent(checkId)}?page=${page}&page_size=50`);
  state.drawerTotalPages = res.total_pages || 1;
  document.getElementById("drawer-title").textContent = `${res.check_id} Offending Rows (${res.total_rows} total)`;
  document.getElementById("drawer-subtitle").textContent = res.business_impact;
  sqlBox.textContent = res.sql_preview;

  if (res.total_rows > 0) {
    pagEl.classList.remove("hidden");
    document.getElementById("drawer-page-info").textContent = `Page ${res.page} / ${res.total_pages} (${res.returned_count} shown)`;
    document.getElementById("btn-drawer-prev").disabled = res.page <= 1;
    document.getElementById("btn-drawer-next").disabled = res.page >= res.total_pages;
  } else {
    pagEl.classList.add("hidden");
  }

  await renderExceptionWorkflowBox(checkId);

  if (!res.rows.length) {
    body.innerHTML = `<div class="tag ok" style="padding:10px 14px;">Zero offending rows — rule passed cleanly.</div>`;
  } else {
    const thead = `<thead><tr>${res.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>`;
    const rowsHtml = res.rows
      .map(
        (row) =>
          `<tr>${res.columns
            .map((c) => `<td class="mono">${row[c] === null ? '<span class="tag fail">NULL</span>' : esc(row[c])}</td>`)
            .join("")}</tr>`
      )
      .join("");
    body.innerHTML = `<div class="table-box tall"><table class="term-table">${thead}<tbody>${rowsHtml}</tbody></table></div>`;
  }
}

async function renderExceptionWorkflowBox(checkId) {
  const excBox = document.getElementById("drawer-exception-box");
  const dqItem = (state.dashboard?.dq_results || []).find((r) => r.check_id === checkId);
  const exc = dqItem?.exception;
  if (!exc) {
    excBox.classList.add("hidden");
    return;
  }
  excBox.classList.remove("hidden");
  let historyHtml = "";
  try {
    const histRes = await fetchJSON(`/api/exceptions/${encodeURIComponent(exc.exception_id)}/history`);
    historyHtml = (histRes.history || [])
      .map(
        (h) =>
          `<div class="muted-lbl mono">${esc(h.changed_at)} &middot; ${esc(h.previous_status || "NEW")} &rarr; <strong>${esc(h.new_status)}</strong> by ${esc(h.changed_by)} ${h.comment ? `(${esc(h.comment)})` : ""}</div>`
      )
      .join("");
  } catch {
    historyHtml = "";
  }

  const isAnalystPlus = state.user && (state.user.role === "Analyst" || state.user.role === "Admin");
  const actionsHtml = isAnalystPlus
    ? `
    <div class="exc-actions-row">
      <button class="btn-term btn-outline btn-xs" data-exc-act="acknowledge">Acknowledge</button>
      <button class="btn-term btn-teal btn-xs" data-exc-act="resolve">Resolve</button>
      <button class="btn-term btn-subtle btn-xs" data-exc-act="waive">Waive</button>
    </div>`
    : `<div class="muted-lbl">Read-only (Viewer role)</div>`;

  excBox.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <strong>Exception ${esc(exc.exception_id)}</strong>
      <span class="tag ${exc.status === "WAIVED" ? "info" : exc.status === "RESOLVED" ? "ok" : "warning"}">${esc(exc.status)}</span>
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
      <input id="exc-owner" class="term-input compact-sel" placeholder="Owner (e.g. jane.doe)" value="${esc(exc.owner || "")}" ${isAnalystPlus ? "" : "disabled"} />
      <input id="exc-expiry" type="date" class="term-input compact-sel" title="Waiver expiry" value="${esc(exc.waiver_expiry || "")}" ${isAnalystPlus ? "" : "disabled"} />
    </div>
    <input id="exc-comment" class="term-input compact-sel" placeholder="Comment / Waiver reason (required for Waive)" value="${esc(exc.waiver_reason || exc.comment || "")}" ${isAnalystPlus ? "" : "disabled"} />
    ${actionsHtml}
    <div style="max-height:90px;overflow-y:auto;border-top:1px solid var(--border);padding-top:6px;">${historyHtml}</div>
  `;

  excBox.querySelectorAll("button[data-exc-act]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.dataset.excAct;
      const owner = document.getElementById("exc-owner").value.trim() || null;
      const comment = document.getElementById("exc-comment").value.trim() || null;
      const expiry = document.getElementById("exc-expiry").value || null;
      await fetchJSON(`/api/exceptions/${encodeURIComponent(exc.exception_id)}/action`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action,
          owner,
          comment,
          waiver_reason: action === "waive" ? comment : null,
          waiver_expiry: action === "waive" ? expiry : null,
          changed_by: owner || "analyst",
        }),
      });
      await refreshDashboard();
      await renderExceptionWorkflowBox(checkId);
    });
  });
}

async function openProductDrawer(productId) {
  const drawer = document.getElementById("inspector-drawer");
  const backdrop = document.getElementById("drawer-backdrop");
  const body = document.getElementById("drawer-body");
  document.getElementById("btn-toggle-sql").classList.add("hidden");
  document.getElementById("drawer-sql").classList.add("hidden");
  document.getElementById("drawer-exception-box").classList.add("hidden");

  drawer.classList.remove("hidden");
  backdrop.classList.remove("hidden");
  document.getElementById("drawer-kicker").textContent = "PRODUCT EXPOSURE HISTORY";
  document.getElementById("drawer-title").textContent = `${productId} — Loading...`;
  body.innerHTML = `<div class="muted-lbl">Querying v_rolling_exposure &amp; v_dod_change...</div>`;

  const res = await fetchJSON(`/api/product-trend/${encodeURIComponent(productId)}`);
  const name = res.series[0]?.product_name || productId;
  document.getElementById("drawer-title").textContent = `${productId} — ${name}`;
  document.getElementById("drawer-subtitle").textContent = `${res.series.length} business days of validated exposure history`;
  body.innerHTML = `<div id="drawer-chart" class="chart-area" style="height:260px;"></div>`;
  drawTrendSVG(document.getElementById("drawer-chart"), res.series);
}

function closeDrawer() {
  document.getElementById("inspector-drawer").classList.add("hidden");
  document.getElementById("drawer-backdrop").classList.add("hidden");
  state.activeCheckId = null;
}

function switchTab(tabName) {
  document.getElementById("page-title").textContent = TAB_TITLES[tabName] || "Dashboard";
  document.querySelectorAll(".rail-link").forEach((b) => {
    const active = b.dataset.tab === tabName;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
  if (tabName === "admin") {
    loadAdminTab();
  }
}

async function loadAdminTab() {
  const data = await fetchJSON("/api/admin/rules");
  document.getElementById("admin-cfg-ver").textContent = `v${data.config.config_version}`;

  const rBody = document.querySelector("#admin-rules-table tbody");
  rBody.innerHTML = data.rules
    .map(
      (r) => `
      <tr data-rule="${esc(r.rule_id)}">
        <td class="mono"><strong>${esc(r.rule_id)}</strong></td>
        <td>${esc(r.rule_name)}</td>
        <td><input type="checkbox" class="rule-enabled" ${r.enabled ? "checked" : ""} /></td>
        <td>
          <select class="term-input compact-sel rule-sev">
            <option value="CRITICAL" ${r.severity === "CRITICAL" ? "selected" : ""}>CRITICAL</option>
            <option value="WARNING" ${r.severity === "WARNING" ? "selected" : ""}>WARNING</option>
          </select>
        </td>
        <td><input type="number" step="0.5" class="term-input compact-sel rule-th" style="width:90px;" value="${r.threshold_value ?? ""}" placeholder="N/A" /></td>
        <td><button class="btn-term btn-teal btn-xs btn-save-rule">Save</button></td>
      </tr>
    `
    )
    .join("");

  rBody.querySelectorAll(".btn-save-rule").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const tr = btn.closest("tr");
      const rid = tr.dataset.rule;
      const enabled = tr.querySelector(".rule-enabled").checked;
      const severity = tr.querySelector(".rule-sev").value;
      const thRaw = tr.querySelector(".rule-th").value;
      await fetchJSON(`/api/admin/rules/${encodeURIComponent(rid)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          enabled,
          severity,
          threshold_value: thRaw === "" ? null : Number(thRaw),
          updated_by: "admin",
        }),
      });
      await loadAdminTab();
    });
  });

  const prodSel = document.getElementById("admin-prod-th-id");
  prodSel.innerHTML = data.product_thresholds
    .map((p) => `<option value="${esc(p.product_id)}">${esc(p.product_id)} &mdash; ${esc(p.product_name)}</option>`)
    .join("");

  document.querySelector("#admin-prod-th-table tbody").innerHTML = data.product_thresholds
    .map(
      (p) => `
      <tr>
        <td><strong>${esc(p.product_id)}</strong> &middot; ${esc(p.product_name)}</td>
        <td>${esc(p.asset_class)}</td>
        <td class="num mono">${p.dod_threshold_pct !== null ? `${Number(p.dod_threshold_pct).toFixed(1)}%` : "Global default"}</td>
      </tr>
    `
    )
    .join("");

  populateLimitEntitySelect();
  const allLims = [
    ...data.risk_limits.map((l) => ({ scope: "PRODUCT", entity: `${l.product_id} (${l.product_name})`, limit_amount: l.limit_amount, effective_from: l.effective_from, effective_to: l.effective_to })),
    ...data.counterparty_limits.map((l) => ({ scope: "COUNTERPARTY", entity: `${l.counterparty_id} (${l.counterparty_name})`, limit_amount: l.limit_amount, effective_from: l.effective_from, effective_to: l.effective_to })),
  ];
  document.querySelector("#admin-limits-table tbody").innerHTML = allLims
    .map(
      (l) => `
      <tr>
        <td><span class="tag info">${esc(l.scope)}</span></td>
        <td>${esc(l.entity)}</td>
        <td class="num mono">${fmtCompact(l.limit_amount)}</td>
        <td class="mono">${esc(l.effective_from)}</td>
        <td class="mono">${esc(l.effective_to || "open")}</td>
      </tr>
    `
    )
    .join("");
}

function populateLimitEntitySelect() {
  const scope = document.getElementById("admin-lim-scope").value;
  const sel = document.getElementById("admin-lim-entity");
  if (!state.metadata) return;
  if (scope === "product") {
    sel.innerHTML = (state.metadata.products || [])
      .map((p) => `<option value="${esc(p.product_id)}">${esc(p.product_id)} &mdash; ${esc(p.product_name)}</option>`)
      .join("");
  } else {
    sel.innerHTML = (state.metadata.counterparties || [])
      .map((c) => `<option value="${esc(c.counterparty_id)}">${esc(c.counterparty_id)} &mdash; ${esc(c.counterparty_name)}</option>`)
      .join("");
  }
}

function bindEvents() {
  document.querySelectorAll(".rail-link").forEach((b) =>
    b.addEventListener("click", () => switchTab(b.dataset.tab))
  );
  document.getElementById("btn-jump-dq").addEventListener("click", () => switchTab("dq"));
  document.getElementById("btn-view-all-limits").addEventListener("click", () => switchTab("limits"));

  document.getElementById("btn-guide-toggle").addEventListener("click", () => {
    document.getElementById("metric-guide-bar").classList.toggle("hidden");
  });

  document.getElementById("select-date").addEventListener("change", (e) => {
    state.selectedDate = e.target.value;
    refreshDashboard();
  });

  document.querySelectorAll("#asset-class-pills .chip").forEach((btn) =>
    btn.addEventListener("click", () => {
      document.querySelectorAll("#asset-class-pills .chip").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.assetClass = btn.dataset.ac;
      refreshDashboard();
    })
  );

  const slider = document.getElementById("threshold-slider");
  slider.addEventListener("input", (e) => syncThresholdUI(e.target.value));
  slider.addEventListener("change", (e) => {
    state.threshold = Number(e.target.value);
    refreshDashboard();
  });

  document.querySelectorAll("#threshold-presets .preset").forEach((btn) =>
    btn.addEventListener("click", () => {
      state.threshold = Number(btn.dataset.th);
      syncThresholdUI(state.threshold);
      refreshDashboard();
    })
  );

  document.getElementById("trend-product-select").addEventListener("change", (e) => {
    state.trendTarget = e.target.value;
    renderTrendSection();
  });

  document.getElementById("select-run-history").addEventListener("change", (e) => {
    state.runId = e.target.value;
    refreshDashboard();
  });

  document.getElementById("btn-toggle-sql").addEventListener("click", () => {
    document.getElementById("drawer-sql").classList.toggle("hidden");
  });
  document.getElementById("btn-drawer-prev").addEventListener("click", () => {
    if (state.activeCheckId && state.drawerPage > 1) openDqDrawer(state.activeCheckId, state.drawerPage - 1);
  });
  document.getElementById("btn-drawer-next").addEventListener("click", () => {
    if (state.activeCheckId && state.drawerPage < state.drawerTotalPages) openDqDrawer(state.activeCheckId, state.drawerPage + 1);
  });
  document.getElementById("btn-close-drawer").addEventListener("click", closeDrawer);
  document.getElementById("drawer-backdrop").addEventListener("click", closeDrawer);

  document.getElementById("exposure-search").addEventListener("input", (e) => {
    state.exposureSearch = e.target.value;
    renderDodTable(state.dashboard?.dod_change || [], state.dashboard?.product_sparklines || {});
  });

  document.querySelectorAll("#move-status-filter .preset").forEach((btn) =>
    btn.addEventListener("click", () => {
      document.querySelectorAll("#move-status-filter .preset").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.moveStatusFilter = btn.dataset.ms;
      renderDodTable(state.dashboard?.dod_change || [], state.dashboard?.product_sparklines || {});
    })
  );

  document.querySelectorAll("#limit-status-filter .preset").forEach((btn) =>
    btn.addEventListener("click", () => {
      document.querySelectorAll("#limit-status-filter .preset").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.limitStatusFilter = btn.dataset.ls;
      renderLimitsTable(state.dashboard?.limit_utilization || []);
    })
  );

  document.querySelectorAll("#conc-dim-toggle .preset").forEach((btn) =>
    btn.addEventListener("click", () => {
      document.querySelectorAll("#conc-dim-toggle .preset").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.concDim = btn.dataset.dim;
      renderConcentration(state.dashboard);
    })
  );

  const expBtn = document.getElementById("btn-export-menu");
  const expMenu = document.getElementById("export-dropdown");
  expBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    expMenu.classList.toggle("hidden");
  });
  document.addEventListener("click", () => expMenu.classList.add("hidden"));

  const uploadModal = document.getElementById("upload-modal");
  const uploadFeedback = document.getElementById("upload-feedback");
  const closeUpload = () => {
    uploadModal.classList.add("hidden");
    uploadFeedback.classList.add("hidden");
  };
  document.getElementById("btn-open-upload-modal").addEventListener("click", () => {
    uploadFeedback.classList.add("hidden");
    uploadModal.classList.remove("hidden");
  });
  document.getElementById("btn-close-upload").addEventListener("click", closeUpload);
  document.getElementById("btn-cancel-upload").addEventListener("click", closeUpload);

  document.getElementById("upload-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = document.getElementById("btn-submit-upload");
    const fileInput = document.getElementById("upload-file-input");
    if (!fileInput.files.length) return;
    btn.disabled = true;
    btn.textContent = "Uploading & Validating...";
    uploadFeedback.classList.add("hidden");
    try {
      const form = new FormData();
      form.append("dataset_type", document.getElementById("upload-dataset-type").value);
      form.append("file", fileInput.files[0]);
      form.append("run_after", document.getElementById("upload-run-after").checked ? "true" : "false");
      form.append("threshold", String(state.threshold));
      const resp = await fetch("/api/upload", { method: "POST", body: form });
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.detail || "Upload failed");
      }
      uploadFeedback.textContent = `Loaded ${data.upload.row_count} rows (${data.upload.status}).`;
      uploadFeedback.className = "upload-feedback is-ok";
      state.runId = null;
      state.selectedDate = null;
      await loadMetadata();
      await refreshDashboard();
      setTimeout(closeUpload, 700);
    } catch (err) {
      uploadFeedback.textContent = err.message;
      uploadFeedback.className = "upload-feedback is-err";
    } finally {
      btn.disabled = false;
      btn.textContent = "Upload & Ingest";
    }
  });

  document.getElementById("btn-scan-inbox").addEventListener("click", async () => {
    const btn = document.getElementById("btn-scan-inbox");
    btn.disabled = true;
    btn.textContent = "Scanning inbox/...";
    try {
      await fetchJSON(`/api/inbox/scan?threshold=${encodeURIComponent(state.threshold)}&run_after=true`, {
        method: "POST",
      });
      state.runId = null;
      state.selectedDate = null;
      await loadMetadata();
      await refreshDashboard();
    } finally {
      btn.disabled = false;
      btn.innerHTML = "<span>&#128194;</span> Scan inbox/ &amp; Validate";
    }
  });

  const modal = document.getElementById("run-modal");
  const runFeedback = document.getElementById("run-feedback");
  const closeModal = () => {
    modal.classList.add("hidden");
    if (runFeedback) runFeedback.classList.add("hidden");
  };
  document.getElementById("btn-open-demo-modal").addEventListener("click", () => {
    document.getElementById("modal-threshold").value = state.threshold;
    if (runFeedback) {
      if (window.STATIC_PAGES_MODE) {
        runFeedback.textContent =
          "Static GitHub Pages Mode: switches instantly between the pre-built 5,000-row QA Anomaly and Clean Synthetic snapshots.";
        runFeedback.className = "upload-feedback";
      } else {
        runFeedback.classList.add("hidden");
      }
    }
    modal.classList.remove("hidden");
  });
  document.getElementById("btn-close-modal").addEventListener("click", closeModal);
  document.getElementById("btn-cancel-modal").addEventListener("click", closeModal);

  document.getElementById("run-pipeline-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = document.getElementById("btn-submit-run");
    btn.disabled = true;
    btn.textContent = "Generating Demo Data...";
    if (runFeedback) {
      runFeedback.textContent = window.STATIC_PAGES_MODE
        ? "Loading selected static scenario..."
        : "Starting synthetic data generation & SQL pipeline...";
      runFeedback.className = "upload-feedback";
    }
    try {
      const scenario = document.getElementById("modal-scenario").value;
      const rows = Number(document.getElementById("modal-rows").value);
      const threshold = Number(document.getElementById("modal-threshold").value);

      if (window.STATIC_PAGES_MODE) {
        await loadStaticBundles(scenario === "clean" ? "clean" : "dirty");
        state.threshold = threshold;
        state.runId = null;
        state.selectedDate = null;
        closeModal();
        await loadMetadata();
        await refreshDashboard();
        return;
      }

      const jobRes = await fetchJSON("/api/pipeline/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rows, threshold, clean_data: scenario === "clean", generate_demo: true, async_job: true }),
      });
      if (jobRes.job_id) {
        const startedAt = Date.now();
        let pollErrors = 0;
        for (;;) {
          if (Date.now() - startedAt > 600_000) {
            throw new Error("Pipeline job timed out waiting for completion.");
          }
          await new Promise((r) => setTimeout(r, 600));
          let poll;
          try {
            poll = await fetchJSON(`/api/jobs/${encodeURIComponent(jobRes.job_id)}`);
            pollErrors = 0;
          } catch (pollErr) {
            if (pollErr.message === "Authentication required") throw pollErr;
            pollErrors += 1;
            if (pollErrors >= 8) throw pollErr;
            continue;
          }
          const st = poll?.job?.status;
          const elapsedSec = Math.round((Date.now() - startedAt) / 1000);
          if (runFeedback) {
            runFeedback.textContent = `Running SQL validation pipeline (${st || "RUNNING"}, ${elapsedSec}s)...`;
            runFeedback.className = "upload-feedback";
          }
          if (st === "SUCCEEDED") break;
          if (st === "FAILED") {
            throw new Error(poll.job.error_message || "Pipeline job failed.");
          }
        }
      }
      state.threshold = threshold;
      state.runId = null;
      state.selectedDate = null;
      closeModal();
      await loadMetadata();
      await refreshDashboard();
    } catch (err) {
      if (err.message === "Authentication required") {
        closeModal();
        return;
      }
      if (runFeedback) {
        runFeedback.textContent = err.message || "Failed to generate demo data.";
        runFeedback.className = "upload-feedback is-err";
      }
    } finally {
      btn.disabled = false;
      btn.textContent = "Generate Demo Data";
    }
  });

  // Compare Any Two Dates
  document.getElementById("btn-run-compare").addEventListener("click", async () => {
    const da = document.getElementById("compare-date-a").value;
    const db = document.getElementById("compare-date-b").value;
    if (!da || !db) return;
    const res = await fetchJSON(`/api/compare-dates?date_a=${encodeURIComponent(da)}&date_b=${encodeURIComponent(db)}`);
    document.getElementById("compare-summary").textContent =
      `Date A (${res.date_a}): ${fmtMoney(res.total_exposure_a)} | Date B (${res.date_b}): ${fmtMoney(res.total_exposure_b)} | Net Diff: ${res.total_diff >= 0 ? "+" : ""}${fmtMoney(res.total_diff)}`;
    document.querySelector("#compare-table tbody").innerHTML = res.rows
      .map(
        (r) => `
        <tr>
          <td><strong>${esc(r.product_id)}</strong> &middot; ${esc(r.product_name)}</td>
          <td>${esc(r.asset_class)}</td>
          <td class="num">${fmtMoney(r.exposure_a)}</td>
          <td class="num">${fmtMoney(r.exposure_b)}</td>
          <td class="num ${r.abs_diff >= 0 ? "pos-val" : "neg-val"}">${r.abs_diff >= 0 ? "+" : ""}${fmtMoney(r.abs_diff)}</td>
          <td class="num ${r.abs_diff >= 0 ? "pos-val" : "neg-val"}">${fmtSignedPct(r.pct_diff)}</td>
        </tr>
      `
      )
      .join("");
  });

  // Publish Gate Modal
  const pubModal = document.getElementById("publish-modal");
  const pubFeedback = document.getElementById("pub-feedback");
  const closePub = () => {
    pubModal.classList.add("hidden");
    pubFeedback.classList.add("hidden");
  };
  document.getElementById("btn-open-publish").addEventListener("click", () => {
    const crit = state.dashboard?.kpis?.critical_fail_count || 0;
    document.getElementById("pub-modal-desc").textContent =
      crit > 0
        ? `CRITICAL DQ check(s) failed (${crit}). Publishing as PUBLISHED_WITH_WAIVERS requires Admin approval and a reason.`
        : "Zero CRITICAL DQ checks failed. Ready to publish clean report.";
    pubFeedback.classList.add("hidden");
    pubModal.classList.remove("hidden");
  });
  document.getElementById("btn-close-pub").addEventListener("click", closePub);
  document.getElementById("btn-cancel-pub").addEventListener("click", closePub);
  document.getElementById("publish-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const runId = state.dashboard?.filters?.run_id;
    if (!runId) return;
    pubFeedback.classList.add("hidden");
    try {
      const resp = await fetch("/api/publish", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          run_id: runId,
          approved_by: document.getElementById("pub-approver").value,
          approver_role: document.getElementById("pub-role").value,
          approval_reason: document.getElementById("pub-reason").value || null,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "Publish failed");
      closePub();
      await refreshDashboard();
    } catch (err) {
      pubFeedback.textContent = err.message;
      pubFeedback.className = "upload-feedback is-err";
    }
  });

  // Admin Limit & Threshold Forms
  document.getElementById("admin-lim-scope").addEventListener("change", populateLimitEntitySelect);
  document.getElementById("prod-threshold-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const pid = document.getElementById("admin-prod-th-id").value;
    const val = Number(document.getElementById("admin-prod-th-val").value);
    await fetchJSON(`/api/admin/product-thresholds/${encodeURIComponent(pid)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dod_threshold_pct: val, updated_by: "admin" }),
    });
    await loadAdminTab();
    await refreshDashboard();
  });
  document.getElementById("admin-limit-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const scope = document.getElementById("admin-lim-scope").value;
    const url = scope === "product" ? "/api/admin/risk-limits" : "/api/admin/counterparty-limits";
    await fetchJSON(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        entity_id: document.getElementById("admin-lim-entity").value,
        limit_amount: Number(document.getElementById("admin-lim-amount").value),
        effective_from: document.getElementById("admin-lim-from").value,
        effective_to: document.getElementById("admin-lim-to").value || null,
      }),
    });
    await loadAdminTab();
    await refreshDashboard();
  });
  document.getElementById("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fb = document.getElementById("login-feedback");
    fb.classList.add("hidden");
    try {
      const resp = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: document.getElementById("login-username").value.trim(),
          password: document.getElementById("login-password").value,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "Login failed");
      document.getElementById("login-modal").classList.add("hidden");
      applyRbacUI({ username: data.username, role: data.role });
      await loadMetadata();
      await refreshDashboard();
    } catch (err) {
      fb.textContent = err.message;
      fb.classList.remove("hidden");
    }
  });

  document.getElementById("btn-logout").addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    applyRbacUI(null);
    showLoginModal();
  });
}

(async function init() {
  bindEvents();
  if (window.STATIC_PAGES_MODE) {
    applyRbacUI({ username: "github-pages-demo", role: "Viewer" });
    document.getElementById("btn-logout").classList.add("hidden");
    await loadMetadata();
    await refreshDashboard();
    return;
  }
  try {
    const me = await fetch("/api/auth/me");
    if (!me.ok) {
      showLoginModal();
      return;
    }
    const user = await me.json();
    applyRbacUI(user);
    await loadMetadata();
    await refreshDashboard();
  } catch {
    showLoginModal();
  }
})();
