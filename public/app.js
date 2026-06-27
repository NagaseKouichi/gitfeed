const pageSize = 12;
let page = 1;
let hasMore = true;
let loading = false;
let config = null;

const statusEl = document.querySelector("#status");
const summaryEl = document.querySelector("#summary");
const countBadge = document.querySelector("#countBadge");
const releaseList = document.querySelector("#releaseList");
const sentinel = document.querySelector("#sentinel");
const syncNow = document.querySelector("#syncNow");
const openSettings = document.querySelector("#openSettings");
const backToTop = document.querySelector("#backToTop");

sessionStorage.removeItem("gitfeedEnteredSettings");

function formatDate(value) {
  if (!value) return "未知时间";
  return new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "medium",
    timeStyle: "short"
  }).format(new Date(value));
}

function shortBody(text) {
  const normalized = (text || "").replace(/\r/g, "").trim();
  if (!normalized) return "这个 release 没有填写说明。";
  return normalized.length > 420 ? `${normalized.slice(0, 420)}...` : normalized;
}

function escapeHtml(value) {
  return String(value || "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function renderConfig(nextConfig) {
  config = nextConfig;
  countBadge.textContent = String(config.releaseCount || 0);
  summaryEl.textContent = `${config.starredCount || 0} 个 starred 仓库，${config.releaseCount || 0} 条 release`;

  const tokenText = config.tokenConfigured ? "Token 已配置" : "等待配置 Token";
  const progress = config.syncProgress;
  const progressText = progress
    ? `第 ${progress.batch || 0}/${progress.batches || 0} 批，已处理 ${progress.processed || 0}/${progress.total || 0}，缓存命中 ${progress.cacheHits || 0}，低活跃跳过 ${progress.inactiveSkips || 0}`
    : "";
  const syncText = config.syncStatus === "syncing"
    ? `正在同步${progressText ? `：${progressText}` : ""}`
    : config.lastSyncAt
      ? `上次同步 ${formatDate(config.lastSyncAt)}`
      : "尚未同步";
  const nextText = config.nextSyncAt ? `下次 ${formatDate(config.nextSyncAt)}` : "";
  statusEl.textContent = [tokenText, syncText, nextText, config.syncError].filter(Boolean).join(" · ");
  syncNow.disabled = config.syncStatus === "syncing";
}

function releaseCard(release) {
  const publishedAt = release.publishedAt || release.createdAt;
  return `
    <article class="release-card">
      <header>
        <img class="avatar" src="${escapeHtml(release.repoOwnerAvatarUrl)}" alt="">
        <div>
          <p class="repo-name"><a href="${escapeHtml(release.repoHtmlUrl)}" target="_blank" rel="noreferrer">${escapeHtml(release.repoFullName)}</a></p>
          <h3 class="release-title"><a href="${escapeHtml(release.htmlUrl)}" target="_blank" rel="noreferrer">${escapeHtml(release.name)}</a></h3>
        </div>
        <time class="release-date" datetime="${escapeHtml(publishedAt)}">${formatDate(publishedAt)}</time>
      </header>
      <p class="release-body">${escapeHtml(shortBody(release.body))}</p>
      <div class="meta-row">
        <span class="pill">${escapeHtml(release.tagName)}</span>
        ${release.repoLanguage ? `<span class="pill">${escapeHtml(release.repoLanguage)}</span>` : ""}
        <span class="pill">★ ${Number(release.repoStars || 0).toLocaleString()}</span>
        ${release.prerelease ? '<span class="pill warning">Pre-release</span>' : ""}
      </div>
    </article>
  `;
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

async function loadConfig() {
  renderConfig(await api("/api/config"));
}

async function loadReleases(reset = false) {
  if (loading || (!hasMore && !reset)) return;
  loading = true;
  sentinel.textContent = "加载中...";
  if (reset) {
    page = 1;
    hasMore = true;
    releaseList.innerHTML = "";
  }

  try {
    const result = await api(`/api/releases?page=${page}&pageSize=${pageSize}`);
    if (reset && result.total === 0) {
      releaseList.innerHTML = '<div class="empty">暂无 release。配置 token 后点击同步，或等待定时任务执行。</div>';
    }
    releaseList.insertAdjacentHTML("beforeend", result.items.map(releaseCard).join(""));
    hasMore = result.hasMore;
    page += 1;
    sentinel.textContent = hasMore ? "继续向下滚动加载更多" : "已经到底了";
  } catch (error) {
    sentinel.textContent = error.message;
  } finally {
    loading = false;
  }
}

syncNow.addEventListener("click", async () => {
  syncNow.disabled = true;
  await api("/api/sync", { method: "POST", body: JSON.stringify({ force: true }) });
  await loadConfig();
  const poll = setInterval(async () => {
    await loadConfig();
    if (config.syncStatus !== "syncing") {
      clearInterval(poll);
      await loadReleases(true);
    }
  }, 1800);
});

openSettings.addEventListener("click", () => {
  sessionStorage.setItem("gitfeedEnteredSettings", "1");
  window.location.assign("/settings.html");
});

function updateBackToTop() {
  backToTop.classList.toggle("show", window.scrollY > 420);
}

function scrollToTopFast() {
  const start = window.scrollY;
  const duration = Math.min(520, Math.max(220, start * 0.18));
  const startedAt = performance.now();

  function step(now) {
    const progress = Math.min(1, (now - startedAt) / duration);
    const eased = 1 - Math.pow(1 - progress, 3);
    window.scrollTo(0, Math.round(start * (1 - eased)));
    if (progress < 1) {
      requestAnimationFrame(step);
    }
  }

  requestAnimationFrame(step);
}

backToTop.addEventListener("click", scrollToTopFast);
window.addEventListener("scroll", updateBackToTop, { passive: true });

const observer = new IntersectionObserver(entries => {
  if (entries.some(entry => entry.isIntersecting)) {
    loadReleases();
  }
}, { rootMargin: "400px" });

observer.observe(sentinel);

await loadConfig();
await loadReleases(true);
updateBackToTop();
