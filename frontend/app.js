const state = {
  items: [],
  scans: [],
  alerts: [],
  rules: [],
  summary: {},
  status: null,
  demo: false,
};

const demoData = {
  items: [
    { tag_id: "A101", name: "Precision resistor 4.7k", current_qty: 48, min_qty: 10, is_low_stock: false, sku: "R-4K7-0603", category: "component", value: "4.7k", footprint: "0603", location: "BIN-A1", unit: "pcs", status: "ACTIVE", last_image_url: null },
    { tag_id: "B202", name: "Ceramic capacitor 100nF", current_qty: 7, min_qty: 12, is_low_stock: true, sku: "C-100N-0603", category: "component", value: "100nF", footprint: "0603", location: "BIN-B2", unit: "pcs", status: "ACTIVE", last_image_url: null },
    { tag_id: "C303", name: "M3 stainless fastener", current_qty: 0, min_qty: 5, is_low_stock: true, sku: "M3-SS", category: "hardware", value: "M3", footprint: "", location: "BIN-C3", unit: "pcs", status: "QUARANTINE", last_image_url: null },
  ],
  scans: [
    { id: 304, tag_id: "A101", item_name: "Precision resistor 4.7k", action: "in", qty: 6, device_id: "esp32-c5", photo_path: null, created_at: "2026-12-19 08:42:00", image_qc_status: "OK", image_luma: 126.4, image_sharpness: 28.1, image_sha256: "9f82a3c4d5e6f708", meta_json: "{}", meta: {}, debounced: false },
  ],
  alerts: [
    { id: 21, alert_type: "low_stock", rule_code: "LOW_STOCK_ALERT", severity: "WARN", status: "OPEN", occurrence_count: 2, scan_id: 304, updated_at: "2026-12-19 08:31:00", resolved_at: null, tag_id: "B202", message: "Ceramic capacitor stock is below minimum.", created_at: "2026-12-19 08:30:00" },
    { id: 22, alert_type: "low_stock", rule_code: "BOM_SHORTAGE", severity: "WARN", status: "OPEN", occurrence_count: 1, scan_id: null, updated_at: "2026-12-19 08:15:00", resolved_at: null, message: "BOM batch has one shortage line.", created_at: "2026-12-19 08:15:00" },
  ],
  rules: [
    { rule_code: "AUTO_RESOLVE_ALERTS", enabled: true, threshold: 1, description: "Resolve alerts when the triggering condition clears." },
    { rule_code: "AUTO_TRIGGER_CAMERA", enabled: true, threshold: 30, description: "Queue an image capture after accepted RFID scans." },
    { rule_code: "BLOCK_NEGATIVE_STOCK", enabled: true, threshold: 1, description: "Block movements that would make stock negative." },
    { rule_code: "DEBOUNCE_SCAN", enabled: true, threshold: 3, description: "Debounce repeated scans from the same device." },
    { rule_code: "DUPLICATE_IMAGE_CHECK", enabled: true, threshold: 1, description: "Flag image content already linked to another scan." },
    { rule_code: "IMAGE_QC_CHECK", enabled: true, threshold: 12, description: "Minimum Laplacian sharpness threshold." },
    { rule_code: "LOW_STOCK_ALERT", enabled: true, threshold: 1, description: "Alert when stock falls to the item's minimum." },
  ],
  bom: [],
  batches: [],
  nextScanId: 305,
  nextAlertId: 23,
  nextJobId: 7,
};

const numberFormat = new Intl.NumberFormat();
const viewTitles = {
  inventory: "Inventory",
  live: "Live Scan & Camera",
  bom: "BOM Aggregator",
  automation: "Automation & Alerts",
  ledger: "Audit Ledger",
};

function errorMessage(body, status) {
  if (body && body.detail !== undefined) {
    if (Array.isArray(body.detail)) {
      return body.detail.map((entry) => {
        const location = Array.isArray(entry.loc) ? `${entry.loc.join(".")}: ` : "";
        return `${location}${entry.msg || JSON.stringify(entry)}`;
      }).join("; ");
    }
    if (typeof body.detail === "string") return body.detail;
    return JSON.stringify(body.detail);
  }
  if (body && body.message) return body.message;
  return `Request failed (${status})`;
}

async function request(path, options = {}) {
  if (state.demo) return demoRequest(path, options);
  const response = await fetch(path, options);
  const type = response.headers.get("content-type") || "";
  let body = null;
  if (type.includes("application/json")) {
    try { body = await response.json(); } catch { body = null; }
  }
  if (!response.ok) {
    throw new Error(`HTTP ${response.status}: ${errorMessage(body, response.status)}`);
  }
  return body;
}

