const form = document.querySelector("#settingsForm");
const tokenInput = document.querySelector("#token");
const intervalInput = document.querySelector("#intervalMinutes");
const batchSizeInput = document.querySelector("#batchSize");
const batchDelayInput = document.querySelector("#batchDelaySeconds");
const batchConcurrencyInput = document.querySelector("#batchConcurrency");
const inactiveRepoDaysInput = document.querySelector("#inactiveRepoDays");
const inactiveCheckIntervalInput = document.querySelector("#inactiveCheckIntervalHours");
const fetchWindowEnabledInput = document.querySelector("#fetchWindowEnabled");
const includePrereleasesInput = document.querySelector("#includePrereleases");
const fetchWindowStartInput = document.querySelector("#fetchWindowStart");
const fetchWindowEndInput = document.querySelector("#fetchWindowEnd");
const statusEl = document.querySelector("#status");
const summaryEl = document.querySelector("#settingsSummary");
const toastEl = document.querySelector("#toast");
const backHome = document.querySelector("#backHome");
let toastTimer = null;

function formatDate(value) {
  if (!value) return "未知时间";
  return new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "medium",
    timeStyle: "short"
  }).format(new Date(value));
}

async function api(path, options) {
  const response = await fetch(path, {
    headers: { "content-type": "application/json" },
    ...options
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.error || `请求失败：${response.status}`);
  }
  return response.json();
}

function renderConfig(config) {
  intervalInput.value = config.intervalMinutes;
  batchSizeInput.value = config.batchSize;
  batchDelayInput.value = config.batchDelaySeconds;
  batchConcurrencyInput.value = config.batchConcurrency;
  inactiveRepoDaysInput.value = config.inactiveRepoDays;
  inactiveCheckIntervalInput.value = config.inactiveCheckIntervalHours;
  fetchWindowEnabledInput.checked = Boolean(config.fetchWindowEnabled);
  includePrereleasesInput.checked = Boolean(config.includePrereleases);
  fetchWindowStartInput.value = config.fetchWindowStart;
  fetchWindowEndInput.value = config.fetchWindowEnd;

  const tokenText = config.tokenConfigured ? "Token 已配置" : "等待配置 Token";
  const syncText = config.lastSyncAt ? `上次同步 ${formatDate(config.lastSyncAt)}` : "尚未同步";
  const nextText = config.nextSyncAt ? `下次 ${formatDate(config.nextSyncAt)}` : "";
  const windowText = config.fetchWindowEnabled ? `获取时间段 ${config.fetchWindowStart}-${config.fetchWindowEnd}` : "";
  const releaseModeText = config.includePrereleases ? "包含 Pre-release" : "仅 Release";
  const progress = config.syncProgress;
  const progressText = progress
    ? `正在同步：第 ${progress.batch || 0}/${progress.batches || 0} 批，已处理 ${progress.processed || 0}/${progress.total || 0}，缓存命中 ${progress.cacheHits || 0}，低活跃跳过 ${progress.inactiveSkips || 0}`
    : "";
  statusEl.textContent = [tokenText, releaseModeText, windowText, progressText || syncText, nextText, config.syncError].filter(Boolean).join(" · ");
  summaryEl.textContent = `${config.starredCount || 0} 个 starred 仓库，${config.releaseCount || 0} 条 release`;
}

function showToast(message) {
  if (toastTimer) {
    clearTimeout(toastTimer);
  }
  toastEl.textContent = message;
  toastEl.classList.add("show");
  toastTimer = setTimeout(() => {
    toastEl.classList.remove("show");
  }, 2400);
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const payload = {
    token: tokenInput.value,
    intervalMinutes: intervalInput.value,
    batchSize: batchSizeInput.value,
    batchDelaySeconds: batchDelayInput.value,
    batchConcurrency: batchConcurrencyInput.value,
    inactiveRepoDays: inactiveRepoDaysInput.value,
    inactiveCheckIntervalHours: inactiveCheckIntervalInput.value,
    fetchWindowEnabled: fetchWindowEnabledInput.checked,
    includePrereleases: includePrereleasesInput.checked,
    fetchWindowStart: fetchWindowStartInput.value,
    fetchWindowEnd: fetchWindowEndInput.value
  };

  const config = await api("/api/config", {
    method: "PUT",
    body: JSON.stringify(payload)
  });
  tokenInput.value = "";
  renderConfig(config);
  showToast("设置已保存");
});

backHome.addEventListener("click", () => {
  if (sessionStorage.getItem("gitfeedEnteredSettings") === "1") {
    sessionStorage.removeItem("gitfeedEnteredSettings");
    window.history.back();
    return;
  }
  window.location.replace("/");
});

renderConfig(await api("/api/config"));
