"use strict";

const THEME_STORAGE_KEY = "milewise_theme_v1";

const state = {
  user: null,
  contracts: [],
  contract: null,
  projection: null,
  readings: [],
  plannedTrips: [],
  pendingConfirmations: [],
  chatMessages: [],
  inFlightTurns: [],
  nextTurnSeq: 1,
  sessionId: null,
  sessionBootstrap: null,
  activeTab: "dashboard",
  activeSubview: "chart",
  chartMode: "mom",
  chartRange: "12m",
  copilotVisible: true,
  activeFilter: "all",
  searchQuery: "",
  sortKey: "date",
  sortAsc: false,
  expandedReadingId: null,
  expandAllNotes: false,
  voidTargetId: null,
  guideLoaded: false,
  whatIfTripMiles: 0,
  seriesVisible: {
    allowance: true,
    actual: true,
    baseline: true,
    planned: true,
    whatif: true,
  },
};

const SVG_NS = "http://www.w3.org/2000/svg";

function el(tag, className, textValue) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (textValue !== undefined && textValue !== null) node.textContent = String(textValue);
  return node;
}

function svgEl(tag, attrs) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    node.setAttribute(k, String(v));
  }
  return node;
}

function elSvgText(x, y, value, extra = {}) {
  const txt = svgEl("text", { x, y, "font-size": 11, fill: "var(--ink-muted)", ...extra });
  txt.textContent = value;
  return txt;
}

function showToast(msg) {
  const banner = document.getElementById("status-toast");
  const text = document.getElementById("status-toast-text");
  if (!banner || !text) return;
  text.textContent = msg;
  banner.hidden = false;
}

function applyTheme(theme) {
  const normalized = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", normalized);
  const toggleBtn = document.getElementById("theme-toggle-btn");
  if (toggleBtn) {
    toggleBtn.textContent = normalized === "dark" ? "Daylight" : "Night Drive";
    toggleBtn.setAttribute("aria-pressed", normalized === "dark" ? "true" : "false");
  }
  try {
    localStorage.setItem(THEME_STORAGE_KEY, normalized);
  } catch {
    // Ignore storage quota / privacy mode restrictions
  }
}

function initTheme() {
  let saved = "light";
  try {
    saved = localStorage.getItem(THEME_STORAGE_KEY) || "light";
  } catch {
    saved = "light";
  }
  applyTheme(saved);
}

async function apiJson(url, options = {}) {
  const resp = await fetch(url, {
    credentials: "same-origin",
    headers: options.body instanceof FormData ? {} : { "Content-Type": "application/json" },
    ...options,
  });
  let data = null;
  try {
    data = await resp.json();
  } catch {
    data = null;
  }
  return { ok: resp.ok, status: resp.status, data };
}

function statusBadgeClass(status) {
  if (status === "active" || status === "on_track") return "badge badge-ok";
  if (status === "anomalous" || status === "caution") return "badge badge-warn";
  return "badge badge-danger";
}

function setActiveTab(tabName) {
  state.activeTab = tabName;
  const dashPanel = document.getElementById("panel-dashboard");
  const upPanel = document.getElementById("panel-upload");
  const guidePanel = document.getElementById("panel-guide");

  const tabs = [
    ["dashboard", document.getElementById("tab-btn-dashboard"), dashPanel],
    ["upload", document.getElementById("tab-btn-upload"), upPanel],
    ["guide", document.getElementById("tab-btn-guide"), guidePanel],
  ];
  for (const [key, btn, panel] of tabs) {
    const selected = key === tabName && Boolean(state.user);
    const guideAlways = key === "guide" && tabName === "guide";
    if (panel) panel.hidden = !(selected || guideAlways);
    if (btn) {
      btn.setAttribute("aria-pressed", key === tabName ? "true" : "false");
      btn.classList.toggle("tab-btn-active", key === tabName);
    }
  }
  for (const mBtn of document.querySelectorAll("[data-mobile-tab]")) {
    const active = mBtn.dataset.mobileTab === tabName;
    mBtn.setAttribute("aria-pressed", active ? "true" : "false");
  }
  if (tabName === "guide" && !state.guideLoaded) {
    loadGuide();
  }
}

function setActiveSubview(subviewName) {
  const normalized = ["chart", "ledger", "whatif"].includes(subviewName) ? subviewName : "chart";
  state.activeSubview = normalized;
  for (const key of ["chart", "ledger", "whatif"]) {
    const sec = document.getElementById(`subview-${key}`);
    const btn = document.getElementById(`subview-btn-${key}`);
    const selected = key === normalized;
    if (sec) sec.hidden = !selected;
    if (btn) {
      btn.setAttribute("aria-pressed", selected ? "true" : "false");
      btn.setAttribute("aria-selected", selected ? "true" : "false");
      btn.classList.toggle("tab-btn-active", selected);
    }
  }
}

function setCopilotVisible(visible) {
  state.copilotVisible = Boolean(visible);
  const rail = document.getElementById("copilot-rail");
  const root = document.getElementById("split-workspace");
  const btn = document.getElementById("copilot-toggle-btn");
  if (rail) rail.hidden = !state.copilotVisible;
  if (root) root.classList.toggle("split-workspace-collapsed", !state.copilotVisible);
  if (btn) {
    btn.textContent = state.copilotVisible ? "Hide Copilot" : "Show Copilot";
    btn.setAttribute("aria-pressed", state.copilotVisible ? "true" : "false");
  }
}

function renderHeader() {
  const userBadge = document.getElementById("user-badge");
  const signInLink = document.getElementById("sign-in-link");
  const signOutBtn = document.getElementById("sign-out-btn");
  const authGate = document.getElementById("auth-gate");
  const contractBadge = document.getElementById("contract-badge");
  const contractSelect = document.getElementById("contract-select");
  const copilotBtn = document.getElementById("copilot-toggle-btn");
  const logBtn = document.getElementById("open-log-btn");
  const mobileLogBtn = document.getElementById("mobile-log-btn");

  if (!state.user) {
    userBadge.textContent = "Signed out";
    signInLink.hidden = false;
    signOutBtn.hidden = true;
    authGate.hidden = state.activeTab === "guide";
    contractBadge.textContent = "Sign in to load lease ledger";
    contractSelect.hidden = true;
    if (copilotBtn) copilotBtn.hidden = true;
    if (logBtn) logBtn.disabled = true;
    if (mobileLogBtn) mobileLogBtn.disabled = true;
    return;
  }

  authGate.hidden = true;
  signInLink.hidden = true;
  signOutBtn.hidden = false;
  userBadge.textContent = state.user.email || state.user.user_id;
  if (copilotBtn) copilotBtn.hidden = !state.contract;
  if (logBtn) logBtn.disabled = !state.contract;
  if (mobileLogBtn) mobileLogBtn.disabled = !state.contract;

  if (state.contract) {
    contractBadge.textContent = `${state.contract.vehicle_name} | ${state.contract.duration_months} mo / ${Number(state.contract.total_miles_allowed).toLocaleString()} mi`;
  } else {
    contractBadge.textContent = "No active contract";
  }

  contractSelect.replaceChildren();
  for (const c of state.contracts) {
    const opt = el("option", "", `${c.vehicle_name} (${c.start_date})`);
    opt.value = c.contract_id;
    if (state.contract && c.contract_id === state.contract.contract_id) {
      opt.selected = true;
    }
    contractSelect.appendChild(opt);
  }
  contractSelect.hidden = state.contracts.length === 0;
}

function polarToCartesian(cx, cy, r, angleDeg) {
  const rad = ((angleDeg - 90) * Math.PI) / 180.0;
  return {
    x: cx + r * Math.cos(rad),
    y: cy + r * Math.sin(rad),
  };
}

function describeArc(cx, cy, r, startAngle, endAngle) {
  const start = polarToCartesian(cx, cy, r, endAngle);
  const end = polarToCartesian(cx, cy, r, startAngle);
  const largeArc = endAngle - startAngle <= 180 ? "0" : "1";
  return `M ${start.x.toFixed(2)} ${start.y.toFixed(2)} A ${r} ${r} 0 ${largeArc} 0 ${end.x.toFixed(2)} ${end.y.toFixed(2)}`;
}

function renderMileageGauge(contract, proj) {
  const svg = document.getElementById("mileage-gauge-svg");
  if (!svg) return;
  svg.replaceChildren();

  const startAngle = -110;
  const endAngle = 110;
  const sweep = endAngle - startAngle;
  const cx = 160;
  const cy = 148;
  const r = 116;

  const cap = Math.max(1, Number(contract.total_miles_allowed));
  const drivenRatio = Math.min(1.0, Math.max(0.0, Number(proj.miles_driven) / cap));
  const timeRatio = Math.min(1.0, Math.max(0.0, Number(proj.elapsed_days) / Math.max(1, Number(proj.total_days))));
  const projRatio = Math.min(1.0, Math.max(0.0, (Number(proj.projected_end_miles) + state.whatIfTripMiles) / cap));

  // Background track
  svg.appendChild(svgEl("path", {
    d: describeArc(cx, cy, r, startAngle, endAngle),
    fill: "none",
    stroke: "var(--surface-alt)",
    "stroke-width": 16,
    "stroke-linecap": "round",
  }));

  // Projected utilization soft indicator arc
  if (projRatio > 0.01) {
    svg.appendChild(svgEl("path", {
      d: describeArc(cx, cy, r, startAngle, startAngle + sweep * projRatio),
      fill: "none",
      stroke: projRatio >= 0.99 ? "var(--warn-fg)" : "var(--chart-actual)",
      "stroke-opacity": "0.28",
      "stroke-width": 16,
      "stroke-linecap": "round",
    }));
  }

  // Actual driven foreground arc
  if (drivenRatio > 0.005) {
    const arcColor = proj.status === "over_cap"
      ? "var(--danger-fg)"
      : proj.status === "caution"
        ? "var(--warn-fg)"
        : "var(--accent)";
    svg.appendChild(svgEl("path", {
      d: describeArc(cx, cy, r, startAngle, startAngle + sweep * drivenRatio),
      fill: "none",
      stroke: arcColor,
      "stroke-width": 16,
      "stroke-linecap": "round",
    }));
  }

  // Target prorated pace tick mark on the gauge ring
  const targetAngle = startAngle + sweep * timeRatio;
  const innerTick = polarToCartesian(cx, cy, r - 12, targetAngle);
  const outerTick = polarToCartesian(cx, cy, r + 12, targetAngle);
  svg.appendChild(svgEl("line", {
    x1: innerTick.x.toFixed(1),
    y1: innerTick.y.toFixed(1),
    x2: outerTick.x.toFixed(1),
    y2: outerTick.y.toFixed(1),
    stroke: "var(--ink)",
    "stroke-width": 2.5,
    "stroke-linecap": "round",
  }));

  const targetMi = Math.round(cap * timeRatio);
  const pctUsed = Math.round((Number(proj.miles_driven) / cap) * 100);
  svg.appendChild(elSvgText(cx, 22, `Prorated allowance today: ${targetMi.toLocaleString()} mi (${pctUsed}% used)`, {
    "text-anchor": "middle",
    "font-size": 11,
  }));
}