function demoScan(tagId, action, qty, deviceId) {
  const item = demoData.items.find((entry) => entry.tag_id.toUpperCase() === tagId.toUpperCase());
  if (!item) throw new Error("HTTP 404: Unknown RFID tag.");
  if (action === "out" && Number(item.current_qty) < qty) {
    throw new Error("HTTP 409: Stock mismatch; requested quantity exceeds available stock.");
  }
  item.current_qty += action === "in" ? qty : -qty;
  item.is_low_stock = item.current_qty <= item.min_qty;
  const scan = {
    id: demoData.nextScanId++,
    tag_id: item.tag_id,
    item_name: item.name,
    action,
    qty,
    device_id: deviceId,
    photo_path: null,
    created_at: new Date().toISOString().replace("T", " ").slice(0, 19),
    image_qc_status: "NONE",
    image_luma: null,
    image_sharpness: null,
    image_sha256: null,
    meta_json: "{}",
    meta: {},
    debounced: false,
  };
  demoData.scans.unshift(scan);
  if (item.is_low_stock && !demoData.alerts.some((alert) => alert.tag_id === item.tag_id && alert.status === "OPEN")) {
    demoData.alerts.unshift({
      id: demoData.nextAlertId++, alert_type: "low_stock", rule_code: "LOW_STOCK_ALERT",
      severity: "WARN", status: "OPEN", tag_id: item.tag_id,
      message: `Low stock: ${item.name} (${item.current_qty} left).`, created_at: scan.created_at,
    });
  }
  return { scan, item };
}

async function demoRequest(path, options = {}) {
  const url = new URL(path, window.location.origin);
  const method = (options.method || "GET").toUpperCase();
  const payload = typeof options.body === "string" ? JSON.parse(options.body || "{}") : {};
  if (url.pathname === "/status") {
    return {
      database_ok: true,
      item_count: demoData.items.length,
      low_stock_count: demoData.items.filter((item) => item.current_qty <= item.min_qty).length,
      quarantine_count: 0,
      open_alert_count: demoData.alerts.filter((alert) => alert.status === "OPEN").length,
      critical_alert_count: 0,
      scans_today: demoData.scans.length,
      pending_captures: 0,
      latest_bom_shortage_count: demoData.bom.filter((row) => row.shortage_qty > 0).length,
      rules: demoData.rules,
    };
  }
  if (url.pathname === "/items" && method === "GET") return demoData.items;
  if (url.pathname === "/items" && method === "POST") {
    if (demoData.items.some((item) => item.tag_id === payload.tag_id.toUpperCase())) throw new Error("HTTP 409: Tag already exists.");
    demoData.items.push({
      ...payload, tag_id: payload.tag_id.toUpperCase(),
      is_low_stock: payload.current_qty <= payload.min_qty,
      sku: "", category: "component", value: "", footprint: "",
      location: "BIN-A1", unit: "pcs", status: "ACTIVE", last_image_url: null,
    });
    return { ok: true, item: payload };
  }
  if (url.pathname === "/summary") {
    return {
      total_items: demoData.items.length,
      total_units: demoData.items.reduce((sum, item) => sum + item.current_qty, 0),
      low_stock_count: demoData.items.filter((item) => item.current_qty <= item.min_qty).length,
      movements_today: demoData.scans.length,
      total_alerts: demoData.alerts.length,
    };
  }
  if (url.pathname === "/scans") return demoData.scans;
  if (url.pathname === "/scan" && method === "POST") {
    const result = demoScan(payload.tag_id, payload.action, Number(payload.qty), payload.device_id || "dashboard");
    return { ok: true, duplicate: false, scan_id: result.scan.id, item: result.item };
  }
  if (url.pathname === "/log" && method === "POST") {
    const result = demoScan(payload.uid, payload.direction.toLowerCase(), 1, payload.device || "esp32-c5");
    const oled = ["SnapStock READY", `ITEM: ${result.item.name}`, `${payload.direction} QTY: 1`, `OK: ${result.item.current_qty} left`].map((line) => line.slice(0, 21));
    return { status: "ok", name: result.item.name, direction: payload.direction, duplicate: false, debounced: false, scan_id: result.scan.id, capture_id: null, display: `OK: ${result.item.current_qty} left`, oled_lines: oled };
  }
  if (url.pathname === "/snapshot" && method === "POST") {
    return {
      ok: true, scan_id: Number(url.searchParams.get("scan_id")) || null,
      capture_id: Number(url.searchParams.get("capture_id")) || null,
      image_url: "/uploads/demo-image.jpg", image_sha256: "9f82a3c4d5e6f708",
      duplicate: false, duplicate_scan_id: null, image_luma: 126.4,
      image_contrast: 45.7, image_sharpness: 28.1, image_qc_status: "OK",
    };
  }
  if (url.pathname === "/trigger/manual" && method === "POST") {
    const job = { id: demoData.nextJobId++, target_device: payload.device_id || "cam-01", tag_id: payload.tag_id || null, scan_id: payload.scan_id || null, status: "PENDING" };
    return { ok: true, job };
  }
  if (url.pathname === "/rules" && method === "GET") return demoData.rules;
  const ruleMatch = url.pathname.match(/^\/rules\/([^/]+)$/);
  if (ruleMatch && method === "PATCH") {
    const rule = demoData.rules.find((entry) => entry.rule_code === decodeURIComponent(ruleMatch[1]));
    if (!rule) throw new Error("HTTP 404: Rule not found.");
    Object.assign(rule, payload);
    return rule;
  }
  if (url.pathname === "/alerts") {
    const status = url.searchParams.get("status");
    const severity = url.searchParams.get("severity");
    return demoData.alerts.filter((alert) =>
      (!status || status === "ALL" || alert.status === status) &&
      (!severity || alert.severity === severity));
  }
  const resolveMatch = url.pathname.match(/^\/alerts\/(\d+)\/resolve$/);
  if (resolveMatch && method === "PATCH") {
    const alert = demoData.alerts.find((entry) => entry.id === Number(resolveMatch[1]));
    if (!alert) throw new Error("HTTP 404: Alert not found.");
    alert.status = "RESOLVED";
    return { ok: true, alert };
  }
  if (url.pathname === "/bom/batches") return demoData.batches;
  if (url.pathname === "/bom") return demoData.bom;
  if (url.pathname === "/bom/upload" && method === "POST") {
    const batch = { batch_id: `demo-${Date.now()}`, item_count: 0, shortage_count: 0, created_at: new Date().toISOString() };
    demoData.batches.unshift(batch);
    return { ok: true, ...batch };
  }
  throw new Error(`Demo does not implement ${method} ${url.pathname}`);
}

