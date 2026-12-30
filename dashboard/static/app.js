"use strict";

const state = {
  user: null,
  contracts: [],
  contract: null,
  projection: null,
  readings: [],
  plannedTrips: [],
  pendingConfirmations: [],
  chatMessages: [],
  sessionId: null,
  activeTab: "dashboard",
  activeFilter: "all",
  sortKey: "date",
  sortAsc: false,
  expandedReadingId: null,
  voidTargetId: null,
  guideLoaded: false,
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

function showToast(msg) {
  const banner = document.getElementById("status-toast");
  const text = document.getElementById("status-toast-text");
  if (!banner || !text) return;
  text.textContent = msg;
  banner.hidden = false;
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
      btn.classList.toggle("btn-tab-active", key === tabName);
    }
  }
  if (tabName === "guide" && !state.guideLoaded) {
    loadGuide();
  }
}

function renderHeader() {
  const userBadge = document.getElementById("user-badge");
  const signInLink = document.getElementById("sign-in-link");
  const signOutBtn = document.getElementById("sign-out-btn");
  const authGate = document.getElementById("auth-gate");
  const contractBadge = document.getElementById("contract-badge");
  const contractSelect = document.getElementById("contract-select");
  const logBtn = document.getElementById("open-log-btn");

  if (!state.user) {
    userBadge.textContent = "Not signed in";
    signInLink.hidden = false;
    signOutBtn.hidden = true;
    authGate.hidden = state.activeTab === "guide";
    contractBadge.textContent = "Sign in required";
    contractSelect.hidden = true;
    if (logBtn) logBtn.disabled = true;
    return;
  }

  authGate.hidden = true;
  signInLink.hidden = true;
  signOutBtn.hidden = false;
  userBadge.textContent = state.user.email || state.user.user_id;
  if (logBtn) logBtn.disabled = !state.contract;

  if (state.contract) {
    contractBadge.textContent = `${state.contract.vehicle_name} · ${state.contract.duration_months} mo / ${Number(state.contract.total_miles_allowed).toLocaleString()} mi`;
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

  if (p.is_stale_reading) {
    staleText.textContent = `Stale Odometer Alert: Last active check-in is ${p.days_since_last_reading} days old. Log a reading or confirm planned trips to refresh pace accuracy.`;
    staleBanner.hidden = false;
  } else {
    staleBanner.hidden = true;
  }

  const latestMiles = Number(c.start_odometer) + Number(p.miles_driven);
  document.getElementById("kpi-driven").textContent = `${Number(p.miles_driven).toLocaleString()} / ${Number(c.total_miles_allowed).toLocaleString()} mi`;
  document.getElementById("kpi-driven-sub").textContent = `Start odometer: ${Number(c.start_odometer).toLocaleString()} mi · Current: ${latestMiles.toLocaleString()} mi`;

  document.getElementById("kpi-pace").textContent = `${Number(p.trailing_daily_pace).toFixed(2)} mi/day`;
  document.getElementById("kpi-pace-sub").textContent = `Contract daily budget: ${Number(p.daily_budget_miles).toFixed(2)} mi/day · ${p.remaining_days} days left`;

  const projEl = document.getElementById("kpi-projected");
  projEl.replaceChildren();
  projEl.appendChild(document.createTextNode(`${Math.round(p.projected_end_miles).toLocaleString()} mi `));
  const statusLabel = p.status === "over_cap" ? "Over Cap" : p.status === "caution" ? "Caution" : "On Track";
  projEl.appendChild(el("span", statusBadgeClass(p.status), statusLabel));
  document.getElementById("kpi-projected-sub").textContent = `Baseline ${Math.round(p.baseline_projected_miles).toLocaleString()} mi + ${Number(p.future_planned_miles).toLocaleString()} mi planned (${Math.round(p.projected_overage_miles).toLocaleString()} over)`;

  const estTurnIn = Number(p.estimated_overage_cost_usd) + Number(c.disposition_fee_usd);
  document.getElementById("kpi-lease-end").textContent = `Turn-In $${estTurnIn.toFixed(0)}`;
  document.getElementById("kpi-lease-end-sub").textContent = `Overage $${Number(p.estimated_overage_cost_usd).toFixed(0)} + Disp $${Number(c.disposition_fee_usd).toFixed(0)} · Residual $${Number(c.residual_value_usd).toLocaleString()} (Ask chat for buyout matrix)`;

  const deltaBadge = document.getElementById("chart-delta-badge");
  const over = Math.round(p.projected_overage_miles);
  deltaBadge.textContent = over > 0 ? `+${over.toLocaleString()} mi projected overage` : "Within allowance";
  deltaBadge.className = over > 0 ? "badge badge-warn" : "badge badge-ok";

  renderBurnDownSvg(c, p);
}

function renderBurnDownSvg(contract, proj) {
  const svg = document.getElementById("burn-down-svg");
  svg.replaceChildren();

  const maxY = Math.max(
    Number(contract.total_miles_allowed),
    Number(proj.projected_end_miles),
    1000
  ) * 1.08;
  const x0 = 60;
  const x1 = 680;
  const yBottom = 210;
  const yTop = 28;
  const xNow = x0 + (x1 - x0) * (Math.max(1, proj.elapsed_days) / Math.max(1, proj.total_days));

  const mapY = (miles) => yBottom - (Math.min(Math.max(miles, 0), maxY) / maxY) * (yBottom - yTop);
  const yCap = mapY(contract.total_miles_allowed);
  const yNow = mapY(proj.miles_driven);
  const yBase = mapY(proj.baseline_projected_miles);
  const yEnd = mapY(proj.projected_end_miles);

  svg.appendChild(svgEl("rect", { x: 0, y: 0, width: 720, height: 250, fill: "#fbfcfe", rx: 8 }));
  svg.appendChild(svgEl("line", { x1: x0, y1: yBottom, x2: x1, y2: yBottom, stroke: "#c3cedd", "stroke-width": 1.5 }));
  svg.appendChild(svgEl("line", { x1: x0, y1: yTop, x2: x0, y2: yBottom, stroke: "#c3cedd", "stroke-width": 1.5 }));
  svg.appendChild(svgEl("line", { x1: x0, y1: yCap, x2: x1, y2: yCap, stroke: "#d9e2ef", "stroke-dasharray": "4 4" }));

  svg.appendChild(elSvgText(8, yCap + 4, `${Math.round(contract.total_miles_allowed / 1000)}k cap`));
  svg.appendChild(elSvgText(14, yBottom + 3, "0 mi"));

  // Contract linear allowance
  svg.appendChild(svgEl("line", {
    x1: x0, y1: yBottom, x2: x1, y2: yCap,
    stroke: "#0d5e32", "stroke-width": 2.5, "stroke-dasharray": "6 4",
  }));
  // Actual driven segment
  svg.appendChild(svgEl("line", {
    x1: x0, y1: yBottom, x2: xNow, y2: yNow,
    stroke: "#1453b8", "stroke-width": 3,
  }));
  // Baseline projection
  svg.appendChild(svgEl("line", {
    x1: xNow, y1: yNow, x2: x1, y2: yBase,
    stroke: "#d9822b", "stroke-width": 2.5, "stroke-dasharray": "5 3",
  }));
  // Planned trips projection
  svg.appendChild(svgEl("line", {
    x1: xNow, y1: yNow, x2: x1, y2: yEnd,
    stroke: "#8c1d1d", "stroke-width": 2.5,
  }));

  svg.appendChild(svgEl("circle", { cx: xNow, cy: yNow, r: 5, fill: "#1453b8" }));
  svg.appendChild(svgEl("circle", { cx: x1, cy: yCap, r: 4, fill: "#0d5e32" }));
  svg.appendChild(svgEl("circle", { cx: x1, cy: yEnd, r: 5, fill: "#8c1d1d" }));

  svg.appendChild(elSvgText(x0, 232, "Day 0"));
  svg.appendChild(elSvgText(Math.max(x0 + 40, xNow - 32), 232, `Day ${proj.elapsed_days} (${Math.round(proj.miles_driven / 1000)}k)`));
  svg.appendChild(elSvgText(x1 - 85, 232, `End (${Math.round(proj.projected_end_miles / 1000)}k)`));
}

function elSvgText(x, y, value) {
  const txt = svgEl("text", { x, y, "font-size": 11, fill: "#4b5d75" });
  txt.textContent = value;
  return txt;
}

function renderLedger() {
  const tbody = document.getElementById("ledger-tbody");
  tbody.replaceChildren();

  const filtered = state.readings.filter((r) => state.activeFilter === "all" || r.status === state.activeFilter);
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
    const cell = el("td", "kpi-sub", "No odometer readings match this filter yet.");
    cell.colSpan = 6;
    row.appendChild(cell);
    tbody.appendChild(row);
    return;
  }

  for (const r of sorted) {
    const tr = el("tr");
    tr.appendChild(el("td", "", r.reading_date));
    tr.appendChild(el("td", "", `${Number(r.reading_miles).toLocaleString()} mi`));
    tr.appendChild(el("td", "", `+${Number(r.delta_miles).toLocaleString()}`));
    tr.appendChild(el("td", "", Number(r.miles_per_day).toFixed(2)));

    const tdStatus = el("td");
    tdStatus.appendChild(el("span", statusBadgeClass(r.status), r.status));
    tr.appendChild(tdStatus);

    const tdActions = el("td");
    const toggleBtn = el("button", "note-toggle", state.expandedReadingId === r.reading_id ? "Hide note" : "View note");
    toggleBtn.type = "button";
    toggleBtn.addEventListener("click", () => {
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

    if (state.expandedReadingId === r.reading_id) {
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
    list.appendChild(el("div", "kpi-sub", "No future planned trips confirmed yet."));
    return;
  }

  for (const trip of state.plannedTrips) {
    const row = el("div", "trip-row");
    row.appendChild(el("strong", "", `${trip.title}`));
    row.appendChild(el("span", "kpi-sub", `${trip.planned_date} · +${Number(trip.trip_miles).toLocaleString()} mi (${trip.status})`));
    list.appendChild(row);
  }
}

function renderHitlCards() {
  const box = document.getElementById("hitl-container");
  box.replaceChildren();
  for (const item of state.pendingConfirmations) {
    const card = el("div", "hitl-card");
    card.appendChild(el("strong", "", `Confirmation Required: ${item.tool_name}`));

    if (item.hint) {
      card.appendChild(el("div", "kpi-sub", item.hint));
    }

    const argsPre = el("pre", "hitl-args", JSON.stringify({ args: item.args, payload: item.payload }, null, 2));
    card.appendChild(argsPre);

    const actions = el("div", "hitl-actions");
    const approveBtn = el("button", "btn btn-primary", "Approve");
    approveBtn.type = "button";
    approveBtn.addEventListener("click", () => resumeHitl(item, true));

    const rejectBtn = el("button", "btn", "Reject");
    rejectBtn.type = "button";
    rejectBtn.addEventListener("click", () => resumeHitl(item, false));

    actions.append(approveBtn, rejectBtn);
    card.appendChild(actions);
    box.appendChild(card);
  }
}

function renderChat() {
  const list = document.getElementById("chat-list");
  list.replaceChildren();
  if (state.chatMessages.length === 0) {
    const welcome = el("div", "chat-msg");
    welcome.appendChild(el("strong", "", "Concierge: "));
    welcome.appendChild(document.createTextNode("Ask me to compare Turn-In vs. Pre-Buy vs. Buyout, simulate a road trip, or log an odometer checkpoint."));
    list.appendChild(welcome);
    return;
  }

  for (const msg of state.chatMessages) {
    const bubble = el("div", msg.role === "user" ? "chat-msg chat-msg-user" : "chat-msg");
    bubble.appendChild(el("strong", "", msg.role === "user" ? "You: " : "Concierge: "));
    bubble.appendChild(document.createTextNode(msg.text));
    list.appendChild(bubble);
  }
  list.scrollTop = list.scrollHeight;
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
  renderKpisAndChart();
  renderLedger();
  renderTrips();
  renderHitlCards();
  renderChat();
}

async function resumeHitl(item, confirmed) {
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
    state.chatMessages.push({ role: "assistant", text: res.data.reply });
  }
  showToast(confirmed ? "Approved and persisted to ledger." : "Action rejected cleanly; zero changes written.");
  await loadDashboard(state.contract ? state.contract.contract_id : null);
}

function openVoidDialog(reading) {
  state.voidTargetId = reading.reading_id;
  document.getElementById("void-target-label").textContent = `Target entry: ${reading.reading_date} · ${Number(reading.reading_miles).toLocaleString()} mi`;
  document.getElementById("void-replacement").value = "";
  document.getElementById("void-dialog").showModal();
}

function openReadingDialog() {
  const today = new Date().toISOString().slice(0, 10);
  document.getElementById("r-date").value = today;
  document.getElementById("r-miles").value = "";
  document.getElementById("r-note").value = "";
  document.getElementById("r-anomaly-box").hidden = true;
  document.getElementById("r-confirm-anomaly").checked = false;
  document.getElementById("reading-dialog").showModal();
}

async function loadGuide() {
  const res = await apiJson("/api/guide");
  if (!res.ok || !res.data) return;
  const container = document.getElementById("guide-sections");
  container.replaceChildren();
  for (const sec of res.data.sections || []) {
    const card = el("article", "card");
    card.appendChild(el("h3", "card-title", sec.title));
    if (sec.image) {
      const img = el("img", "guide-img");
      img.src = sec.image;
      img.alt = sec.caption || sec.title;
      img.loading = "lazy";
      card.appendChild(img);
    }
    card.appendChild(el("p", "kpi-sub", sec.caption || ""));
    const ul = el("ul", "guide-steps");
    for (const stepText of sec.steps || []) {
      ul.appendChild(el("li", "", stepText));
    }
    card.appendChild(ul);
    container.appendChild(card);
  }
  state.guideLoaded = true;
}

function wireEvents() {
  document.getElementById("tab-btn-dashboard").addEventListener("click", () => setActiveTab("dashboard"));
  document.getElementById("tab-btn-upload").addEventListener("click", () => setActiveTab("upload"));
  document.getElementById("tab-btn-guide").addEventListener("click", () => setActiveTab("guide"));
  document.getElementById("empty-goto-upload-btn").addEventListener("click", () => setActiveTab("upload"));

  document.getElementById("status-toast-close").addEventListener("click", () => {
    document.getElementById("status-toast").hidden = true;
  });
  document.getElementById("stale-dismiss-btn").addEventListener("click", () => {
    document.getElementById("stale-banner").hidden = true;
  });
  document.getElementById("stale-checkin-btn").addEventListener("click", openReadingDialog);
  document.getElementById("open-log-btn").addEventListener("click", openReadingDialog);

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
    await loadDashboard(evt.target.value);
  });

  for (const pill of document.querySelectorAll("[data-filter]")) {
    pill.addEventListener("click", () => {
      state.activeFilter = pill.dataset.filter || "all";
      for (const b of document.querySelectorAll("[data-filter]")) {
        b.setAttribute("aria-pressed", b === pill ? "true" : "false");
      }
      renderLedger();
    });
  }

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
      if (terms.vehicle_name) document.getElementById("c-vehicle").value = terms.vehicle_name;
      if (terms.start_date) document.getElementById("c-start-date").value = terms.start_date;
      if (terms.end_date) document.getElementById("c-end-date").value = terms.end_date;
      if (terms.duration_months != null) document.getElementById("c-months").value = terms.duration_months;
      if (terms.total_miles_allowed != null) document.getElementById("c-miles").value = terms.total_miles_allowed;
      if (terms.excess_mile_rate_usd != null) document.getElementById("c-rate").value = terms.excess_mile_rate_usd;
      if (terms.start_odometer != null) document.getElementById("c-start-odo").value = terms.start_odometer;
      if (terms.residual_value_usd != null) document.getElementById("c-residual").value = terms.residual_value_usd;
      if (terms.disposition_fee_usd != null) document.getElementById("c-disp").value = terms.disposition_fee_usd;
      if (terms.purchase_option_fee_usd != null) document.getElementById("c-buyout-fee").value = terms.purchase_option_fee_usd;

      statusBox.textContent = res.ok
        ? "Extracted lease fields cleanly. Review below and click Confirm & Save Contract."
        : (res.data && res.data.detail) || "Review extracted fields and fill any missing entries.";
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

  document.getElementById("chat-form").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const input = document.getElementById("chat-input");
    const msg = input.value.trim();
    if (!msg) return;
    input.value = "";
    state.chatMessages.push({ role: "user", text: msg });
    renderChat();

    const res = await apiJson("/api/chat", {
      method: "POST",
      body: JSON.stringify({
        session_id: state.sessionId,
        contract_id: state.contract ? state.contract.contract_id : null,
        message: msg,
      }),
    });
    if (!res.ok || !res.data) {
      showToast((res.data && res.data.detail) || "Chat request failed.");
      return;
    }
    state.sessionId = res.data.session_id;
    state.pendingConfirmations = res.data.pending_confirmations || [];
    state.chatMessages.push({ role: "assistant", text: res.data.reply });
    renderChat();
    renderHitlCards();
    await loadDashboard(state.contract ? state.contract.contract_id : null);
  });
}

document.addEventListener("DOMContentLoaded", () => {
  wireEvents();
  if (document.body.dataset.authenticated === "true") {
    loadDashboard();
  } else {
    renderHeader();
    setActiveTab("dashboard");
  }
});
