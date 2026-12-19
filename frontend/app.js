const state = { items: [], scans: [], alerts: [], summary: {} };
const numberFormat = new Intl.NumberFormat();

async function request(path, options) {
  const response = await fetch(path, options);
  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json") ? await response.json() : null;
  if (!response.ok) {
    throw new Error(body && (body.message || body.detail) ? body.message || body.detail : `Request failed (${response.status})`);
  }
  return body;
}

function setRows(element, rows, emptyMessage, columns) {
  element.replaceChildren();
  if (!rows.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.className = "empty-state";
    cell.colSpan = columns;
    cell.textContent = emptyMessage;
    row.append(cell);
    element.append(row);
    return;
  }
  rows.forEach((row) => element.append(row));
}

function renderInventory() {
  const query = document.querySelector("#item-search").value.trim().toLowerCase();
  const filtered = state.items.filter((item) =>
    `${item.name} ${item.tag_id}`.toLowerCase().includes(query),
  );
  const rows = filtered.map((item) => {
    const tr = document.createElement("tr");
    const name = document.createElement("td");
    name.className = "item-name";
    name.textContent = item.name;
    const tag = document.createElement("td");
    const tagCode = document.createElement("span");
    tagCode.className = "tag-code";
    tagCode.textContent = item.tag_id;
    tag.append(tagCode);
    const quantity = document.createElement("td");
    quantity.className = "quantity-cell";
    quantity.textContent = numberFormat.format(item.current_qty);
    const minimum = document.createElement("td");
    minimum.textContent = numberFormat.format(item.min_qty);
    const status = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = `badge ${item.is_low_stock ? "badge-low" : "badge-good"}`;
    const indicator = document.createElement("i");
    badge.append(indicator, document.createTextNode(item.is_low_stock ? " Low stock" : " In stock"));
    status.append(badge);
    tr.append(name, tag, quantity, minimum, status);
    return tr;
  });
  setRows(document.querySelector("#inventory-rows"), rows, "No matching inventory items.", 5);
  document.querySelector("#item-count").textContent = `${filtered.length} ${filtered.length === 1 ? "item" : "items"}`;
  document.querySelector("#inventory-footer").textContent = `${state.items.length} registered ${state.items.length === 1 ? "item" : "items"}`;
  document.querySelector("#stat-items").textContent = numberFormat.format(state.summary.total_items || 0);
  document.querySelector("#stat-units").textContent = numberFormat.format(state.summary.total_units || 0);
  document.querySelector("#stat-low").textContent = numberFormat.format(state.summary.low_stock_count || 0);
  const options = document.querySelector("#tag-options");
  options.replaceChildren();
  state.items.forEach((item) => {
    const option = document.createElement("option");
    option.value = item.tag_id;
    option.label = item.name;
    options.append(option);
  });
}