function currentStatus(item) {
  const explicit = String(item.status || "").toUpperCase();
  if (explicit === "QUARANTINE") return explicit;
  if (Number(item.current_qty) <= 0) return "DEPLETED";
  if (item.is_low_stock || Number(item.current_qty) <= Number(item.min_qty)) return "LOW_STOCK";
  return explicit || "ACTIVE";
}

function statusPill(status) {
  const normalized = String(status || "UNKNOWN").toUpperCase();
  const pill = document.createElement("span");
  pill.className = `status-pill status-${normalized.toLowerCase()}`;
  pill.textContent = normalized.replaceAll("_", " ");
  return pill;
}

function technicalIllustration(index) {
  const designs = [
    '<svg viewBox="0 0 180 90" fill="none" aria-hidden="true"><rect x="48" y="24" width="84" height="42" rx="4" stroke="#151719" stroke-width="1.5"/><path d="M58 31h64v28H58z" stroke="#151719"/><path d="M68 38h9v14h-9zm17 0h9v14h-9zm17 0h9v14h-9z" fill="#151719"/><path d="M35 45h13m84 0h13M63 16v8m18-8v8m18-8v8m18-8v8M63 66v8m18-8v8m18-8v8m18-8v8" stroke="#151719" stroke-width="1.4"/><circle cx="140" cy="31" r="2" fill="#fff" stroke="#151719"/></svg>',
    '<svg viewBox="0 0 180 90" fill="none" aria-hidden="true"><path d="M53 28h74l-7 36H60l-7-36Z" stroke="#151719" stroke-width="1.5"/><path d="M60 35h60M63 43h54M65 51h50" stroke="#151719"/><path d="M68 64v8m43-8v8M77 28v-8m26 8v-8" stroke="#151719" stroke-width="1.5"/><circle cx="90" cy="46" r="7" stroke="#151719"/><path d="M88 46h4m-2-2v4" stroke="#151719"/></svg>',
    '<svg viewBox="0 0 180 90" fill="none" aria-hidden="true"><path d="M52 34h76v26H52z" stroke="#151719" stroke-width="1.5"/><path d="M61 39v16m9-16v16m40-16v16m9-16v16" stroke="#151719" stroke-width="2"/><path d="M52 47H35m93 0h17M67 34v-9m46 9v-9M67 60v9m46-9v9" stroke="#151719" stroke-width="1.5"/><circle cx="90" cy="47" r="8" fill="#fff" stroke="#151719" stroke-width="1.5"/></svg>',
  ];
  return designs[index % designs.length];
}