function renderDecisionMatrix() {
  const contract = state.contract;
  const proj = state.projection;
  const tbody = document.getElementById("decision-matrix-body");
  if (!tbody || !contract || !proj) return;
  tbody.replaceChildren();

  const totalWithWhatIf = Number(proj.projected_end_miles) + state.whatIfTripMiles;
  const overageMiles = Math.max(0, totalWithWhatIf - Number(contract.total_miles_allowed));
  const rate = Number(contract.excess_mile_rate_usd);
  const dispFee = Number(contract.disposition_fee_usd);
  const residual = Number(contract.residual_value_usd);
  const buyoutFee = Number(contract.purchase_option_fee_usd);

  const marketVal = Number(document.getElementById("whatif-market-input")?.value || 0);
  const prebuyRate = Number(document.getElementById("whatif-prebuy-input")?.value || 0);
  const taxPct = Number(document.getElementById("whatif-tax-input")?.value || 0);

  const turnInCost = overageMiles * rate + dispFee;
  const prebuyCost = overageMiles * prebuyRate + dispFee;
  const buyoutOutlay = residual * (1 + taxPct / 100) + buyoutFee;
  const buyoutNetEquity = marketVal - buyoutOutlay;

  const rows = [
    {
      name: "Scheduled Turn-In",
      outlay: `$${Math.round(turnInCost).toLocaleString()}`,
      note: `${Math.round(overageMiles).toLocaleString()} over mi @ $${rate.toFixed(2)} + $${Math.round(dispFee)} disp`,
      score: turnInCost,
    },
    {
      name: "Pre-Buy Extra Miles",
      outlay: `$${Math.round(prebuyCost).toLocaleString()}`,
      note: overageMiles > 0 ? `Saves $${Math.max(0, Math.round(turnInCost - prebuyCost)).toLocaleString()} (non-refundable)` : "No excess miles needed",
      score: prebuyCost,
    },
    {
      name: "Lease Buyout",
      outlay: `$${Math.round(buyoutOutlay).toLocaleString()}`,
      note: buyoutNetEquity >= 0
        ? `Est. +$${Math.round(buyoutNetEquity).toLocaleString()} equity vs. market`
        : `Est. -$${Math.abs(Math.round(buyoutNetEquity)).toLocaleString()} underwater vs. market`,
      score: buyoutNetEquity > 0 && overageMiles > 0 ? -buyoutNetEquity : turnInCost + 999999,
    },
  ];

  const minScore = Math.min(...rows.map((r) => r.score));
  for (const r of rows) {
    const tr = el("tr");
    const tdName = el("td");
    tdName.appendChild(document.createTextNode(r.name + " "));
    if (r.score === minScore) {
      tdName.appendChild(el("span", "badge badge-ok", "Best math"));
    }
    tr.appendChild(tdName);
    tr.appendChild(el("td", "tabular-num", r.outlay));
    tr.appendChild(el("td", "kpi-sub", r.note));
    tbody.appendChild(tr);
  }
}

function renderWhatIfSummary() {
  const contract = state.contract;
  const proj = state.projection;
  if (!contract || !proj) return;

  const sliderVal = elVal("whatif-trip-val");
  if (sliderVal) sliderVal.textContent = `+${state.whatIfTripMiles.toLocaleString()} mi`;

  const baseOver = Math.max(0, Number(proj.projected_end_miles) - Number(contract.total_miles_allowed));
  const newProj = Number(proj.projected_end_miles) + state.whatIfTripMiles;
  const newOver = Math.max(0, newProj - Number(contract.total_miles_allowed));
  const incrementalCost = (newOver - baseOver) * Number(contract.excess_mile_rate_usd);

  const costBadge = document.getElementById("whatif-trip-cost");
  if (costBadge) {
    costBadge.textContent = `+$${incrementalCost.toFixed(0)} est. excess`;
    costBadge.className = incrementalCost > 0 ? "badge badge-warn tabular-num" : "badge badge-ok tabular-num";
  }

  const projEl = document.getElementById("whatif-projected-end");
  if (projEl) projEl.textContent = `${Math.round(newProj).toLocaleString()} mi`;

  const saveTripBtn = document.getElementById("whatif-add-trip-btn");
  if (saveTripBtn) saveTripBtn.disabled = state.whatIfTripMiles <= 0;

  renderDecisionMatrix();
}

function elVal(id) {
  return document.getElementById(id);
}

function renderKpisAndChart() {
  const emptyCard = document.getElementById("empty-contract-card");
  const dashContent = document.getElementById("dashboard-content");
  const staleBanner = document.getElementById("stale-banner");
  const staleText = document.getElementById("stale-banner-text");

  if (!state.contract || !state.projection) {
    emptyCard.hidden = false;
    dashContent.hidden = true;
    staleBanner.hidden = true;
    return;
  }

  emptyCard.hidden = true;
  dashContent.hidden = false;

  const p = state.projection;
  const c = state.contract;

  const heroTitle = document.getElementById("hero-vehicle-title");
  if (heroTitle) heroTitle.textContent = c.vehicle_name;
  const heroDates = document.getElementById("hero-contract-dates");
  if (heroDates) heroDates.textContent = `${c.start_date} to ${c.end_date} (${c.duration_months} mo @ $${Number(c.excess_mile_rate_usd).toFixed(2)}/mi)`;

  const statusLabel = p.status === "over_cap" ? "Over Cap" : p.status === "caution" ? "Caution" : "On Track";
  const heroBadge = document.getElementById("hero-pace-badge");
  if (heroBadge) {
    heroBadge.textContent = statusLabel;
    heroBadge.className = statusBadgeClass(p.status);
  }

  if (p.is_stale_reading) {
    staleText.textContent = `Stale Odometer Alert: Last active check-in is ${p.days_since_last_reading} days old. Log a reading to keep pace accurate.`;
    staleBanner.hidden = false;
  } else {
    staleBanner.hidden = true;
  }

  const latestMiles = Number(c.start_odometer) + Number(p.miles_driven);
  document.getElementById("kpi-driven").textContent = `${Number(p.miles_driven).toLocaleString()} / ${Number(c.total_miles_allowed).toLocaleString()} mi`;
  document.getElementById("kpi-driven-sub").textContent = `Start odo: ${Number(c.start_odometer).toLocaleString()} mi | Latest: ${latestMiles.toLocaleString()} mi`;

  document.getElementById("kpi-pace").textContent = `${Number(p.trailing_daily_pace).toFixed(2)} mi/day`;
  document.getElementById("kpi-pace-sub").textContent = `Budget ${Number(p.daily_budget_miles).toFixed(2)} mi/day | ${p.remaining_days} days left`;

  const projEl = document.getElementById("kpi-projected");
  projEl.replaceChildren();
  projEl.appendChild(document.createTextNode(`${Math.round(p.projected_end_miles).toLocaleString()} mi `));
  projEl.appendChild(el("span", statusBadgeClass(p.status), statusLabel));
  document.getElementById("kpi-projected-sub").textContent = `Base ${Math.round(p.baseline_projected_miles).toLocaleString()} + ${Number(p.future_planned_miles).toLocaleString()} planned (${Math.round(p.projected_overage_miles).toLocaleString()} over)`;

  const estTurnIn = Number(p.estimated_overage_cost_usd) + Number(c.disposition_fee_usd);
  document.getElementById("kpi-lease-end").textContent = `$${Math.round(estTurnIn).toLocaleString()}`;
  document.getElementById("kpi-lease-end-sub").textContent = `Overage $${Number(p.estimated_overage_cost_usd).toFixed(0)} + Disp $${Number(c.disposition_fee_usd).toFixed(0)}`;

  // Initialize What-If matrix defaults once per contract switch
  const marketInput = document.getElementById("whatif-market-input");
  const prebuyInput = document.getElementById("whatif-prebuy-input");
  if (marketInput && (!marketInput.dataset.contractId || marketInput.dataset.contractId !== c.contract_id)) {
    marketInput.value = String(Math.round(Number(c.residual_value_usd) * 1.1));
    marketInput.dataset.contractId = c.contract_id;
  }
  if (prebuyInput && (!prebuyInput.dataset.contractId || prebuyInput.dataset.contractId !== c.contract_id)) {
    prebuyInput.value = (Number(c.excess_mile_rate_usd) * 0.72).toFixed(2);
    prebuyInput.dataset.contractId = c.contract_id;
  }

  const quickDate = document.getElementById("quick-odo-date");
  if (quickDate && !quickDate.value) {
    quickDate.value = new Date().toISOString().slice(0, 10);
  }

  const deltaBadge = document.getElementById("chart-delta-badge");
  const over = Math.round(p.projected_overage_miles);
  deltaBadge.textContent = over > 0 ? `+${over.toLocaleString()} mi projected overage` : "Within allowance";
  deltaBadge.className = over > 0 ? "badge badge-warn" : "badge badge-ok";

  renderMileageGauge(c, p);
  renderWhatIfSummary();
  renderBurnDownSvg(c, p);
}

const SHORT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function monthKeyFromUtcDate(dt) {
  return `${dt.getUTCFullYear()}-${String(dt.getUTCMonth() + 1).padStart(2, "0")}`;
}

function formatMonthLabel(monthKey) {
  const [yStr, mStr] = String(monthKey).split("-");
  const idx = Number(mStr) - 1;
  const mon = SHORT_MONTHS[idx] || mStr;
  return `${mon} '${String(yStr).slice(-2)}`;
}

