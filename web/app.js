const $ = (selector) => document.querySelector(selector);
const compact = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const number = new Intl.NumberFormat("en");
const quotaNumber = new Intl.NumberFormat("en", { maximumFractionDigits: 2 });
const date = new Intl.DateTimeFormat("en", { month: "short", day: "2-digit" });
const dateTime = new Intl.DateTimeFormat("en", { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit" });
const escapeHtml = (value) => String(value).replace(/[&<>'"]/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[character]);

function renderBars(items) {
  const maximum = Math.max(...items.map((item) => item.total), 1);
  $("#chart").innerHTML = items.map((item) => {
    const height = Math.max(2, item.total * 100 / maximum);
    return `<div class="bar-column" style="--height:${height}%" data-tip="${date.format(new Date(`${item.date}T12:00:00`))}: ${number.format(item.total)}"><i style="height:${height}%"></i></div>`;
  }).join("");
  const peak = items.reduce((best, item) => item.total > best.total ? item : best, { total: 0 });
  $("#peak").textContent = peak.total ? `Peak ${date.format(new Date(`${peak.date}T12:00:00`))} · ${compact.format(peak.total)}` : "No usage yet";
}

function rows(values, type) {
  const maximum = Math.max(...values.map((item) => item.total), 1);
  return values.map((item) => {
    const source = item.source || item.name;
    const label = escapeHtml(type === "model" ? item.model : source.toUpperCase());
    return `<div class="${type}-row ${escapeHtml(source)}"><b title="${label}">${label}</b><div class="track"><i style="width:${item.total * 100 / maximum}%"></i></div><span>${compact.format(item.total)}</span></div>`;
  }).join("") || `<p class="empty">No usage in this period.</p>`;
}

function renderQuotas(quotas) {
  $("#quotas").innerHTML = quotas.map((quota) => {
    const remaining = Math.round(quota.remaining * 100);
    const used = 100 - remaining;
    const reset = quota.reset_time ? `Resets ${dateTime.format(new Date(quota.reset_time))}` : "Reset time unavailable";
    const balance = quota.available_units == null || quota.total_units == null
      ? "" : ` (${quotaNumber.format(quota.available_units)} / ${quotaNumber.format(quota.total_units)})`;
    return `<div class="quota ${escapeHtml(quota.source)}"><div class="quota-title"><b>${escapeHtml(quota.group)} <span aria-hidden="true">·</span> ${escapeHtml(quota.name)}</b><strong>${used}% <small>used</small></strong></div><div class="track" role="meter" aria-label="${escapeHtml(quota.group)} ${escapeHtml(quota.name)} usage" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${used}"><i style="width:${used}%"></i></div><div class="quota-meta"><span>${remaining}% available${balance}</span><span>${reset}</span>${quota.observed_at ? `<span>Updated ${dateTime.format(new Date(quota.observed_at))}</span>` : ""}</div></div>`;
  }).join("") || `<p class="empty">No quota information available.</p>`;
}

function render(data) {
  const { totals, period } = data;
  $("#period").textContent = `${date.format(new Date(`${period.start}T12:00:00`))} — ${date.format(new Date(`${period.end}T12:00:00`))}, ${period.end.slice(0, 4)} · last ${period.days} ${period.days === 1 ? "day" : "days"}`;
  $("#total").textContent = compact.format(totals.total);
  $("#side-total").textContent = compact.format(totals.total);
  $("#change").textContent = data.change_percent == null ? "no previous period" : `${data.change_percent >= 0 ? "+" : ""}${data.change_percent.toFixed(1)}% vs. previous period`;
  $("#breakdown").textContent = `${compact.format(totals.input)} input · ${compact.format(totals.output)} output · ${compact.format(totals.cached)} cached · ${compact.format(totals.reasoning)} reasoning`;
  $("#activity").textContent = `${data.sessions} sessions · ${data.active_days} active days · ${compact.format(totals.total / Math.max(1, data.active_days))} tokens/active day`;
  const sourceRows = ["codex", "agy", "claude", "opencode"].map((source) => ({ source, total: data.by_source[source] || 0 }));
  $("#tools").innerHTML = rows(sourceRows, "tool");
  $("#models").innerHTML = rows(data.models, "model");
  renderBars(data.daily);
  renderQuotas(data.quotas);
  $("#cache-rate").textContent = `${totals.input ? (totals.cached * 100 / totals.input).toFixed(1) : "0.0"}%`;
  $("#last-sync").textContent = dateTime.format(new Date(data.generated_at));
  $("#sources").textContent = `${data.sources.codex_files} Codex sessions · ${data.sources.agy_files} Agy files · ${data.sources.claude_files || 0} Claude files · ${data.sources.opencode_files || 0} OpenCode files`;
  $("#warning").textContent = data.warnings.length ? `${data.warnings.length} warning${data.warnings.length === 1 ? "" : "s"}` : "All sources read successfully";
}

async function refresh() {
  const button = $("#refresh");
  button.disabled = true;
  button.classList.add("loading");
  $("#status-dot").style.background = "#febc2e";
  try {
    const response = await fetch(`/api/usage?days=${$("#days").value}`, { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not refresh usage");
    render(data);
    $("#status-dot").style.background = "#62e5ad";
  } catch (error) {
    $("#warning").textContent = error.message;
    $("#status-dot").style.background = "#ff5f57";
  } finally {
    button.disabled = false;
    button.classList.remove("loading");
  }
}

$("#refresh").addEventListener("click", refresh);
$("#days").addEventListener("change", refresh);
refresh();