function renderInventory() {
  const query = document.querySelector("#item-search").value.trim().toLowerCase();
  const statusFilter = document.querySelector("#status-filter").value;
  const categoryFilter = document.querySelector("#category-filter").value;
  const filtered = state.items.filter((item) => {
    const category = String(item.category || "component").toLowerCase();
    const searchable = [item.name, item.tag_id, item.sku, item.category, item.value, item.footprint, item.location].join(" ");
    return searchable.toLowerCase().includes(query) &&
      (statusFilter === "ALL" || currentStatus(item) === statusFilter) &&
      (categoryFilter === "ALL" || category === categoryFilter.toLowerCase());
  });
  const grid = document.querySelector("#inventory-grid");
  grid.replaceChildren();
  if (!filtered.length) {
    const empty = document.createElement("div");
    empty.className = "empty-card";
    empty.textContent = "No inventory items match these filters.";
    grid.append(empty);
  }
  filtered.forEach((item, index) => {
    const card = document.createElement("article");
    card.className = "item-card";
    const image = document.createElement("div");
    image.className = "item-illustration";
    image.innerHTML = technicalIllustration(index);
    const body = document.createElement("div");
    body.className = "item-card-body";
    const top = document.createElement("div");
    top.className = "item-card-top";
    const titleWrap = document.createElement("div");
    const title = document.createElement("h3");
    title.textContent = item.name;
    const tag = document.createElement("code");
    tag.className = "tag-code";
    tag.textContent = item.tag_id;
    titleWrap.append(title, tag);
    top.append(titleWrap, statusPill(currentStatus(item)));
    const meta = document.createElement("div");
    meta.className = "item-meta";
    const stock = document.createElement("span");
    stock.textContent = "ON HAND ";
    const stockValue = document.createElement("strong");
    stockValue.textContent = numberFormat.format(item.current_qty);
    stock.append(stockValue);
    const minimum = document.createElement("span");
    minimum.textContent = `MIN ${numberFormat.format(item.min_qty)}`;
    meta.append(stock, minimum);
    const details = document.createElement("div");
    details.className = "item-details";
    [
      ["CATEGORY", item.category],
      ["SKU", item.sku],
      ["VALUE", item.value],
      ["FOOTPRINT", item.footprint],
      ["LOCATION", item.location],
      ["UNIT", item.unit],
    ].forEach(([label, value]) => {
      const detail = document.createElement("span");
      const detailLabel = document.createElement("small");
      detailLabel.textContent = label;
      const detailValue = document.createElement("strong");
      detailValue.textContent = value || "—";
      detail.append(detailLabel, detailValue);
      details.append(detail);
    });
    body.append(top, meta, details);
    if (item.last_image_url) {
      const evidence = document.createElement("a");
      evidence.className = "item-evidence";
      evidence.href = item.last_image_url;
      evidence.target = "_blank";
      evidence.rel = "noopener noreferrer";
      const thumbnail = document.createElement("img");
      thumbnail.src = item.last_image_url;
      thumbnail.alt = `Latest image evidence for ${item.name}`;
      evidence.append(thumbnail, document.createTextNode("Latest image evidence"));
      body.append(evidence);
    }
    card.append(image, body);
    grid.append(card);
  });
  document.querySelector("#item-count").textContent = `${filtered.length} / ${state.items.length} items`;
  document.querySelector("#stat-items").textContent = numberFormat.format(state.summary.total_items || state.items.length);
  document.querySelector("#stat-units").textContent = numberFormat.format(state.summary.total_units || 0);
  document.querySelector("#stat-low").textContent = numberFormat.format(state.summary.low_stock_count || 0);
  document.querySelector("#stat-today").textContent = numberFormat.format(state.summary.movements_today || 0);
  const tags = document.querySelector("#tag-options");
  tags.replaceChildren();
  state.items.forEach((item) => {
    const option = document.createElement("option");
    option.value = item.tag_id;
    option.label = item.name;
    tags.append(option);
  });
  const categorySelect = document.querySelector("#category-filter");
  const categories = [...new Set(state.items.map((item) => String(item.category || "component").toLowerCase()))];
  const currentCategory = categorySelect.value;
  categorySelect.replaceChildren(new Option("All categories", "ALL"));
  categories.forEach((category) => categorySelect.add(new Option(category.replace(/^./, (c) => c.toUpperCase()), category)));
  if ([...categorySelect.options].some((option) => option.value === currentCategory)) categorySelect.value = currentCategory;
}