function computeMonthlyBuckets(contract, readings, plannedTrips) {
  const monthlyBudget = Math.max(
    1,
    Math.round(Number(contract.total_miles_allowed) / Math.max(1, Number(contract.duration_months || 12)))
  );
  const byKey = new Map();
  const ensureBucket = (key, planned = false) => {
    let row = byKey.get(key);
    if (!row) {
      row = {
        key,
        label: formatMonthLabel(key),
        miles: 0,
        budget: monthlyBudget,
        odo: null,
        planned,
        note: "",
      };
      byKey.set(key, row);
    }
    if (!planned) row.planned = false;
    return row;
  };

  const activeReadings = [...(readings || [])]
    .filter((r) => r.status !== "voided" && r.reading_date)
    .sort((a, b) => a.reading_date.localeCompare(b.reading_date));

  let prevMs = Date.parse(`${contract.start_date}T00:00:00Z`);
  let prevMiles = Number(contract.start_odometer || 0);
  if (!Number.isFinite(prevMs) && activeReadings.length > 0) {
    prevMs = Date.parse(`${activeReadings[0].reading_date}T00:00:00Z`);
  }

  for (const r of activeReadings) {
    const currMs = Date.parse(`${r.reading_date}T00:00:00Z`);
    const currMiles = Number(r.reading_miles || prevMiles);
    const delta = Math.max(0, currMiles - prevMiles);
    const endKey = r.reading_date.slice(0, 7);

    if (!Number.isFinite(currMs) || !Number.isFinite(prevMs) || currMs <= prevMs) {
      const bucket = ensureBucket(endKey, false);
      bucket.miles += delta;
      bucket.odo = currMiles;
      if (r.note) bucket.note = r.note;
    } else {
      const totalSegMs = Math.max(86_400_000, currMs - prevMs);
      const startDt = new Date(prevMs);
      let cursor = Date.UTC(startDt.getUTCFullYear(), startDt.getUTCMonth(), 1);
      const segments = [];
      while (cursor <= currMs) {
        const cDt = new Date(cursor);
        const nextMonthMs = Date.UTC(cDt.getUTCFullYear(), cDt.getUTCMonth() + 1, 1);
        const segStart = Math.max(prevMs, cursor);
        const segEnd = Math.min(currMs, nextMonthMs);
        const weight = Math.max(1, (segEnd - segStart) / 86_400_000);
        segments.push({ key: monthKeyFromUtcDate(cDt), weight });
        cursor = nextMonthMs;
      }
      const totalWeight = segments.reduce((acc, s) => acc + s.weight, 0) || 1;
      let distributed = 0;
      segments.forEach((seg, idx) => {
        const share =
          idx === segments.length - 1
            ? Math.max(0, Math.round(delta - distributed))
            : Math.max(0, Math.round((delta * seg.weight) / totalWeight));
        distributed += share;
        const bucket = ensureBucket(seg.key, false);
        bucket.miles += share;
      });
      const endBucket = ensureBucket(endKey, false);
      endBucket.odo = currMiles;
      if (r.note) endBucket.note = r.note;
    }
    prevMs = currMs;
    prevMiles = currMiles;
  }

  for (const trip of plannedTrips || []) {
    if (trip.status === "cancelled" || !trip.planned_date) continue;
    const tKey = trip.planned_date.slice(0, 7);
    const bucket = ensureBucket(tKey, !byKey.has(tKey) || byKey.get(tKey).planned);
    bucket.miles += Math.max(0, Number(trip.trip_miles || 0));
    bucket.note = bucket.note ? `${bucket.note}; ${trip.title}` : `Planned: ${trip.title}`;
  }

  if (byKey.size === 0) {
    const fallbackKey = (contract.start_date || new Date().toISOString()).slice(0, 7);
    ensureBucket(fallbackKey, false).note = "No odometer check-ins yet";
  }

  const ordered = [...byKey.values()].sort((a, b) => a.key.localeCompare(b.key));
  let runningOdo = Number(contract.start_odometer || 0);
  for (const row of ordered) {
    if (row.odo === null) {
      runningOdo += row.miles;
      row.odo = runningOdo;
    } else {
      runningOdo = row.odo;
    }
  }
  return ordered;
}

function showInteractiveChartTooltip(px, py, headerTitle, badgeText, badgeCls, rows) {
  const tip = document.getElementById("chart-tooltip");
  const svg = document.getElementById("burn-down-svg");
  if (!tip || !svg || !svg.parentElement) return;
  tip.replaceChildren();
  const head = el("div", "tt-head");
  head.appendChild(el("span", "", headerTitle));
  if (badgeText) head.appendChild(el("span", `badge ${badgeCls}`, badgeText));
  tip.appendChild(head);

  const grid = el("div", "tt-grid");
  for (const [k, v] of rows) {
    grid.appendChild(el("span", "tt-label", k));
    grid.appendChild(el("span", "tt-val tabular-num", v));
  }
  tip.appendChild(grid);
  tip.hidden = false;

  const wrapRect = svg.parentElement.getBoundingClientRect();
  const svgRect = svg.getBoundingClientRect();
  if (wrapRect.width <= 0 || svgRect.width <= 0) return;
  const ttWidth = tip.offsetWidth || 244;
  const ttHeight = tip.offsetHeight || 132;
  const leftPx = (px / 760) * svgRect.width;
  const topPx = (py / 270) * svgRect.height;
  const rawLeft = leftPx + ttWidth + 20 > wrapRect.width ? leftPx - ttWidth - 14 : leftPx + 14;
  const clampedLeft = Math.max(8, Math.min(wrapRect.width - ttWidth - 8, rawLeft));
  const clampedTop = Math.max(8, Math.min(wrapRect.height - ttHeight - 8, topPx - 24));
  tip.style.left = `${clampedLeft}px`;
  tip.style.top = `${clampedTop}px`;
}

function hideChartTooltip() {
  const tip = document.getElementById("chart-tooltip");
  if (tip) tip.hidden = true;
}

function syncChartToolbarVisibility() {
  const isMom = state.chartMode === "mom";
  const rangeGrp = document.getElementById("mom-range-group");
  const seriesGrp = document.getElementById("burndown-series-group");
  const momLegend = document.getElementById("chart-legend-mom");
  const subTitle = document.getElementById("chart-subtitle");
  if (rangeGrp) rangeGrp.hidden = !isMom;
  if (seriesGrp) seriesGrp.hidden = isMom;
  if (momLegend) momLegend.hidden = !isMom;
  if (subTitle) {
    subTitle.textContent = isMom
      ? "Hover or focus any month column to inspect miles driven, monthly budget variance, and MoM deltas."
      : "Hover checkpoints or scrub along the cumulative trajectory against linear allowance and What-If delta.";
  }
  for (const btn of document.querySelectorAll("[data-chart-mode]")) {
    btn.setAttribute("aria-pressed", btn.dataset.chartMode === state.chartMode ? "true" : "false");
  }
  for (const btn of document.querySelectorAll("[data-chart-range]")) {
    btn.setAttribute("aria-pressed", btn.dataset.chartRange === state.chartRange ? "true" : "false");
  }
}