function formatTime(value) {
  if (!value) return "—";
  const parsed = new Date(`${value.replace(" ", "T")}Z`);
  return Number.isNaN(parsed.getTime())
    ? value
    : parsed.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function renderScans() {
  const rows = state.scans.slice(0, 8).map((scan) => {
    const tr = document.createElement("tr");
    const name = document.createElement("td");
    name.className = "item-name";
    name.textContent = scan.item_name;
    const action = document.createElement("td");
    const movement = document.createElement("span");
    movement.className = `movement-type ${scan.action === "in" ? "movement-in" : "movement-out"}`;
    const direction = document.createElement("i");
    direction.textContent = scan.action === "in" ? "↓" : "↑";
    movement.append(direction, document.createTextNode(scan.action === "in" ? " Stock in" : " Stock out"));
    action.append(movement);
    const qty = document.createElement("td");
    qty.className = "quantity-cell";
    qty.textContent = `${scan.action === "in" ? "+" : "−"}${numberFormat.format(scan.qty)}`;
    const device = document.createElement("td");
    device.textContent = scan.device_id || "—";
    const photo = document.createElement("td");
    if (scan.photo_path) {
      const link = document.createElement("a");
      link.className = "photo-link";
      link.href = scan.photo_path;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "View photo";
      photo.append(link);
    } else {
      photo.textContent = "—";
      photo.className = "muted";
    }
    const time = document.createElement("td");
    time.className = "muted";
    time.textContent = formatTime(scan.created_at);
    tr.append(name, action, qty, device, photo, time);
    return tr;
  });
  setRows(document.querySelector("#movement-rows"), rows, "No stock movements yet.", 6);

  document.querySelector("#stat-today").textContent = numberFormat.format(state.summary.movements_today || 0);
}

function renderAlerts() {
  const container = document.querySelector("#alert-list");
  container.replaceChildren();
  document.querySelector("#alert-count").textContent = numberFormat.format(state.summary.total_alerts || 0);
  if (!state.alerts.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "No alerts right now.";
    container.append(empty);
    return;
  }
  state.alerts.slice(0, 5).forEach((alert) => {
    const entry = document.createElement("div");
    entry.className = "alert-entry";
    const icon = document.createElement("span");
    icon.className = `alert-icon alert-${alert.alert_type}`;
    icon.textContent = alert.alert_type === "low_stock" ? "↓" : "!";
    const copy = document.createElement("div");
    copy.className = "alert-copy";
    const message = document.createElement("strong");
    message.textContent = alert.message;
    const time = document.createElement("small");
    time.textContent = formatTime(alert.created_at);
    copy.append(message, time);
    entry.append(icon, copy);
    container.append(entry);
  });
}

async function loadDashboard() {
  const [items, scans, alerts, summary] = await Promise.all([
    request("/items"),
    request("/scans?limit=100"),
    request("/alerts?limit=20"),
    request("/summary"),
  ]);
  state.items = items;
  state.scans = scans;
  state.alerts = alerts;
  state.summary = summary;
  renderInventory();
  renderScans();
  renderAlerts();
}

function showToast(message, kind = "success") {
  const toast = document.createElement("div");
  toast.className = `toast toast-${kind}`;
  toast.textContent = message;
  document.querySelector("#toast-region").append(toast);
  window.setTimeout(() => toast.remove(), 4200);
}

function setFormError(form, message = "") {
  form.querySelector(".dialog-error").textContent = message;
}

document.querySelectorAll("[data-open-dialog]").forEach((button) => {
  button.addEventListener("click", () => {
    const dialog = document.getElementById(button.dataset.openDialog);
    setFormError(dialog, "");
    dialog.showModal();
  });
});

document.querySelectorAll("[data-close-dialog]").forEach((button) => {
  button.addEventListener("click", () => button.closest("dialog").close());
});

document.querySelector("#item-search").addEventListener("input", renderInventory);
document.querySelector("#refresh-button").addEventListener("click", async () => {
  try {
    await loadDashboard();
    showToast("Inventory is up to date.");
  } catch (error) {
    showToast(error.message, "error");
  }
});

document.querySelector("#item-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  setFormError(form);
  const data = new FormData(form);
  const payload = {
    name: data.get("name"),
    tag_id: data.get("tag_id"),
    current_qty: Number(data.get("current_qty")),
    min_qty: Number(data.get("min_qty")),
  };
  try {
    await request("/items", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    form.reset();
    form.querySelector('[name="current_qty"]').value = "0";
    form.querySelector('[name="min_qty"]').value = "5";
    form.closest("dialog").close();
    await loadDashboard();
    showToast("Item added to inventory.");
  } catch (error) {
    setFormError(form, error.message);
  }
});

document.querySelector("#movement-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  setFormError(form);
  const data = new FormData(form);
  const photo = data.get("photo");
  const eventId = window.crypto && window.crypto.randomUUID ? window.crypto.randomUUID() : `${Date.now()}-${Math.random()}`;
  const requestOptions = photo && photo.size
    ? { method: "POST", body: new FormData() }
    : { method: "POST", headers: { "Content-Type": "application/json" }, body: "" };

  if (photo && photo.size) {
    const body = requestOptions.body;
    body.append("tag_id", data.get("tag_id"));
    body.append("action", data.get("action"));
    body.append("qty", data.get("qty"));
    body.append("device_id", data.get("device_id") || "dashboard");
    body.append("event_id", eventId);
    body.append("photo", photo);
  } else {
    requestOptions.body = JSON.stringify({
      tag_id: data.get("tag_id"),
      action: data.get("action"),
      qty: Number(data.get("qty")),
      device_id: data.get("device_id") || "dashboard",
      event_id: eventId,
    });
  }

  try {
    const result = await request(photo && photo.size ? "/scan/photo" : "/scan", requestOptions);
    form.reset();
    form.querySelector('[name="qty"]').value = "1";
    form.querySelector('[name="device_id"]').value = "dashboard";
    form.closest("dialog").close();
    await loadDashboard();
    showToast(result.duplicate ? "This movement was already saved." : "Stock movement recorded.");
  } catch (error) {
    setFormError(form, error.message);
  }
});

loadDashboard().catch((error) => {
  showToast(`Could not load inventory: ${error.message}`, "error");
});
window.setInterval(() => loadDashboard().catch((error) => showToast(error.message, "error")), 30000);