function formatTime(value) {
  if (!value) return "—";
  const parsed = new Date(`${String(value).replace(" ", "T")}Z`);
  return Number.isNaN(parsed.getTime())
    ? String(value)
    : parsed.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function renderOLED(lines) {
  const screen = document.querySelector("#oled-preview");
  screen.replaceChildren();
  const safeLines = Array.isArray(lines) ? lines.slice(0, 4) : [];
  while (safeLines.length < 4) safeLines.push("");
  safeLines.forEach((line) => {
    const row = document.createElement("span");
    row.textContent = String(line || "").slice(0, 21);
    screen.append(row);
  });
}

function renderAlerts(rows) {
  const body = document.querySelector("#alert-rows");
  body.replaceChildren();
  if (!rows.length) {
    body.innerHTML = '<tr><td class="empty-row" colspan="9">No alerts match this filter.</td></tr>';
    return;
  }
  rows.forEach((alert) => {
    const tr = document.createElement("tr");
    const ruleCell = document.createElement("td");
    const rule = document.createElement("span");
    const isOlderBomShortage = !alert.rule_code &&
      String(alert.message || "").startsWith("BOM batch ") &&
      String(alert.message || "").includes(" shortage line");
    const code = alert.rule_code === "BOM_SHORTAGE" || isOlderBomShortage
      ? "BOM_SHORTAGE"
      : (alert.rule_code || `LEGACY · ${alert.alert_type || "UNKNOWN"}`);
    rule.className = `alert-rule${code === "BOM_SHORTAGE" ? " bom" : ""}`;
    rule.textContent = code;
    ruleCell.append(rule);
    if (alert.tag_id) {
      const tag = document.createElement("div");
      tag.className = "hint";
      tag.textContent = alert.tag_id;
      ruleCell.append(tag);
    }
    const message = document.createElement("td");
    message.textContent = alert.message || "—";
    const severityCell = document.createElement("td");
    severityCell.append(statusPill(alert.severity || document.querySelector("#alert-severity").value || "NOT REPORTED"));
    const statusCell = document.createElement("td");
    const activeStatusFilter = document.querySelector("#alert-status").value;
    statusCell.append(statusPill(alert.status || (activeStatusFilter === "ALL" ? "NOT REPORTED" : activeStatusFilter)));
    const created = document.createElement("td");
    created.textContent = formatTime(alert.created_at);
    const occurrences = document.createElement("td");
    occurrences.textContent = numberFormat.format(alert.occurrence_count ?? 1);
    const scan = document.createElement("td");
    scan.textContent = alert.scan_id ? `#${alert.scan_id}` : "—";
    const updatedResolved = document.createElement("td");
    const updated = document.createElement("div");
    updated.textContent = `UPDATED ${formatTime(alert.updated_at)}`;
    const resolved = document.createElement("div");
    resolved.className = "hint";
    resolved.textContent = alert.resolved_at ? `RESOLVED ${formatTime(alert.resolved_at)}` : "NOT RESOLVED";
    updatedResolved.append(updated, resolved);
    const actions = document.createElement("td");
    if ((alert.status || (activeStatusFilter === "ALL" ? "OPEN" : activeStatusFilter)).toUpperCase() !== "RESOLVED") {
      const button = document.createElement("button");
      button.className = "table-button";
      button.type = "button";
      button.textContent = "Resolve";
      button.addEventListener("click", async () => {
        try {
          await request(`/alerts/${alert.id}/resolve`, { method: "PATCH" });
          await loadAlerts();
          toast("Alert resolved.");
        } catch (error) { toast(error.message, true); }
      });
      actions.append(button);
    }
    tr.append(ruleCell, message, severityCell, statusCell, occurrences, scan, updatedResolved, created, actions);
    body.append(tr);
  });
}

function renderLedger(scans) {
  const body = document.querySelector("#ledger-rows");
  body.replaceChildren();
  if (!scans.length) {
    body.innerHTML = '<tr><td class="empty-row" colspan="9">No scan records available.</td></tr>';
    return;
  }
  scans.forEach((scan) => {
    const tr = document.createElement("tr");
    const id = document.createElement("td");
    id.textContent = `#${scan.id}`;
    const item = document.createElement("td");
    const itemName = document.createElement("strong");
    itemName.textContent = scan.item_name || "Unknown";
    const tag = document.createElement("div");
    tag.className = "hint";
    tag.textContent = scan.tag_id || "—";
    item.append(itemName, tag);
    const movement = document.createElement("td");
    movement.textContent = `${String(scan.action || "").toUpperCase()} × ${scan.qty || 1}`;
    const device = document.createElement("td");
    device.textContent = scan.device_id || "—";
    const date = document.createElement("div");
    date.className = "hint";
    date.textContent = formatTime(scan.created_at);
    device.append(date);
    const photo = document.createElement("td");
    if (scan.photo_path) {
      const link = document.createElement("a");
      link.href = scan.photo_path;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      const thumb = document.createElement("img");
      thumb.className = "thumb";
      thumb.src = scan.photo_path;
      thumb.alt = `Evidence for scan ${scan.id}`;
      link.append(thumb);
      photo.append(link);
    } else photo.textContent = "—";
    const qc = document.createElement("td");
    qc.append(statusPill(scan.image_qc_status || "NONE"));
    const metrics = document.createElement("div");
    metrics.className = "hint";
    metrics.textContent = `L ${scan.image_luma ?? "—"} · S ${scan.image_sharpness ?? "—"}`;
    qc.append(metrics);
    const hash = document.createElement("td");
    const hashText = document.createElement("code");
    hashText.className = "hash-short";
    hashText.textContent = scan.image_sha256 ? `${scan.image_sha256.slice(0, 12)}…` : "—";
    hash.append(hashText);
    const debounce = document.createElement("td");
    debounce.append(statusPill(scan.debounced ? "WARN" : "OK"));
    const metadata = document.createElement("td");
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = "View";
    const metadataText = document.createElement("code");
    metadataText.className = "meta-json";
    const parsedMeta = scan.meta !== undefined
      ? scan.meta
      : (() => {
        try { return JSON.parse(scan.meta_json || "{}"); } catch { return null; }
      })();
    metadataText.textContent = JSON.stringify(parsedMeta);
    details.append(summary, metadataText);
    metadata.append(details);
    tr.append(id, item, movement, device, photo, qc, hash, debounce, metadata);
    body.append(tr);
  });
}

function renderRules() {
  const list = document.querySelector("#rules-list");
  list.replaceChildren();
  if (!state.rules.length) {
    const empty = document.createElement("div");
    empty.className = "empty-card";
    empty.textContent = "No automation rules returned.";
    list.append(empty);
    return;
  }
  state.rules.forEach((rule) => {
    const row = document.createElement("div");
    row.className = "rule-row";
    const code = document.createElement("code");
    code.className = "rule-code";
    code.textContent = rule.rule_code;
    const description = document.createElement("div");
    description.className = "rule-description";
    description.textContent = rule.description || "";
    const thresholdWrap = document.createElement("label");
    thresholdWrap.className = "rule-threshold";
    thresholdWrap.append(document.createTextNode("Threshold"));
    const threshold = document.createElement("input");
    threshold.type = "number";
    threshold.step = "any";
    threshold.min = "0";
    threshold.value = rule.threshold;
    threshold.setAttribute("aria-label", `${rule.rule_code} threshold`);
    threshold.addEventListener("change", async () => {
      try {
        const updated = await request(`/rules/${encodeURIComponent(rule.rule_code)}`, {
          method: "PATCH", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ threshold: Number(threshold.value) }),
        });
        Object.assign(rule, updated);
        toast(`${rule.rule_code} threshold saved.`);
      } catch (error) {
        threshold.value = rule.threshold;
        toast(error.message, true);
      }
    });
    thresholdWrap.append(threshold);
    const toggleLabel = document.createElement("label");
    toggleLabel.className = "switch";
    toggleLabel.title = `Toggle ${rule.rule_code}`;
    const toggle = document.createElement("input");
    toggle.type = "checkbox";
    toggle.checked = Boolean(rule.enabled);
    toggle.setAttribute("aria-label", `Enable ${rule.rule_code}`);
    const track = document.createElement("span");
    toggle.addEventListener("change", async () => {
      try {
        const updated = await request(`/rules/${encodeURIComponent(rule.rule_code)}`, {
          method: "PATCH", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: toggle.checked }),
        });
        Object.assign(rule, updated);
        toast(`${rule.rule_code} ${rule.enabled ? "enabled" : "disabled"}.`);
      } catch (error) {
        toggle.checked = !toggle.checked;
        toast(error.message, true);
      }
    });
    toggleLabel.append(toggle, track);
    row.append(code, description, thresholdWrap, toggleLabel);
    list.append(row);
  });
}