function renderBurnDownSvg(contract, proj) {
  syncChartToolbarVisibility();
  const svg = document.getElementById("burn-down-svg");
  if (!svg) return;
  svg.replaceChildren();
  hideChartTooltip();

  const x0 = 66;
  const x1 = 716;
  const yBottom = 224;
  const yTop = 26;

  if (state.chartMode === "mom") {
    const allBuckets = computeMonthlyBuckets(contract, state.readings, state.plannedTrips);
    const actualOnly = allBuckets.filter((b) => !b.planned);
    let data = allBuckets;
    if (state.chartRange === "6m") {
      const pool = actualOnly.length > 0 ? actualOnly : allBuckets;
      data = pool.slice(-6);
    } else if (state.chartRange === "12m") {
      const pool = actualOnly.length > 0 ? actualOnly : allBuckets;
      data = pool.slice(-12);
    }

    const budgetVal = data[0]?.budget || 1000;
    const maxVal = Math.max(budgetVal * 1.4, ...data.map((d) => d.miles), 500) * 1.12;
    const mapY = (m) => yBottom - (Math.min(Math.max(m, 0), maxVal) / maxVal) * (yBottom - yTop);
    const slotW = (x1 - x0) / Math.max(1, data.length);
    const barW = Math.min(36, Math.max(10, slotW * 0.62));

    svg.appendChild(svgEl("line", { x1: x0, y1: yBottom, x2: x1, y2: yBottom, stroke: "var(--chart-axis)", "stroke-width": 1.5 }));
    svg.appendChild(svgEl("line", { x1: x0, y1: yTop, x2: x0, y2: yBottom, stroke: "var(--chart-axis)", "stroke-width": 1.5 }));

    const yBudget = mapY(budgetVal);
    svg.appendChild(svgEl("line", { x1: x0, y1: yBudget, x2: x1, y2: yBudget, stroke: "var(--chart-axis)", "stroke-dasharray": "5 4" }));
    svg.appendChild(elSvgText(8, yBudget + 4, `${budgetVal.toLocaleString()} cap`));
    const yHalf = mapY(budgetVal / 2);
    svg.appendChild(svgEl("line", { x1: x0, y1: yHalf, x2: x1, y2: yHalf, stroke: "var(--chart-grid)", "stroke-dasharray": "3 4" }));
    svg.appendChild(elSvgText(14, yBottom + 4, "0 mi"));
    const topTick = Math.round(maxVal * 0.85);
    const yHigh = mapY(topTick);
    svg.appendChild(svgEl("line", { x1: x0, y1: yHigh, x2: x1, y2: yHigh, stroke: "var(--chart-grid)", "stroke-dasharray": "3 4" }));
    svg.appendChild(elSvgText(8, yHigh + 4, `${(topTick / 1000).toFixed(1).replace(/\.0$/, "")}k`));

    const hoverBand = svgEl("rect", { x: 0, y: yTop, width: slotW, height: yBottom - yTop, fill: "var(--accent)", opacity: 0, rx: 6 });
    svg.appendChild(hoverBand);

    const avgPts = [];
    data.forEach((d, idx) => {
      const cx = x0 + slotW * idx + slotW / 2;
      const bx = cx - barW / 2;
      const by = mapY(d.miles);
      const bh = Math.max(2, yBottom - by);
      const over = d.miles > d.budget;
      const fill = d.planned ? "var(--accent-tint)" : over ? "var(--warn-fg)" : "var(--accent)";
      svg.appendChild(svgEl("rect", {
        x: bx.toFixed(1),
        y: by.toFixed(1),
        width: barW.toFixed(1),
        height: bh.toFixed(1),
        rx: 5,
        fill,
        stroke: d.planned ? "var(--chart-whatif)" : "none",
        "stroke-dasharray": d.planned ? "4 3" : "none",
        "stroke-width": d.planned ? 1.8 : 0,
      }));

      const win = data.slice(Math.max(0, idx - 2), idx + 1);
      const avg = win.reduce((acc, row) => acc + row.miles, 0) / win.length;
      avgPts.push([cx, mapY(avg)]);

      const labelStep = data.length > 14 ? 2 : 1;
      if (idx % labelStep === 0 || idx === data.length - 1) {
        svg.appendChild(elSvgText(cx, 248, d.label, { "text-anchor": "middle" }));
      }
    });

    if (avgPts.length >= 2) {
      svg.appendChild(svgEl("polyline", {
        points: avgPts.map(([px, py]) => `${px.toFixed(1)},${py.toFixed(1)}`).join(" "),
        fill: "none",
        stroke: "var(--chart-actual)",
        "stroke-width": 2.4,
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
      }));
    }

    data.forEach((d, idx) => {
      const cx = x0 + slotW * idx + slotW / 2;
      const prev = idx > 0 ? data[idx - 1] : null;
      const momDiff = prev ? d.miles - prev.miles : 0;
      const momPct = prev && prev.miles > 0 ? ((momDiff / prev.miles) * 100).toFixed(1) : null;
      const variance = Math.round(d.miles - d.budget);
      const hit = svgEl("rect", {
        x: (x0 + slotW * idx).toFixed(1),
        y: yTop,
        width: slotW.toFixed(1),
        height: yBottom - yTop + 18,
        fill: "transparent",
        cursor: "pointer",
        tabindex: 0,
        role: "button",
        "data-month-key": d.key,
        "aria-label": `${d.label}: ${d.miles.toLocaleString()} miles`,
      });
      const activate = () => {
        hoverBand.setAttribute("x", (x0 + slotW * idx + 2).toFixed(1));
        hoverBand.setAttribute("width", Math.max(4, slotW - 4).toFixed(1));
        hoverBand.setAttribute("opacity", "0.10");
        showInteractiveChartTooltip(
          cx,
          mapY(d.miles),
          `${d.label}${d.planned ? " (Scheduled)" : ""}`,
          variance > 0 ? `+${variance.toLocaleString()} vs cap` : `${Math.abs(variance).toLocaleString()} under`,
          variance > 0 ? "badge-warn" : "badge-ok",
          [
            ["Driven", `${d.miles.toLocaleString()} mi`],
            ["Monthly budget", `${d.budget.toLocaleString()} mi`],
            ["MoM delta", prev ? `${momDiff >= 0 ? "+" : ""}${momDiff.toLocaleString()} mi${momPct !== null ? ` (${momPct}%)` : ""}` : "Baseline month"],
            ["Odometer end", `${Number(d.odo || 0).toLocaleString()} mi`],
            ["Note", d.note || "No note"],
          ]
        );
      };
      hit.addEventListener("mouseenter", activate);
      hit.addEventListener("focus", activate);
      hit.addEventListener("click", activate);
      hit.addEventListener("mouseleave", () => {
        hoverBand.setAttribute("opacity", "0");
        hideChartTooltip();
      });
      hit.addEventListener("blur", () => {
        hoverBand.setAttribute("opacity", "0");
        hideChartTooltip();
      });
      svg.appendChild(hit);
    });
    return;
  }

  const whatIfEnd = Number(proj.projected_end_miles) + state.whatIfTripMiles;
  const maxY = Math.max(
    Number(contract.total_miles_allowed),
    Number(proj.projected_end_miles),
    whatIfEnd,
    1000
  ) * 1.1;

  const totalDays = Math.max(1, Number(proj.total_days));
  const xNow = x0 + (x1 - x0) * (Math.max(1, Number(proj.elapsed_days)) / totalDays);

  const mapY = (miles) => yBottom - (Math.min(Math.max(miles, 0), maxY) / maxY) * (yBottom - yTop);
  const startDateMs = Date.parse(contract.start_date);
  const mapXForDate = (isoDate) => {
    const ms = Date.parse(isoDate);
    if (!Number.isFinite(ms) || !Number.isFinite(startDateMs)) return xNow;
    const days = Math.max(0, Math.min(totalDays, (ms - startDateMs) / 86_400_000));
    return x0 + (x1 - x0) * (days / totalDays);
  };

  const yCap = mapY(contract.total_miles_allowed);
  const yHalf = mapY(contract.total_miles_allowed / 2);
  const yNow = mapY(proj.miles_driven);
  const yBase = mapY(proj.baseline_projected_miles);
  const yEnd = mapY(proj.projected_end_miles);
  const yWhatIf = mapY(whatIfEnd);

  svg.appendChild(svgEl("line", { x1: x0, y1: yBottom, x2: x1, y2: yBottom, stroke: "var(--chart-axis)", "stroke-width": 1.5 }));
  svg.appendChild(svgEl("line", { x1: x0, y1: yTop, x2: x0, y2: yBottom, stroke: "var(--chart-axis)", "stroke-width": 1.5 }));
  svg.appendChild(svgEl("line", { x1: x0, y1: yCap, x2: x1, y2: yCap, stroke: "var(--chart-grid)", "stroke-dasharray": "4 4" }));
  svg.appendChild(svgEl("line", { x1: x0, y1: yHalf, x2: x1, y2: yHalf, stroke: "var(--chart-grid)", "stroke-dasharray": "4 4" }));

  svg.appendChild(elSvgText(8, yCap + 4, `${Math.round(contract.total_miles_allowed / 1000)}k cap`));
  svg.appendChild(elSvgText(8, yHalf + 4, `${Math.round(contract.total_miles_allowed / 2000)}k`));
  svg.appendChild(elSvgText(14, yBottom + 4, "0 mi"));

  if (state.seriesVisible.allowance) {
    svg.appendChild(svgEl("line", {
      x1: x0, y1: yBottom, x2: x1, y2: yCap,
      stroke: "var(--accent)", "stroke-width": 2.4, "stroke-dasharray": "6 4",
    }));
    svg.appendChild(svgEl("circle", { cx: x1, cy: yCap, r: 4, fill: "var(--accent)" }));
  }

  const activePoints = state.readings
    .filter((r) => r.status !== "voided")
    .sort((a, b) => a.reading_date.localeCompare(b.reading_date));

  let prevX = x0;
  let prevY = yBottom;
  const pointCoords = [];
  for (const r of activePoints) {
    const drivenAtPt = Math.max(0, Number(r.reading_miles) - Number(contract.start_odometer));
    const px = mapXForDate(r.reading_date);
    const py = mapY(drivenAtPt);
    if (state.seriesVisible.actual) {
      svg.appendChild(svgEl("line", {
        x1: prevX.toFixed(1), y1: prevY.toFixed(1), x2: px.toFixed(1), y2: py.toFixed(1),
        stroke: "var(--chart-actual)", "stroke-width": 3, "stroke-linecap": "round",
      }));
    }
    pointCoords.push({ px, py, r, drivenAtPt });
    prevX = px;
    prevY = py;
  }
  if (state.seriesVisible.actual && activePoints.length === 0) {
    svg.appendChild(svgEl("line", {
      x1: x0, y1: yBottom, x2: xNow, y2: yNow,
      stroke: "var(--chart-actual)", "stroke-width": 3,
    }));
  }

  const lastPtX = pointCoords.length > 0 ? pointCoords[pointCoords.length - 1].px : xNow;
  const lastPtY = pointCoords.length > 0 ? pointCoords[pointCoords.length - 1].py : yNow;

  if (state.seriesVisible.baseline) {
    svg.appendChild(svgEl("line", {
      x1: lastPtX.toFixed(1), y1: lastPtY.toFixed(1), x2: x1, y2: yBase.toFixed(1),
      stroke: "var(--warn-fg)", "stroke-width": 2.4, "stroke-dasharray": "5 3",
    }));
  }

  if (state.seriesVisible.planned) {
    svg.appendChild(svgEl("line", {
      x1: lastPtX.toFixed(1), y1: lastPtY.toFixed(1), x2: x1, y2: yEnd.toFixed(1),
      stroke: "var(--danger-fg)", "stroke-width": 2.4,
    }));
    svg.appendChild(svgEl("circle", { cx: x1, cy: yEnd, r: 5, fill: "var(--danger-fg)" }));
  }

  if (state.seriesVisible.whatif && state.whatIfTripMiles > 0) {
    svg.appendChild(svgEl("line", {
      x1: lastPtX.toFixed(1), y1: lastPtY.toFixed(1), x2: x1, y2: yWhatIf.toFixed(1),
      stroke: "var(--chart-whatif)", "stroke-width": 2.4, "stroke-dasharray": "3 3",
    }));
    svg.appendChild(svgEl("circle", { cx: x1, cy: yWhatIf, r: 5, fill: "var(--chart-whatif)" }));
  }

  const crosshair = svgEl("line", {
    x1: xNow, y1: yTop, x2: xNow, y2: yBottom,
    stroke: "var(--chart-axis)", "stroke-dasharray": "3 3", opacity: 0,
  });
  svg.appendChild(crosshair);

  const scrubSurface = svgEl("rect", {
    x: x0, y: yTop, width: x1 - x0, height: yBottom - yTop,
    fill: "transparent", cursor: "crosshair",
  });
  scrubSurface.addEventListener("mousemove", (evt) => {
    const rect = svg.getBoundingClientRect();
    if (rect.width <= 0) return;
    const svgX = Math.max(x0, Math.min(x1, ((evt.clientX - rect.left) / rect.width) * 760));
    const ratio = (svgX - x0) / (x1 - x0);
    const dayAtCursor = Math.round(ratio * totalDays);
    const allowAtCursor = Math.round(Number(contract.total_miles_allowed) * ratio);
    const projAtCursor = svgX <= lastPtX
      ? Math.round((Number(proj.miles_driven) * (svgX - x0)) / Math.max(1, lastPtX - x0))
      : Math.round(Number(proj.miles_driven) + ((whatIfEnd - Number(proj.miles_driven)) * (svgX - lastPtX)) / Math.max(1, x1 - lastPtX));
    const diff = projAtCursor - allowAtCursor;
    crosshair.setAttribute("x1", svgX.toFixed(1));
    crosshair.setAttribute("x2", svgX.toFixed(1));
    crosshair.setAttribute("opacity", "1");
    showInteractiveChartTooltip(
      svgX,
      mapY(projAtCursor),
      `Day ${dayAtCursor} of ${totalDays}`,
      diff > 0 ? `+${diff.toLocaleString()} over cap` : `${Math.abs(diff).toLocaleString()} under`,
      diff > 0 ? "badge-warn" : "badge-ok",
      [
        ["Trajectory", `${projAtCursor.toLocaleString()} mi`],
        ["Prorated cap", `${allowAtCursor.toLocaleString()} mi`],
        ["End w/ what-if", `${Math.round(whatIfEnd).toLocaleString()} mi`],
      ]
    );
  });
  scrubSurface.addEventListener("mouseleave", () => {
    crosshair.setAttribute("opacity", "0");
    hideChartTooltip();
  });
  svg.appendChild(scrubSurface);

  for (const pt of pointCoords) {
    const dot = svgEl("circle", {
      cx: pt.px.toFixed(1),
      cy: pt.py.toFixed(1),
      r: 5.5,
      fill: "var(--chart-actual)",
      stroke: "var(--surface)",
      "stroke-width": 2,
      tabindex: "0",
      role: "button",
      "aria-label": `${pt.r.reading_date}: ${Number(pt.r.reading_miles).toLocaleString()} mi`,
    });
    const activatePt = () => {
      crosshair.setAttribute("x1", pt.px.toFixed(1));
      crosshair.setAttribute("x2", pt.px.toFixed(1));
      crosshair.setAttribute("opacity", "1");
      showInteractiveChartTooltip(
        pt.px,
        pt.py,
        `${pt.r.reading_date} (${pt.r.status})`,
        `${Number(pt.r.miles_per_day).toFixed(1)} mi/day`,
        pt.r.status === "active" ? "badge-ok" : "badge-warn",
        [
          ["Odometer", `${Number(pt.r.reading_miles).toLocaleString()} mi`],
          ["Driven total", `${pt.drivenAtPt.toLocaleString()} mi`],
          ["Segment delta", `+${Number(pt.r.delta_miles).toLocaleString()} mi`],
        ]
      );
    };
    dot.addEventListener("mouseenter", activatePt);
    dot.addEventListener("focus", activatePt);
    dot.addEventListener("click", activatePt);
    dot.addEventListener("mouseleave", () => {
      crosshair.setAttribute("opacity", "0");
      hideChartTooltip();
    });
    dot.addEventListener("blur", () => {
      crosshair.setAttribute("opacity", "0");
      hideChartTooltip();
    });
    svg.appendChild(dot);
  }

  svg.appendChild(elSvgText(x0, 250, `Start (${contract.start_date})`));
  svg.appendChild(elSvgText(Math.max(x0 + 80, lastPtX - 36), 250, `Day ${proj.elapsed_days} (${Math.round(proj.miles_driven / 1000)}k)`));
  svg.appendChild(elSvgText(x1 - 92, 250, `Maturity (${Math.round(whatIfEnd / 1000)}k)`));
}

