# GitFeed

本地运行的 GitHub release 聚合应用。配置 GitHub token 后，应用会定时调用 `GET /user/starred` 获取你 star 的仓库，再获取这些仓库的最新 release，并在首页按 release 更新时间倒序展示。滚动到底部会自动加载下一页。

## 运行

```bash
python3 server.py
```

打开 http://localhost:3000。

## Docker

```bash
docker compose up -d --build
```

打开 http://localhost:3000。

运行时配置和缓存保存在 Docker volume `gitfeed-data` 中。

Docker 默认时区设置为 `Asia/Tokyo`。如果部署在其他时区，请修改 `docker-compose.yml` 中的 `TZ`。

## 设置

首页右上角的设置图标会进入独立设置页。

- `GitHub Token`：需要具备读取当前用户 starred 仓库的权限。
- `查询频率（分钟）`：1 到 1440 分钟，保存后立即生效。
- `每批仓库数`：每个批次处理多少个 starred 仓库，默认 25。
- `批次间隔（秒）`：两个批次之间等待多久，默认 10 秒。
- `每批并发数`：单个批次内部同时请求多少个 release，默认 8。
- `低活跃阈值（天）`：仓库超过这个天数没有 push 时视为低活跃，默认 365。设为 0 可关闭低活跃跳过策略。
- `低活跃复查间隔（小时）`：低活跃仓库多久重新检查一次 latest release，默认 24。设为 0 可关闭低活跃跳过策略。
- `启用获取时间段`：开启后定时同步只有在设置的开始/结束时间之间才会请求 GitHub API；时间以运行服务的本地时间为准，支持跨天时间段。
- `包含 Pre-release`：开启后会通过 release 列表接口获取最新非 draft release，包含 pre-release；关闭时只获取 GitHub latest release。
- `立即同步`：右上角刷新按钮会触发一次后台同步，并允许绕过获取时间段限制。

配置和缓存数据保存在本地 `data/state.json`，token 不会返回给前端，只会显示是否已配置。

同步 release 时会缓存每个仓库的 `ETag` / `Last-Modified` 和上次 release 结果。后续同步会带条件请求，GitHub 返回 `304 Not Modified` 时直接复用本地缓存。