function setSystemStatus(kind, text) {
  const badge = document.querySelector("#system-status");
  badge.className = `system-badge ${kind}`;
  badge.lastElementChild.textContent = text;
}

async function loadStatus() {
  if (state.demo) {
    state.status = await request("/status");
    setSystemStatus("demo", "DEMO");
    return;
  }
  try {
    state.status = await request("/status");
    setSystemStatus("online", state.status.database_ok ? "ONLINE" : "DB ERROR");
  } catch {
    state.status = null;
    setSystemStatus("offline", "OFFLINE");
  }
}

async function loadAlerts() {
  const params = new URLSearchParams();
  params.set("status", document.querySelector("#alert-status").value);
  const severity = document.querySelector("#alert-severity").value;
  if (severity) params.set("severity", severity);
  const rows = await request(`/alerts?${params.toString()}`);
  state.alerts = rows;
  renderAlerts(rows);
}

async function loadBom() {
  const batches = await request("/bom/batches");
  const select = document.querySelector("#bom-batch");
  const selected = select.value;
  select.replaceChildren(new Option("Latest batch", ""));
  batches.forEach((batch) => {
    select.add(new Option(`${batch.batch_id} · ${batch.item_count} rows`, batch.batch_id));
  });
  if ([...select.options].some((option) => option.value === selected)) select.value = selected;
  const query = select.value ? `?batch_id=${encodeURIComponent(select.value)}` : "";
  const rows = await request(`/bom${query}`);
  const body = document.querySelector("#bom-rows");
  body.replaceChildren();
  if (!rows.length) {
    body.innerHTML = '<tr><td class="empty-row" colspan="6">No BOM batch loaded.</td></tr>';
    return;
  }
  rows.forEach((bom) => {
    const tr = document.createElement("tr");
    const part = document.createElement("td");
    const designator = document.createElement("strong");
    designator.textContent = bom.designator || "—";
    const name = document.createElement("div");
    name.className = "hint";
    name.textContent = bom.part_name || "—";
    part.append(designator, name);
    const value = document.createElement("td");
    value.textContent = `${bom.raw_value || "—"} → ${bom.norm_value || "—"}`;
    const footprint = document.createElement("td");
    footprint.textContent = `${bom.raw_footprint || "—"} → ${bom.norm_footprint || "—"}`;
    const required = document.createElement("td");
    required.textContent = numberFormat.format(bom.required_qty || 0);
    const available = document.createElement("td");
    available.textContent = numberFormat.format(bom.available_qty || 0);
    const shortage = document.createElement("td");
    shortage.append(statusPill(Number(bom.shortage_qty) > 0 ? "LOW_STOCK" : "OK"));
    shortage.append(document.createTextNode(` ${numberFormat.format(bom.shortage_qty || 0)}`));
    tr.append(part, value, footprint, required, available, shortage);
    body.append(tr);
  });
}

async function loadLedger() {
  state.scans = await request("/scans?limit=100");
  renderLedger(state.scans);
}

async function loadDashboard() {
  const [items, scans, summary] = await Promise.all([
    request("/items"), request("/scans?limit=100"), request("/summary"),
  ]);
  state.items = items;
  state.scans = scans;
  state.summary = summary;
  renderInventory();
  renderLedger(scans);
  await loadStatus();
}