function updateSortIndicators() {
  for (const key of ["date", "miles", "delta", "pace"]) {
    const span = document.getElementById(`sort-ind-${key}`);
    if (!span) continue;
    span.textContent = state.sortKey === key ? (state.sortAsc ? "▲" : "▼") : "";
  }
}

function renderLedger() {
  const tbody = document.getElementById("ledger-tbody");
  const countBadge = document.getElementById("ledger-count-badge");
  tbody.replaceChildren();
  updateSortIndicators();

  const q = state.searchQuery.trim().toLowerCase();
  const filtered = state.readings.filter((r) => {
    const statusOk = state.activeFilter === "all" || r.status === state.activeFilter;
    if (!statusOk) return false;
    if (!q) return true;
    const hay = `${r.reading_date} ${r.note || ""} ${r.voided_reason || ""} ${r.status}`.toLowerCase();
    return hay.includes(q);
  });

  if (countBadge) {
    countBadge.textContent = `${filtered.length} of ${state.readings.length} entries`;
  }

  const sorted = [...filtered].sort((a, b) => {
    const keyMap = {
      date: "reading_date",
      miles: "reading_miles",
      delta: "delta_miles",
      pace: "miles_per_day",
    };
    const field = keyMap[state.sortKey] || "reading_date";
    const av = a[field];
    const bv = b[field];
    if (av < bv) return state.sortAsc ? -1 : 1;
    if (av > bv) return state.sortAsc ? 1 : -1;
    return 0;
  });

  if (sorted.length === 0) {
    const row = el("tr");
    const cell = el("td", "kpi-sub", "No odometer readings match the active filter or search query.");
    cell.colSpan = 6;
    row.appendChild(cell);
    tbody.appendChild(row);
    return;
  }

  const dailyBudget = Number(state.projection?.daily_budget_miles || 35);

  for (const r of sorted) {
    const tr = el("tr");
    tr.appendChild(el("td", "", r.reading_date));
    tr.appendChild(el("td", "", `${Number(r.reading_miles).toLocaleString()} mi`));
    tr.appendChild(el("td", "", `+${Number(r.delta_miles).toLocaleString()}`));

    const tdPace = el("td");
    const paceVal = Number(r.miles_per_day);
    tdPace.appendChild(el("div", "", paceVal.toFixed(2)));
    const barTrack = el("div", "pace-bar-track");
    const barFill = el("div", paceVal > dailyBudget * 1.1 ? "pace-bar-fill pace-bar-fill-over" : "pace-bar-fill");
    barFill.style.width = `${Math.min(100, Math.round((paceVal / Math.max(1, dailyBudget * 2)) * 100))}%`;
    barTrack.appendChild(barFill);
    tdPace.appendChild(barTrack);
    tr.appendChild(tdPace);

    const tdStatus = el("td");
    tdStatus.appendChild(el("span", statusBadgeClass(r.status), r.status));
    tr.appendChild(tdStatus);

    const tdActions = el("td");
    const isExpanded = state.expandAllNotes || state.expandedReadingId === r.reading_id;
    const toggleBtn = el("button", "note-toggle", isExpanded ? "Hide note" : "View note");
    toggleBtn.type = "button";
    toggleBtn.addEventListener("click", () => {
      state.expandAllNotes = false;
      const expandBtn = document.getElementById("expand-all-notes-btn");
      if (expandBtn) expandBtn.setAttribute("aria-pressed", "false");
      state.expandedReadingId = state.expandedReadingId === r.reading_id ? null : r.reading_id;
      renderLedger();
    });
    tdActions.appendChild(toggleBtn);

    if (r.status !== "voided") {
      tdActions.appendChild(document.createTextNode(" · "));
      const voidBtn = el("button", "note-toggle", "Void / Correct");
      voidBtn.type = "button";
      voidBtn.addEventListener("click", () => openVoidDialog(r));
      tdActions.appendChild(voidBtn);
    }

    if (isExpanded) {
      const detail = el("div", "kpi-sub note-detail", r.note || r.voided_reason || "No notes recorded.");
      tdActions.appendChild(detail);
    }
    tr.appendChild(tdActions);
    tbody.appendChild(tr);
  }
}

function renderTrips() {
  const list = document.getElementById("trips-list");
  const badge = document.getElementById("trips-total-badge");
  list.replaceChildren();
  const active = state.plannedTrips.filter((t) => t.status === "planned");
  const total = active.reduce((acc, t) => acc + Number(t.trip_miles || 0), 0);
  badge.textContent = `${total.toLocaleString()} mi scheduled`;

  if (state.plannedTrips.length === 0) {
    list.appendChild(el("div", "kpi-sub", "No future planned trips confirmed yet. Use the Road-Trip Simulator or the form below to schedule one."));
    return;
  }

  for (const trip of state.plannedTrips) {
    const row = el("div", "trip-row");
    row.appendChild(el("strong", "", `${trip.title}`));
    row.appendChild(el("span", "kpi-sub tabular-num", `${trip.planned_date} | +${Number(trip.trip_miles).toLocaleString()} mi (${trip.status})`));
    list.appendChild(row);
  }
}

function describeExpiry(item) {
  const parts = [];
  const turns = Number(item.expires_in_turns);
  if (Number.isFinite(turns) && turns > 0) {
    parts.push(`after ${turns} more ${turns === 1 ? "message" : "messages"}`);
  }
  const when = item.expires_at ? new Date(item.expires_at) : null;
  if (when && !Number.isNaN(when.getTime())) {
    parts.push(`on ${when.toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}`);
  }
  return parts.length ? `Expires ${parts.join(" or ")}` : "";
}

function renderHitlCards() {
  const box = document.getElementById("hitl-container");
  const pendingBadge = document.getElementById("hitl-pending-badge");
  box.replaceChildren();
  const count = state.pendingConfirmations.length;
  if (pendingBadge) {
    pendingBadge.hidden = count === 0;
    pendingBadge.textContent = `${count} Pending`;
  }
  for (const item of state.pendingConfirmations) {
    const card = el("div", "hitl-card");
    card.appendChild(el("strong", "", `Approval Required: ${item.tool_name}`));

    if (item.hint) {
      card.appendChild(el("div", "kpi-sub", item.hint));
    }
    const expiryText = describeExpiry(item);
    if (expiryText) {
      card.appendChild(el("div", "kpi-sub", expiryText));
    }

    const argsPre = el("pre", "hitl-args", JSON.stringify({ args: item.args, payload: item.payload }, null, 2));
    card.appendChild(argsPre);

    const actions = el("div", "hitl-actions");
    const approveBtn = el("button", "btn btn-primary btn-sm", "Approve");
    approveBtn.type = "button";
    approveBtn.addEventListener("click", () => resumeHitl(item, true));

    const rejectBtn = el("button", "btn btn-sm", "Reject");
    rejectBtn.type = "button";
    rejectBtn.addEventListener("click", () => resumeHitl(item, false));

    actions.append(approveBtn, rejectBtn);
    card.appendChild(actions);
    box.appendChild(card);
  }
}

function appendInlineMarkdown(parent, text) {
  const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/g;
  let lastIdx = 0;
  let match;
  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIdx) {
      parent.appendChild(document.createTextNode(text.slice(lastIdx, match.index)));
    }
    const tok = match[0];
    if (tok.startsWith("**") && tok.endsWith("**")) {
      parent.appendChild(el("strong", "", tok.slice(2, -2)));
    } else if (tok.startsWith("`") && tok.endsWith("`")) {
      parent.appendChild(el("code", "", tok.slice(1, -1)));
    } else if (tok.startsWith("*") && tok.endsWith("*")) {
      const em = document.createElement("em");
      em.textContent = tok.slice(1, -1);
      parent.appendChild(em);
    }
    lastIdx = tokenRe.lastIndex;
  }
  if (lastIdx < text.length) {
    parent.appendChild(document.createTextNode(text.slice(lastIdx)));
  }
}