async function loadAutomationView() {
  const [rules] = await Promise.all([request("/rules"), loadAlerts()]);
  state.rules = rules;
  renderRules();
}

function toast(message, isError = false) {
  const element = document.createElement("div");
  element.className = `toast${isError ? " toast-error" : ""}`;
  element.textContent = message;
  document.querySelector("#toast-region").append(element);
  window.setTimeout(() => element.remove(), 5000);
}

function setView(name) {
  document.querySelectorAll("[data-view]").forEach((button) => button.classList.toggle("active", button.dataset.view === name));
  document.querySelectorAll("[data-view-panel]").forEach((panel) => {
    const active = panel.dataset.viewPanel === name;
    panel.hidden = !active;
    panel.classList.toggle("active-view", active);
  });
  document.querySelector("#page-title").textContent = viewTitles[name] || viewTitles.inventory;
  const period = document.createElement("span");
  period.className = "heading-period";
  period.textContent = ".";
  document.querySelector("#page-title").append(period);
  if (name === "automation") loadAutomationView().catch((error) => toast(error.message, true));
  if (name === "bom") loadBom().catch((error) => toast(error.message, true));
  if (name === "ledger") loadLedger().catch((error) => toast(error.message, true));
}

document.querySelectorAll("[data-view]").forEach((button) => button.addEventListener("click", () => setView(button.dataset.view)));
document.querySelector("#item-search").addEventListener("input", renderInventory);
document.querySelector("#status-filter").addEventListener("change", renderInventory);
document.querySelector("#category-filter").addEventListener("change", renderInventory);
document.querySelector("#alert-status").addEventListener("change", () => loadAlerts().catch((error) => toast(error.message, true)));
document.querySelector("#alert-severity").addEventListener("change", () => loadAlerts().catch((error) => toast(error.message, true)));
document.querySelector("#bom-batch").addEventListener("change", () => loadBom().catch((error) => toast(error.message, true)));
document.querySelector("#refresh-button").addEventListener("click", async () => {
  try {
    await loadDashboard();
    if (document.querySelector("#view-automation").classList.contains("active-view")) await loadAutomationView();
    if (document.querySelector("#view-bom").classList.contains("active-view")) await loadBom();
    toast("Workspace data refreshed.");
  } catch (error) { toast(error.message, true); }
});
document.querySelector("#ledger-refresh").addEventListener("click", () => loadLedger().catch((error) => toast(error.message, true)));
document.querySelector("#demo-mode").addEventListener("change", async (event) => {
  state.demo = event.target.checked;
  setSystemStatus(state.demo ? "demo" : "offline", state.demo ? "DEMO" : "OFFLINE");
  try {
    await loadDashboard();
    toast(state.demo ? "In-memory demo data enabled; no changes are sent to the backend." : "Live API mode enabled.");
  } catch (error) { toast(error.message, true); }
});

document.querySelectorAll("[data-open-dialog]").forEach((button) => button.addEventListener("click", () => {
  const dialog = document.getElementById(button.dataset.openDialog);
  document.querySelector("#item-message").textContent = "";
  dialog.showModal();
}));
document.querySelectorAll("[data-close-dialog]").forEach((button) => button.addEventListener("click", () => button.closest("dialog").close()));

document.querySelector("#item-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const message = document.querySelector("#item-message");
  message.textContent = "";
  const data = new FormData(form);
  const payload = {
    name: data.get("name"),
    tag_id: data.get("tag_id"),
    current_qty: Number(data.get("current_qty")),
    min_qty: Number(data.get("min_qty")),
  };
  try {
    await request("/items", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    form.reset();
    form.closest("dialog").close();
    await loadDashboard();
    toast("Item added.");
  } catch (error) { message.textContent = error.message; }
});

document.querySelector("#movement-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const message = document.querySelector("#movement-message");
  message.classList.remove("error");
  message.textContent = "";
  const data = new FormData(form);
  const payload = {
    tag_id: data.get("tag_id"),
    action: data.get("action"),
    qty: Number(data.get("qty")),
    device_id: "dashboard",
    event_id: window.crypto && window.crypto.randomUUID ? window.crypto.randomUUID() : `${Date.now()}-${Math.random()}`,
  };
  try {
    await request("/scan", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    message.textContent = "Stock movement recorded.";
    await loadDashboard();
  } catch (error) { message.textContent = error.message; message.classList.add("error"); }
});

document.querySelector("#log-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const message = document.querySelector("#log-message");
  message.classList.remove("error");
  message.textContent = "";
  const data = new FormData(form);
  const payload = { uid: data.get("uid"), direction: data.get("direction"), ts: 0, device: data.get("device") || "esp32-c5" };
  try {
    const result = await request("/log", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    renderOLED(result.oled_lines || [result.display || result.message || "SCAN ACCEPTED", "", "", ""]);
    message.textContent = result.message || result.display || (result.debounced ? "Scan debounced." : "RFID scan accepted.");
    document.querySelector("#snapshot-scan-id").value = result.scan_id || "";
    await loadDashboard();
  } catch (error) {
    renderOLED(["SCAN REJECTED", error.message, "", ""]);
    message.textContent = error.message;
    message.classList.add("error");
  }
});