function splitMarkdownTableRow(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}

function renderMarkdownInto(container, markdown) {
  container.replaceChildren();
  const lines = String(markdown || "").replace(/\r\n/g, "\n").split("\n");
  let i = 0;
  while (i < lines.length) {
    const trimmed = lines[i].trim();
    if (!trimmed) {
      i += 1;
      continue;
    }
    if (/^(-{3,}|\*{3,})$/.test(trimmed)) {
      container.appendChild(document.createElement("hr"));
      i += 1;
      continue;
    }
    const headingMatch = /^(#{1,4})\s+(.*)$/.exec(trimmed);
    if (headingMatch) {
      const h = document.createElement(headingMatch[1].length <= 2 ? "h3" : "h4");
      appendInlineMarkdown(h, headingMatch[2]);
      container.appendChild(h);
      i += 1;
      continue;
    }
    if (/^>\s?/.test(trimmed)) {
      const bq = document.createElement("blockquote");
      const qLines = [];
      while (i < lines.length && /^>\s?/.test(lines[i].trim())) {
        qLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i += 1;
      }
      appendInlineMarkdown(bq, qLines.join(" "));
      container.appendChild(bq);
      continue;
    }
    if (
      trimmed.startsWith("|") &&
      i + 1 < lines.length &&
      /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])
    ) {
      const headers = splitMarkdownTableRow(trimmed);
      i += 2;
      const wrap = el("div", "md-table-wrap");
      const table = el("table", "md-table");
      const thead = document.createElement("thead");
      const htr = document.createElement("tr");
      for (const hdr of headers) {
        const th = document.createElement("th");
        appendInlineMarkdown(th, hdr);
        htr.appendChild(th);
      }
      thead.appendChild(htr);
      table.appendChild(thead);
      const tbody = document.createElement("tbody");
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        const cells = splitMarkdownTableRow(lines[i]);
        const tr = document.createElement("tr");
        headers.forEach((_, idx) => {
          const td = document.createElement("td");
          appendInlineMarkdown(td, cells[idx] || "");
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
        i += 1;
      }
      table.appendChild(tbody);
      wrap.appendChild(table);
      container.appendChild(wrap);
      continue;
    }
    if (/^[-*]\s+/.test(trimmed)) {
      const ul = document.createElement("ul");
      while (i < lines.length && /^[-*]\s+/.test(lines[i].trim())) {
        const li = document.createElement("li");
        appendInlineMarkdown(li, lines[i].trim().replace(/^[-*]\s+/, ""));
        ul.appendChild(li);
        i += 1;
      }
      container.appendChild(ul);
      continue;
    }
    if (/^\d+\.\s+/.test(trimmed)) {
      const ol = document.createElement("ol");
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        const li = document.createElement("li");
        appendInlineMarkdown(li, lines[i].trim().replace(/^\d+\.\s+/, ""));
        ol.appendChild(li);
        i += 1;
      }
      container.appendChild(ol);
      continue;
    }
    const paraLines = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^(#{1,4}\s+|[-*]\s+|\d+\.\s+|>\s?|\||-{3,}$|\*{3,}$)/.test(lines[i].trim())
    ) {
      paraLines.push(lines[i].trim());
      i += 1;
    }
    const p = document.createElement("p");
    appendInlineMarkdown(p, paraLines.join(" "));
    container.appendChild(p);
  }
}

function renderChat() {
  const list = document.getElementById("chat-list");
  list.replaceChildren();
  if (state.chatMessages.length === 0) {
    const welcome = el("div", "chat-msg");
    const roleBar = el("div", "chat-role-bar");
    roleBar.appendChild(el("span", "", "MileWise Concierge"));
    welcome.appendChild(roleBar);
    const body = el("div", "md-body");
    renderMarkdownInto(
      body,
      "Pick a prompt above or ask about **turn-in vs. buyout math**, a **road trip**, or **logging an odometer checkpoint**."
    );
    welcome.appendChild(body);
    list.appendChild(welcome);
    return;
  }

  for (const msg of state.chatMessages) {
    const bubble = el("div", msg.role === "user" ? "chat-msg chat-msg-user" : "chat-msg");
    const roleBar = el("div", "chat-role-bar");
    roleBar.appendChild(el("span", "", msg.role === "user" ? "You" : "MileWise Concierge"));
    if (msg.role !== "user" && Array.isArray(msg.tools) && msg.tools.length > 0) {
      const uniqueTools = [...new Set(msg.tools)];
      roleBar.appendChild(el("span", "badge badge-ok", `Grounded: ${uniqueTools[0]}`));
    }
    bubble.appendChild(roleBar);
    if (msg.role === "user") {
      bubble.appendChild(document.createTextNode(msg.text));
    } else {
      const body = el("div", "md-body");
      renderMarkdownInto(body, msg.text);
      bubble.appendChild(body);
    }
    list.appendChild(bubble);
  }
  list.scrollTop = list.scrollHeight;
}

function updateContractPreview() {
  const monthsRaw = Number(document.getElementById("c-months")?.value);
  const totalMiles = Number(document.getElementById("c-miles")?.value);
  const startRaw = document.getElementById("c-start-date")?.value;
  const endRaw = document.getElementById("c-end-date")?.value;
  const annEl = document.getElementById("preview-annual-rate");
  const dayEl = document.getElementById("preview-daily-rate");

  if (!Number.isFinite(monthsRaw) || monthsRaw <= 0 || !Number.isFinite(totalMiles) || totalMiles <= 0) {
    if (annEl) annEl.textContent = "--";
    if (dayEl) dayEl.textContent = "--";
    return;
  }

  let days = Math.round((monthsRaw * 365) / 12);
  if (startRaw && endRaw) {
    const diff = (Date.parse(endRaw) - Date.parse(startRaw)) / 86_400_000;
    if (Number.isFinite(diff) && diff > 0) days = diff;
  }

  const annual = Math.round((totalMiles * 12) / monthsRaw);
  const daily = totalMiles / Math.max(1, days);
  if (annEl) annEl.textContent = `${annual.toLocaleString()} mi/yr`;
  if (dayEl) dayEl.textContent = `${daily.toFixed(2)} mi/day`;
}

async function loadDashboard(contractId = null) {
  const params = new URLSearchParams();
  if (contractId || (state.contract && state.contract.contract_id)) {
    params.set("contract_id", contractId || state.contract.contract_id);
  }
  if (state.sessionId) {
    params.set("session_id", state.sessionId);
  }
  const qs = params.toString() ? `?${params.toString()}` : "";
  const res = await apiJson(`/api/dashboard${qs}`);
  if (res.status === 401) {
    state.user = null;
    state.contract = null;
    renderHeader();
    setActiveTab(state.activeTab === "guide" ? "guide" : "dashboard");
    return;
  }
  if (!res.ok || !res.data) {
    showToast((res.data && res.data.detail) || "Failed to load dashboard.");
    return;
  }

  state.user = res.data.user;
  state.contracts = res.data.contracts || [];
  state.contract = res.data.contract;
  state.projection = res.data.projection;
  state.readings = res.data.readings || [];
  state.plannedTrips = res.data.planned_trips || [];
  state.pendingConfirmations = res.data.pending_confirmations || [];

  renderHeader();
  setActiveTab(state.activeTab);
  setActiveSubview(state.activeSubview);
  setCopilotVisible(state.copilotVisible);
  renderKpisAndChart();
  renderLedger();
  renderTrips();
  renderHitlCards();
  renderChat();
}

function renderTypingStatus() {
  const typing = document.getElementById("chat-typing");
  const list = document.getElementById("chat-typing-list");
  if (!typing) return;
  if (list) list.replaceChildren();
  if (state.inFlightTurns.length === 0) {
    typing.hidden = true;
    return;
  }
  typing.hidden = false;
  if (!list) return;
  state.inFlightTurns.forEach((turn, idx) => {
    const prefix = idx === 0 ? "Active" : `Queued (#${idx})`;
    const row = el("div", idx === 0 ? "chat-typing-item" : "chat-typing-item chat-typing-queued", `${prefix}: ${turn.label}`);
    list.appendChild(row);
  });
}

function enqueueInFlightTurn(label) {
  const id = state.nextTurnSeq++;
  state.inFlightTurns.push({ id, label });
  renderTypingStatus();
  return id;
}

function finishInFlightTurn(id) {
  state.inFlightTurns = state.inFlightTurns.filter((t) => t.id !== id);
  renderTypingStatus();
}

async function submitChatPrompt(msg) {
  const clean = msg.trim();
  if (!clean) return;
  const snippet = clean.length > 42 ? `${clean.slice(0, 42)}...` : clean;
  const turnId = enqueueInFlightTurn(snippet);

  state.chatMessages.push({ role: "user", text: clean });
  renderChat();

  // Only the first message may create the server session. Later messages wait
  // for its session id so rapid sends cannot split into separate conversations.
  while (!state.sessionId && state.sessionBootstrap) {
    await state.sessionBootstrap;
  }
  let releaseBootstrap = null;
  if (!state.sessionId) {
    state.sessionBootstrap = new Promise((resolve) => {
      releaseBootstrap = resolve;
    });
  }

  try {
    const res = await apiJson("/api/chat", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        contract_id: state.contract ? state.contract.contract_id : null,
        message: clean,
      }),
    });
    if (!res.ok || !res.data) {
      showToast((res.data && res.data.detail) || "Chat request failed.");
      return;
    }
    state.sessionId = res.data.session_id;
    state.pendingConfirmations = res.data.pending_confirmations || [];
    const usedTools = (res.data.tool_results || []).map((t) => t.tool).filter(Boolean);
    state.chatMessages.push({ role: "assistant", text: res.data.reply, tools: usedTools });
    renderChat();
    renderHitlCards();
    await loadDashboard(state.contract ? state.contract.contract_id : null);
  } finally {
    if (releaseBootstrap) {
      state.sessionBootstrap = null;
      releaseBootstrap();
    }
    finishInFlightTurn(turnId);
  }
}

async function resumeHitl(item, confirmed) {
  const actionLabel = confirmed ? `Approving ${item.tool_name}` : `Rejecting ${item.tool_name}`;
  const turnId = enqueueInFlightTurn(actionLabel);
  try {
    const res = await apiJson("/api/hitl/resume", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        invocation_id: item.invocation_id,
        function_call_id: item.approval_id,
        confirmed,
      }),
    });
    if (!res.ok || !res.data) {
      showToast((res.data && res.data.detail) || "Could not resume confirmation.");
      return;
    }
    state.pendingConfirmations = res.data.pending_confirmations || [];
    if (res.data.reply) {
      const usedTools = (res.data.tool_results || []).map((t) => t.tool).filter(Boolean);
      state.chatMessages.push({ role: "assistant", text: res.data.reply, tools: usedTools });
    }
    if (res.data.ok === false) {
      showToast(res.data.error || res.data.reply || "Confirmed action failed to apply.");
    } else {
      showToast(confirmed ? "Approved and persisted to ledger." : "Action rejected cleanly; zero changes written.");
    }
    await loadDashboard(state.contract ? state.contract.contract_id : null);
  } finally {
    finishInFlightTurn(turnId);
  }
}

function openVoidDialog(reading) {
  state.voidTargetId = reading.reading_id;
  document.getElementById("void-target-label").textContent = `Target entry: ${reading.reading_date} | ${Number(reading.reading_miles).toLocaleString()} mi`;
  document.getElementById("void-reason").value = "";
  document.getElementById("void-replacement").value = "";
  document.getElementById("void-dialog").showModal();
}

function openReadingDialog(prefill = null) {
  const today = new Date().toISOString().slice(0, 10);
  document.getElementById("r-date").value = (prefill && prefill.reading_date) || today;
  document.getElementById("r-miles").value = prefill && prefill.reading_miles != null ? String(prefill.reading_miles) : "";
  document.getElementById("r-note").value = (prefill && prefill.note) || "";
  if (prefill && prefill.anomalyFlags && prefill.anomalyFlags.length > 0) {
    document.getElementById("r-anomaly-flags").textContent = `Flags: ${prefill.anomalyFlags.join(", ")}. Confirm intentionally before saving.`;
    document.getElementById("r-anomaly-box").hidden = false;
  } else {
    document.getElementById("r-anomaly-box").hidden = true;
  }
  document.getElementById("r-confirm-anomaly").checked = false;
  document.getElementById("reading-dialog").showModal();
}

async function loadGuide() {
  const res = await apiJson("/api/guide");
  if (!res.ok || !res.data) return;
  const container = document.getElementById("guide-sections");
  const toc = document.getElementById("guide-toc");
  container.replaceChildren();
  if (toc) toc.replaceChildren();

  const sections = res.data.sections || [];
  sections.forEach((sec, idx) => {
    const cleanTitle = String(sec.title || "").replaceAll("\u2014", ":");
    const cleanCaption = String(sec.caption || "").replaceAll("\u2014", ":");
    const anchorId = `guide-sec-${idx + 1}`;

    if (toc) {
      const jumpBtn = el("button", "pill", `${String(idx + 1).padStart(2, "0")} ${cleanTitle}`);
      jumpBtn.type = "button";
      jumpBtn.addEventListener("click", () => {
        document.getElementById(anchorId)?.scrollIntoView({ behavior: "smooth", block: "start" });
      });
      toc.appendChild(jumpBtn);
    }

    const card = el("article", "guide-row-card");
    card.id = anchorId;

    const textCol = el("div");
    textCol.appendChild(el("div", "guide-num", `Workflow ${String(idx + 1).padStart(2, "0")}`));
    textCol.appendChild(el("h3", "card-title", cleanTitle));
    textCol.appendChild(el("p", "kpi-sub", cleanCaption));
    const ul = el("ul", "guide-steps");
    for (const stepText of sec.steps || []) {
      ul.appendChild(el("li", "", String(stepText).replaceAll("\u2014", ":")));
    }
    textCol.appendChild(ul);
    card.appendChild(textCol);

    if (sec.image) {
      const img = el("img", "guide-img");
      img.src = sec.image;
      img.alt = cleanCaption || cleanTitle;
      img.loading = "lazy";
      card.appendChild(img);
    }
    container.appendChild(card);
  });
  state.guideLoaded = true;
}