let webcamStream = null;
async function snapshotUpload(file) {
  const message = document.querySelector("#snapshot-message");
  message.classList.remove("error");
  message.textContent = "Uploading image and calculating quality metrics…";
  const form = new FormData();
  form.append("file", file, file.name || "capture.jpg");
  const scanId = document.querySelector("#snapshot-scan-id").value;
  const captureId = document.querySelector("#snapshot-capture-id").value;
  if (scanId) form.append("scan_id", scanId);
  if (captureId) form.append("capture_id", captureId);
  form.append("device_id", "cam-01");
  try {
    const result = await request("/snapshot", { method: "POST", body: form });
    message.textContent = `Saved ${result.image_url || "snapshot"}${result.scan_id ? ` · scan #${result.scan_id}` : ""}.`;
    const output = document.querySelector("#snapshot-result");
    output.replaceChildren();
    [
      `QC / ${result.image_qc_status || "—"}`,
      `LUMA / ${result.image_luma ?? "—"}`,
      `SHARPNESS / ${result.image_sharpness ?? "—"}`,
      `SHA-256 / ${result.image_sha256 || "—"}`,
      `DUPLICATE / ${result.duplicate ? `YES${result.duplicate_scan_id ? ` · scan #${result.duplicate_scan_id}` : ""}` : "NO"}`,
    ].forEach((text) => {
      const span = document.createElement("span");
      span.textContent = text;
      output.append(span);
    });
    if (result.scan_id) document.querySelector("#snapshot-scan-id").value = result.scan_id;
    await loadLedger();
  } catch (error) {
    message.classList.add("error");
    message.textContent = error.message;
  }
}

document.querySelector("#webcam-start").addEventListener("click", async () => {
  const video = document.querySelector("#webcam");
  const placeholder = document.querySelector("#camera-placeholder");
  try {
    webcamStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false });
    video.srcObject = webcamStream;
    await video.play();
    video.classList.add("active");
    placeholder.hidden = true;
    document.querySelector("#webcam-capture").disabled = false;
  } catch (error) {
    toast(`Webcam unavailable: ${error.message}`, true);
  }
});
document.querySelector("#webcam-capture").addEventListener("click", () => {
  const video = document.querySelector("#webcam");
  const canvas = document.querySelector("#capture-canvas");
  if (!video.videoWidth || !video.videoHeight) return;
  canvas.width = video.videoWidth;
  canvas.height = video.videoHeight;
  canvas.getContext("2d").drawImage(video, 0, 0);
  canvas.toBlob((blob) => {
    if (blob) snapshotUpload(new File([blob], `webcam-${Date.now()}.jpg`, { type: "image/jpeg" }));
  }, "image/jpeg", 0.92);
});
document.querySelector("#snapshot-file").addEventListener("change", (event) => {
  const file = event.target.files[0];
  if (file) snapshotUpload(file);
});
document.querySelector("#manual-trigger").addEventListener("click", async () => {
  const payload = { device_id: "cam-01" };
  const scanId = Number(document.querySelector("#snapshot-scan-id").value);
  const uid = document.querySelector("#log-form [name=uid]").value.trim();
  if (scanId > 0) payload.scan_id = scanId;
  if (uid) payload.tag_id = uid;
  try {
    const result = await request("/trigger/manual", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    document.querySelector("#trigger-result").textContent = `Queued job #${result.job.id} · ${result.job.status}`;
    document.querySelector("#snapshot-capture-id").value = result.job.id;
    toast("Camera trigger queued.");
  } catch (error) {
    document.querySelector("#trigger-result").textContent = error.message;
    toast(error.message, true);
  }
});

document.querySelector("#bom-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const message = document.querySelector("#bom-message");
  message.classList.remove("error");
  const data = new FormData(form);
  try {
    const result = await request("/bom/upload", { method: "POST", body: data });
    message.textContent = `Batch ${result.batch_id} uploaded · ${result.item_count} lines · ${result.shortage_count} shortage lines.`;
    await loadBom();
  } catch (error) {
    message.classList.add("error");
    message.textContent = error.message;
  }
});
document.querySelector('#bom-form input[type="file"]').addEventListener("change", (event) => {
  document.querySelector("#bom-file-name").textContent = event.target.files[0]?.name || "No file selected";
});

document.querySelectorAll("form").forEach((form) => form.addEventListener("reset", () => {
  form.querySelectorAll(".form-message").forEach((message) => message.classList.remove("error"));
}));
window.addEventListener("beforeunload", () => {
  if (webcamStream) webcamStream.getTracks().forEach((track) => track.stop());
});

loadDashboard().catch((error) => {
  setSystemStatus("offline", "OFFLINE");
  toast(`Could not load live inventory: ${error.message}`, true);
});
window.setInterval(() => loadStatus(), 30000);