function wireEvents() {
  document.getElementById("tab-btn-dashboard").addEventListener("click", () => setActiveTab("dashboard"));
  document.getElementById("tab-btn-upload").addEventListener("click", () => setActiveTab("upload"));
  document.getElementById("tab-btn-guide").addEventListener("click", () => setActiveTab("guide"));
  document.getElementById("empty-goto-upload-btn").addEventListener("click", () => setActiveTab("upload"));
  document.getElementById("auth-guide-btn")?.addEventListener("click", () => setActiveTab("guide"));

  for (const mBtn of document.querySelectorAll("[data-mobile-tab]")) {
    mBtn.addEventListener("click", () => setActiveTab(mBtn.dataset.mobileTab));
  }

  document.getElementById("theme-toggle-btn")?.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    applyTheme(current === "dark" ? "light" : "dark");
  });

  document.getElementById("status-toast-close").addEventListener("click", () => {
    document.getElementById("status-toast").hidden = true;
  });
  document.getElementById("stale-dismiss-btn").addEventListener("click", () => {
    document.getElementById("stale-banner").hidden = true;
  });
  document.getElementById("stale-checkin-btn").addEventListener("click", () => openReadingDialog());
  document.getElementById("open-log-btn").addEventListener("click", () => openReadingDialog());
  document.getElementById("mobile-log-btn")?.addEventListener("click", () => openReadingDialog());

  document.getElementById("sign-out-btn").addEventListener("click", async () => {
    await apiJson("/auth/logout", { method: "POST", body: JSON.stringify({}) });
    state.user = null;
    state.contracts = [];
    state.contract = null;
    state.sessionId = null;
    renderHeader();
    setActiveTab("dashboard");
  });

  document.getElementById("contract-select").addEventListener("change", async (evt) => {
    state.whatIfTripMiles = 0;
    const slider = document.getElementById("whatif-trip-slider");
    if (slider) slider.value = "0";
    await loadDashboard(evt.target.value);
  });

  // Inline Quick Odometer Check-In
  document.getElementById("quick-odo-form")?.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    if (!state.contract) return;
    const miles = Number(document.getElementById("quick-odo-miles").value);
    const readingDate = document.getElementById("quick-odo-date").value;
    const res = await apiJson("/api/readings", {
      method: "POST",
      body: JSON.stringify({
        contract_id: state.contract.contract_id,
        reading_miles: miles,
        reading_date: readingDate,
        note: "Quick cockpit check-in",
        confirm_anomaly: false,
      }),
    });
    if ((res.status === 202 || res.status === 409) && res.data && res.data.status === "confirmation_required") {
      openReadingDialog({
        reading_miles: miles,
        reading_date: readingDate,
        note: "Quick cockpit check-in",
        anomalyFlags: res.data.anomaly_flags || [],
      });
      return;
    }
    if (!res.ok) {
      showToast((res.data && res.data.detail) || "Failed to save odometer reading.");
      return;
    }
    document.getElementById("quick-odo-miles").value = "";
    const scanStatus = document.getElementById("quick-odo-scan-status");
    if (scanStatus) scanStatus.textContent = "Ephemeral camera scan (photo discarded immediately)";
    showToast("Odometer check-in saved.");
    await loadDashboard(state.contract.contract_id);
  });

  // Ephemeral Camera Odometer Photo Scan (bytes discarded immediately on backend)
  const scanBtn = document.getElementById("quick-odo-scan-btn");
  const photoInput = document.getElementById("quick-odo-photo");
  scanBtn?.addEventListener("click", () => photoInput?.click());
  photoInput?.addEventListener("change", async () => {
    const file = photoInput.files?.[0];
    if (!file) return;
    const scanStatus = document.getElementById("quick-odo-scan-status");
    scanBtn.disabled = true;
    if (scanStatus) scanStatus.textContent = "Scanning dashboard photo in memory...";
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await apiJson("/api/readings/extract-photo", { method: "POST", body: fd });
      if (!res.ok || !res.data) {
        const msg = (res.data && res.data.detail) || "Could not extract odometer reading from photo.";
        if (scanStatus) scanStatus.textContent = msg;
        showToast(msg);
        return;
      }
      const milesInput = document.getElementById("quick-odo-miles");
      if (res.data.reading_miles !== null && res.data.reading_miles !== undefined && milesInput) {
        milesInput.value = String(res.data.reading_miles);
        milesInput.classList.add("input-extracted");
      }
      const detail = res.data.warning
        || `Scanned ${Number(res.data.reading_miles).toLocaleString()} mi (${res.data.confidence} confidence). Click Check In to confirm.`;
      if (scanStatus) scanStatus.textContent = detail;
      showToast(detail);
    } finally {
      photoInput.value = "";
      scanBtn.disabled = false;
    }
  });

  // What-If Slider & Lease-End Matrix Inputs
  document.getElementById("whatif-trip-slider")?.addEventListener("input", (evt) => {
    state.whatIfTripMiles = Number(evt.target.value || 0);
    renderWhatIfSummary();
    if (state.contract && state.projection) {
      renderMileageGauge(state.contract, state.projection);
      renderBurnDownSvg(state.contract, state.projection);
    }
  });

  for (const id of ["whatif-market-input", "whatif-prebuy-input", "whatif-tax-input"]) {
    document.getElementById(id)?.addEventListener("input", renderDecisionMatrix);
  }

  document.getElementById("whatif-add-trip-btn")?.addEventListener("click", () => {
    if (state.whatIfTripMiles <= 0) return;
    const titleEl = document.getElementById("trip-title");
    const milesEl = document.getElementById("trip-miles");
    const dateEl = document.getElementById("trip-date");
    if (titleEl) titleEl.value = `Simulated ${state.whatIfTripMiles} mi Road Trip`;
    if (milesEl) milesEl.value = String(state.whatIfTripMiles);
    if (dateEl && !dateEl.value) {
      const future = new Date(Date.now() + 14 * 86_400_000);
      dateEl.value = future.toISOString().slice(0, 10);
    }
    setActiveSubview("ledger");
    titleEl?.focus();
    titleEl?.scrollIntoView({ behavior: "smooth", block: "center" });
    showToast("Prefilled Planned Trip form in Ledger & Trips; review date/title and click Add Trip to confirm.");
  });

  document.getElementById("whatif-ask-chat-btn")?.addEventListener("click", () => {
    const miles = state.whatIfTripMiles > 0 ? state.whatIfTripMiles : 600;
    if (!state.copilotVisible) setCopilotVisible(true);
    submitChatPrompt(`Simulate a ${miles} mile trip vs. renting for $240.`);
  });

  for (const svBtn of document.querySelectorAll("[data-subview]")) {
    svBtn.addEventListener("click", () => {
      setActiveSubview(svBtn.dataset.subview || "chart");
    });
  }

  document.getElementById("copilot-toggle-btn")?.addEventListener("click", () => {
    setCopilotVisible(!state.copilotVisible);
  });

  for (const modeBtn of document.querySelectorAll("[data-chart-mode]")) {
    modeBtn.addEventListener("click", () => {
      state.chartMode = modeBtn.dataset.chartMode === "cumulative" ? "cumulative" : "mom";
      if (state.contract && state.projection) {
        renderBurnDownSvg(state.contract, state.projection);
      }
    });
  }

  for (const rangeBtn of document.querySelectorAll("[data-chart-range]")) {
    rangeBtn.addEventListener("click", () => {
      const val = rangeBtn.dataset.chartRange;
      state.chartRange = ["6m", "12m", "all"].includes(val) ? val : "12m";
      if (state.contract && state.projection) {
        renderBurnDownSvg(state.contract, state.projection);
      }
    });
  }

  window.addEventListener("resize", hideChartTooltip);

  // Burn-down interactive series visibility toggles
  for (const sBtn of document.querySelectorAll("[data-series]")) {
    sBtn.addEventListener("click", () => {
      const key = sBtn.dataset.series;
      if (!key || !(key in state.seriesVisible)) return;
      state.seriesVisible[key] = !state.seriesVisible[key];
      sBtn.setAttribute("aria-pressed", state.seriesVisible[key] ? "true" : "false");
      if (state.contract && state.projection) {
        renderBurnDownSvg(state.contract, state.projection);
      }
    });
  }

  // Ledger filters, search, expand all, sort
  for (const pill of document.querySelectorAll("[data-filter]")) {
    pill.addEventListener("click", () => {
      state.activeFilter = pill.dataset.filter || "all";
      for (const b of document.querySelectorAll("[data-filter]")) {
        b.setAttribute("aria-pressed", b === pill ? "true" : "false");
      }
      renderLedger();
    });
  }

  document.getElementById("ledger-search")?.addEventListener("input", (evt) => {
    state.searchQuery = evt.target.value || "";
    renderLedger();
  });

  document.getElementById("expand-all-notes-btn")?.addEventListener("click", (evt) => {
    state.expandAllNotes = !state.expandAllNotes;
    evt.currentTarget.setAttribute("aria-pressed", state.expandAllNotes ? "true" : "false");
    renderLedger();
  });

  for (const btn of document.querySelectorAll("[data-sort]")) {
    btn.addEventListener("click", () => {
      const nextKey = btn.dataset.sort || "date";
      state.sortAsc = state.sortKey === nextKey ? !state.sortAsc : true;
      state.sortKey = nextKey;
      renderLedger();
    });
  }

  document.getElementById("r-cancel-btn").addEventListener("click", () => {
    document.getElementById("reading-dialog").close();
  });

  document.getElementById("reading-form").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    if (!state.contract) return;
    const body = {
      contract_id: state.contract.contract_id,
      reading_miles: Number(document.getElementById("r-miles").value),
      reading_date: document.getElementById("r-date").value,
      note: document.getElementById("r-note").value,
      confirm_anomaly: document.getElementById("r-confirm-anomaly").checked,
    };
    const res = await apiJson("/api/readings", { method: "POST", body: JSON.stringify(body) });
    if ((res.status === 202 || res.status === 409) && res.data && res.data.status === "confirmation_required") {
      document.getElementById("r-anomaly-flags").textContent = `Flags: ${(res.data.anomaly_flags || []).join(", ")}. Tick below to confirm intentionally.`;
      document.getElementById("r-anomaly-box").hidden = false;
      return;
    }
    if (!res.ok) {
      showToast((res.data && res.data.detail) || "Failed to save odometer reading.");
      return;
    }
    document.getElementById("reading-dialog").close();
    showToast("Odometer reading saved.");
    await loadDashboard(state.contract.contract_id);
  });

  document.getElementById("void-cancel-btn").addEventListener("click", () => {
    document.getElementById("void-dialog").close();
  });

  document.getElementById("void-form").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    if (!state.contract || !state.voidTargetId) return;
    const replRaw = document.getElementById("void-replacement").value.trim();
    const res = await apiJson(`/api/readings/${state.voidTargetId}/void`, {
      method: "POST",
      body: JSON.stringify({
        contract_id: state.contract.contract_id,
        reason: document.getElementById("void-reason").value.trim(),
        corrected_miles: replRaw ? Number(replRaw) : null,
      }),
    });
    if (!res.ok) {
      showToast((res.data && res.data.detail) || "Could not void entry.");
      return;
    }
    document.getElementById("void-dialog").close();
    showToast("Entry voided and audit log updated.");
    await loadDashboard(state.contract.contract_id);
  });

  document.getElementById("trip-form").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    if (!state.contract) return;
    const res = await apiJson("/api/trips", {
      method: "POST",
      body: JSON.stringify({
        contract_id: state.contract.contract_id,
        title: document.getElementById("trip-title").value.trim(),
        trip_miles: Number(document.getElementById("trip-miles").value),
        planned_date: document.getElementById("trip-date").value,
      }),
    });
    if (!res.ok) {
      showToast((res.data && res.data.detail) || "Failed to add trip.");
      return;
    }
    document.getElementById("trip-form").reset();
    showToast("Planned trip confirmed and projection updated.");
    await loadDashboard(state.contract.contract_id);
  });

  // Upload dropzone + live preview + extraction
  const dropzone = document.getElementById("pdf-dropzone");
  const fileInput = document.getElementById("pdf-file");
  const fileMeta = document.getElementById("pdf-file-meta");

  const syncFileMeta = () => {
    if (fileInput?.files && fileInput.files[0]) {
      const f = fileInput.files[0];
      const kb = Math.max(1, Math.round(f.size / 1024));
      if (fileMeta) fileMeta.textContent = `Selected: ${f.name} (${kb.toLocaleString()} KB)`;
    }
  };

  fileInput?.addEventListener("change", syncFileMeta);
  if (dropzone && fileInput) {
    dropzone.addEventListener("dragover", (evt) => {
      evt.preventDefault();
      dropzone.classList.add("dropzone-active");
    });
    dropzone.addEventListener("dragleave", () => {
      dropzone.classList.remove("dropzone-active");
    });
    dropzone.addEventListener("drop", (evt) => {
      evt.preventDefault();
      dropzone.classList.remove("dropzone-active");
      const files = evt.dataTransfer?.files;
      if (files && files.length > 0) {
        fileInput.files = files;
        syncFileMeta();
      }
    });
  }

  for (const id of ["c-months", "c-miles", "c-start-date", "c-end-date"]) {
    document.getElementById(id)?.addEventListener("input", updateContractPreview);
  }
  updateContractPreview();

  document.getElementById("pdf-extract-form").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const input = document.getElementById("pdf-file");
    const statusBox = document.getElementById("pdf-extract-status");
    const extractBtn = document.getElementById("pdf-extract-btn");
    if (!input.files || !input.files[0]) return;
    const fd = new FormData();
    fd.append("file", input.files[0]);
    extractBtn.disabled = true;
    statusBox.textContent = "Extracting lease terms with Gemini multimodal in memory (bytes discarded immediately)...";
    try {
      const res = await apiJson("/api/contracts/extract", { method: "POST", body: fd });
      const terms = (res.data && (res.data.terms || res.data)) || {};
      const fieldPairs = [
        ["c-vehicle", terms.vehicle_name],
        ["c-start-date", terms.start_date],
        ["c-end-date", terms.end_date],
        ["c-months", terms.duration_months],
        ["c-miles", terms.total_miles_allowed],
        ["c-rate", terms.excess_mile_rate_usd],
        ["c-start-odo", terms.start_odometer],
        ["c-residual", terms.residual_value_usd],
        ["c-disp", terms.disposition_fee_usd],
        ["c-buyout-fee", terms.purchase_option_fee_usd],
      ];
      for (const [id, val] of fieldPairs) {
        const node = document.getElementById(id);
        if (!node) continue;
        node.classList.remove("input-extracted");
        if (val !== undefined && val !== null && val !== "") {
          node.value = String(val);
          node.classList.add("input-extracted");
        } else {
          node.value = "";
        }
      }
      updateContractPreview();
      statusBox.textContent = res.ok
        ? "Extracted lease fields cleanly. Review highlighted entries below and click Confirm & Save Contract."
        : (res.data && res.data.detail) || "Partial extraction completed. Fill any remaining fields and save.";
    } finally {
      extractBtn.disabled = false;
    }
  });

  document.getElementById("contract-save-form").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const res = await apiJson("/api/contracts", {
      method: "POST",
      body: JSON.stringify({
        vehicle_name: document.getElementById("c-vehicle").value.trim(),
        start_date: document.getElementById("c-start-date").value,
        end_date: document.getElementById("c-end-date").value,
        duration_months: Number(document.getElementById("c-months").value),
        total_miles_allowed: Number(document.getElementById("c-miles").value),
        excess_mile_rate_usd: Number(document.getElementById("c-rate").value),
        start_odometer: Number(document.getElementById("c-start-odo").value),
        residual_value_usd: Number(document.getElementById("c-residual").value || 0),
        disposition_fee_usd: Number(document.getElementById("c-disp").value || 0),
        purchase_option_fee_usd: Number(document.getElementById("c-buyout-fee").value || 0),
      }),
    });
    if (!res.ok || !res.data) {
      showToast((res.data && res.data.detail) || "Failed to save contract.");
      return;
    }
    const newId = res.data.contract ? res.data.contract.contract_id : null;
    showToast("Lease contract saved.");
    setActiveTab("dashboard");
    await loadDashboard(newId);
  });

  for (const chip of document.querySelectorAll("[data-chat-prompt]")) {
    chip.addEventListener("click", () => {
      submitChatPrompt(chip.dataset.chatPrompt || "");
    });
  }

  document.getElementById("chat-form").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const input = document.getElementById("chat-input");
    const msg = input.value.trim();
    if (!msg) return;
    input.value = "";
    await submitChatPrompt(msg);
  });
}

document.addEventListener("DOMContentLoaded", () => {
  initTheme();
  wireEvents();
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {
      // Non-fatal in environments restricting service workers
    });
  }
  if (document.body.dataset.authenticated === "true") {
    loadDashboard();
  } else {
    renderHeader();
    setActiveTab("dashboard");
  }
});
