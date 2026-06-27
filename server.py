from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PUBLIC_DIR = ROOT / "public"
DATA_DIR = ROOT / "data"
STATE_FILE = DATA_DIR / "state.json"
PORT = int(os.environ.get("PORT", "3000"))

DEFAULT_STATE = {
    "config": {
        "token": "",
        "intervalMinutes": 60,
        "batchSize": 25,
        "batchDelaySeconds": 10,
        "batchConcurrency": 8,
        "inactiveRepoDays": 365,
        "inactiveCheckIntervalHours": 24,
        "fetchWindowEnabled": False,
        "fetchWindowStart": "09:00",
        "fetchWindowEnd": "23:00",
        "includePrereleases": False,
    },
    "starredRepos": [],
    "releases": [],
    "releaseCache": {},
    "lastSyncAt": None,
    "nextSyncAt": None,
    "syncProgress": None,
    "syncStatus": "idle",
    "syncError": None,
}

state = json.loads(json.dumps(DEFAULT_STATE))
state_lock = threading.RLock()
sync_timer: threading.Timer | None = None
syncing = False


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_hhmm(value: str | None) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        hour_text, minute_text = value.split(":", 1)
        hour = int(hour_text)
        minute = int(minute_text)
    except ValueError:
        return None
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        return None
    return hour * 60 + minute


def local_now() -> datetime:
    return datetime.now().astimezone()


def load_state() -> None:
    global state
    DATA_DIR.mkdir(exist_ok=True)
    if STATE_FILE.exists():
        with STATE_FILE.open("r", encoding="utf-8") as file:
            loaded = json.load(file)
        state = {
            **json.loads(json.dumps(DEFAULT_STATE)),
            **loaded,
            "config": {**DEFAULT_STATE["config"], **loaded.get("config", {})},
        }
    else:
        save_state()


def save_state() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with STATE_FILE.open("w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)


def public_config() -> dict:
    return {
        "tokenConfigured": bool(state["config"].get("token")),
        "intervalMinutes": state["config"].get("intervalMinutes", 60),
        "batchSize": state["config"].get("batchSize", 25),
        "batchDelaySeconds": state["config"].get("batchDelaySeconds", 10),
        "batchConcurrency": state["config"].get("batchConcurrency", 8),
        "inactiveRepoDays": state["config"].get("inactiveRepoDays", 365),
        "inactiveCheckIntervalHours": state["config"].get("inactiveCheckIntervalHours", 24),
        "fetchWindowEnabled": bool(state["config"].get("fetchWindowEnabled", False)),
        "fetchWindowStart": state["config"].get("fetchWindowStart", "09:00"),
        "fetchWindowEnd": state["config"].get("fetchWindowEnd", "23:00"),
        "includePrereleases": bool(state["config"].get("includePrereleases", False)),
        "lastSyncAt": state.get("lastSyncAt"),
        "nextSyncAt": state.get("nextSyncAt"),
        "syncProgress": state.get("syncProgress"),
        "syncStatus": state.get("syncStatus"),
        "syncError": state.get("syncError"),
        "starredCount": len(state.get("starredRepos", [])),
        "releaseCount": len(state.get("releases", [])),
        "releaseCacheCount": len(state.get("releaseCache", {})),
    }


def github_headers(extra: dict | None = None) -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {state['config']['token']}",
        "User-Agent": "gitfeed-local-app",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if extra:
        headers.update({key: value for key, value in extra.items() if value})
    return headers


def parse_link_header(header: str | None) -> dict:
    links = {}
    if not header:
        return links
    for part in header.split(","):
        pieces = part.strip().split(";")
        if len(pieces) < 2:
            continue
        url = pieces[0].strip()[1:-1]
        rel = pieces[1].strip().removeprefix('rel="').removesuffix('"')
        links[rel] = url
    return links


def fetch_github_json(url: str) -> tuple[object, dict]:
    request = urllib.request.Request(url, headers=github_headers())
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read().decode("utf-8")
            return json.loads(body), parse_link_header(response.headers.get("Link"))
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub {error.code}: {body[:240]}") from error


def fetch_all_starred_repos() -> list[dict]:
    repos = []
    url: str | None = "https://api.github.com/user/starred?per_page=100"
    while url:
        data, links = fetch_github_json(url)
        repos.extend(
            {
                "id": repo["id"],
                "name": repo["name"],
                "fullName": repo["full_name"],
                "description": repo.get("description"),
                "htmlUrl": repo["html_url"],
                "ownerAvatarUrl": repo.get("owner", {}).get("avatar_url", ""),
                "language": repo.get("language"),
                "stargazersCount": repo.get("stargazers_count", 0),
                "pushedAt": repo.get("pushed_at"),
            }
            for repo in data
        )
        url = links.get("next")
    return repos


def release_from_github(repo: dict, release: dict) -> dict:
    return {
        "id": f"{repo['id']}:{release['id']}",
        "releaseId": release["id"],
        "repoId": repo["id"],
        "repoFullName": repo["fullName"],
        "repoDescription": repo.get("description"),
        "repoHtmlUrl": repo["htmlUrl"],
        "repoOwnerAvatarUrl": repo.get("ownerAvatarUrl", ""),
        "repoLanguage": repo.get("language"),
        "repoStars": repo.get("stargazersCount", 0),
        "name": release.get("name") or release.get("tag_name"),
        "tagName": release.get("tag_name"),
        "body": release.get("body") or "",
        "htmlUrl": release.get("html_url"),
        "prerelease": release.get("prerelease", False),
        "draft": release.get("draft", False),
        "publishedAt": release.get("published_at"),
        "createdAt": release.get("created_at"),
        "fetchedAt": utc_now_iso(),
    }


def refresh_release_repo_metadata(repo: dict, release: dict | None) -> dict | None:
    if not release:
        return None
    return {
        **release,
        "repoDescription": repo.get("description"),
        "repoHtmlUrl": repo["htmlUrl"],
        "repoOwnerAvatarUrl": repo.get("ownerAvatarUrl", ""),
        "repoLanguage": repo.get("language"),
        "repoStars": repo.get("stargazersCount", 0),
    }


def cache_headers(headers) -> dict:
    return {
        "etag": headers.get("ETag"),
        "lastModified": headers.get("Last-Modified"),
    }


def build_release_cache(repo: dict, release: dict | None, headers, status: int, cache_hit: bool = False) -> dict:
    validators = cache_headers(headers)
    return {
        **validators,
        "repoFullName": repo["fullName"],
        "checkedAt": utc_now_iso(),
        "status": status,
        "hasRelease": release is not None,
        "release": release,
        "cacheHit": cache_hit,
    }


def release_cache_key(repo: dict, include_prereleases: bool) -> str:
    suffix = "with-prerelease" if include_prereleases else "stable"
    return f"{repo['fullName']}#{suffix}"


def latest_release_url(repo: dict, include_prereleases: bool) -> str:
    if include_prereleases:
        return f"https://api.github.com/repos/{repo['fullName']}/releases?per_page=10"
    return f"https://api.github.com/repos/{repo['fullName']}/releases/latest"


def normalize_release_response(repo: dict, payload, include_prereleases: bool) -> dict | None:
    if include_prereleases:
        for release in payload:
            if not release.get("draft", False):
                return release_from_github(repo, release)
        return None
    return release_from_github(repo, payload)


def newer_release(left: dict | None, right: dict | None) -> dict | None:
    if not left:
        return right
    if not right:
        return left
    return left if sort_release_key(left) >= sort_release_key(right) else right


def fetch_release_payload(url: str, etag: str | None = None, last_modified: str | None = None) -> dict:
    conditional_headers = {
        "If-None-Match": etag,
        "If-Modified-Since": last_modified,
    }
    request = urllib.request.Request(url, headers=github_headers(conditional_headers))
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return {
                "status": response.status,
                "payload": json.loads(response.read().decode("utf-8")),
                "headers": response.headers,
                "cacheHit": False,
            }
    except urllib.error.HTTPError as error:
        if error.code == HTTPStatus.NOT_MODIFIED:
            return {
                "status": error.code,
                "payload": None,
                "headers": error.headers,
                "cacheHit": True,
            }
        if error.code == HTTPStatus.NOT_FOUND:
            return {
                "status": error.code,
                "payload": None,
                "headers": error.headers,
                "cacheHit": False,
            }
        body = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub {error.code}: {body[:160]}") from error


def fetch_release_including_prereleases(repo: dict, cached: dict | None = None) -> dict:
    cached = cached or {}
    list_result = fetch_release_payload(
        latest_release_url(repo, True),
        cached.get("listEtag") or cached.get("etag"),
        cached.get("listLastModified") or cached.get("lastModified"),
    )
    latest_result = fetch_release_payload(
        latest_release_url(repo, False),
        cached.get("latestEtag"),
        cached.get("latestLastModified"),
    )

    list_release = refresh_release_repo_metadata(repo, cached.get("listRelease") or cached.get("release"))
    latest_release = refresh_release_repo_metadata(repo, cached.get("latestRelease"))
    if list_result["status"] == HTTPStatus.OK:
        list_release = normalize_release_response(repo, list_result["payload"], True)
    if latest_result["status"] == HTTPStatus.OK:
        latest_release = normalize_release_response(repo, latest_result["payload"], False)
    if latest_result["status"] == HTTPStatus.NOT_FOUND:
        latest_release = None

    release = newer_release(list_release, latest_release)
    list_headers = cache_headers(list_result["headers"])
    latest_headers = cache_headers(latest_result["headers"])
    cache = {
        "repoFullName": repo["fullName"],
        "checkedAt": utc_now_iso(),
        "status": max(int(list_result["status"]), int(latest_result["status"])),
        "hasRelease": release is not None,
        "release": release,
        "listRelease": list_release,
        "latestRelease": latest_release,
        "listEtag": list_headers["etag"] or cached.get("listEtag") or cached.get("etag"),
        "listLastModified": list_headers["lastModified"] or cached.get("listLastModified") or cached.get("lastModified"),
        "latestEtag": latest_headers["etag"] or cached.get("latestEtag"),
        "latestLastModified": latest_headers["lastModified"] or cached.get("latestLastModified"),
        "cacheHit": bool(list_result["cacheHit"] and latest_result["cacheHit"]),
    }
    return {
        "release": release,
        "cache": cache,
        "cacheHit": cache["cacheHit"],
    }


def fetch_latest_release(repo: dict, cached: dict | None = None, include_prereleases: bool = False) -> dict:
    if include_prereleases:
        return fetch_release_including_prereleases(repo, cached)

    url = latest_release_url(repo, include_prereleases)
    conditional_headers = {}
    if cached:
        conditional_headers["If-None-Match"] = cached.get("etag")
        conditional_headers["If-Modified-Since"] = cached.get("lastModified")
    request = urllib.request.Request(url, headers=github_headers(conditional_headers))
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
            normalized = normalize_release_response(repo, payload, include_prereleases)
            return {
                "release": normalized,
                "cache": build_release_cache(repo, normalized, response.headers, response.status),
                "cacheHit": False,
            }
    except urllib.error.HTTPError as error:
        if error.code == HTTPStatus.NOT_MODIFIED and cached:
            cached_release = refresh_release_repo_metadata(repo, cached.get("release"))
            return {
                "release": cached_release,
                "cache": {
                    **cached,
                    "release": cached_release,
                    "checkedAt": utc_now_iso(),
                    "cacheHit": True,
                },
                "cacheHit": True,
            }
        if error.code == HTTPStatus.NOT_FOUND:
            return {
                "release": None,
                "cache": build_release_cache(repo, None, error.headers, error.code),
                "cacheHit": False,
            }
        body = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{repo['fullName']}: GitHub {error.code}: {body[:160]}") from error


def sort_release_key(release: dict) -> str:
    return release.get("publishedAt") or release.get("createdAt") or ""


def should_skip_inactive_repo(repo: dict, cached: dict | None, inactive_days: int, inactive_hours: int) -> bool:
    if inactive_days <= 0 or inactive_hours <= 0 or not cached:
        return False

    pushed_at = parse_iso_datetime(repo.get("pushedAt"))
    checked_at = parse_iso_datetime(cached.get("checkedAt"))
    if not pushed_at or not checked_at:
        return False

    now = datetime.now(timezone.utc)
    inactive_seconds = inactive_days * 24 * 60 * 60
    check_interval_seconds = inactive_hours * 60 * 60
    return (now - pushed_at).total_seconds() >= inactive_seconds and (now - checked_at).total_seconds() < check_interval_seconds


def is_fetch_window_enabled() -> bool:
    return bool(state["config"].get("fetchWindowEnabled", False))


def is_in_fetch_window(moment: datetime | None = None) -> bool:
    if not is_fetch_window_enabled():
        return True

    start = parse_hhmm(state["config"].get("fetchWindowStart"))
    end = parse_hhmm(state["config"].get("fetchWindowEnd"))
    if start is None or end is None or start == end:
        return True

    now = moment or local_now()
    current = now.hour * 60 + now.minute
    if start < end:
        return start <= current < end
    return current >= start or current < end


def next_fetch_window_start(moment: datetime | None = None) -> datetime:
    now = moment or local_now()
    if is_in_fetch_window(now):
        return now

    start = parse_hhmm(state["config"].get("fetchWindowStart"))
    end = parse_hhmm(state["config"].get("fetchWindowEnd"))
    if start is None or end is None:
        return now

    start_hour, start_minute = divmod(start, 60)
    current = now.hour * 60 + now.minute
    if start < end and current < start:
        return now.replace(hour=start_hour, minute=start_minute, second=0, microsecond=0)
    if start > end and end <= current < start:
        return now.replace(hour=start_hour, minute=start_minute, second=0, microsecond=0)
    return (now + timedelta(days=1)).replace(hour=start_hour, minute=start_minute, second=0, microsecond=0)


def batched(items: list[dict], size: int) -> list[list[dict]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def merge_releases(existing: list[dict], new_releases: list[dict]) -> list[dict]:
    by_id = {release["id"]: release for release in existing}
    by_id.update({release["id"]: release for release in new_releases})
    releases = list(by_id.values())
    releases.sort(key=sort_release_key, reverse=True)
    return releases


def schedule_next_sync() -> None:
    global sync_timer
    if sync_timer:
        sync_timer.cancel()
    interval = max(1, int(state["config"].get("intervalMinutes") or 60))
    now = local_now()
    if is_fetch_window_enabled() and not is_in_fetch_window(now):
        target = next_fetch_window_start(now)
    else:
        target = now + timedelta(minutes=interval)
        if is_fetch_window_enabled() and not is_in_fetch_window(target):
            target = next_fetch_window_start(target)

    delay = max(1, (target - now).total_seconds())
    state["nextSyncAt"] = target.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    sync_timer = threading.Timer(delay, sync_github)
    sync_timer.daemon = True
    sync_timer.start()


def sync_github(force: bool = False) -> None:
    global syncing
    with state_lock:
        if syncing:
            return
        if not state["config"].get("token"):
            state["syncStatus"] = "idle"
            state["syncError"] = "请先配置 GitHub token"
            save_state()
            return
        if not force and not is_in_fetch_window():
            state["syncStatus"] = "idle"
            state["syncProgress"] = None
            state["syncError"] = "当前不在允许获取 release 的时间段内"
            schedule_next_sync()
            save_state()
            return
        syncing = True
        state["syncStatus"] = "syncing"
        state["syncProgress"] = {
            "total": 0,
            "processed": 0,
            "batch": 0,
            "batches": 0,
            "phase": "fetching_starred",
        }
        state["syncError"] = None
        save_state()

    try:
        starred_repos = fetch_all_starred_repos()
        batch_size = max(1, int(state["config"].get("batchSize") or 25))
        batch_delay = max(0, int(state["config"].get("batchDelaySeconds") or 0))
        batch_concurrency = max(1, min(batch_size, int(state["config"].get("batchConcurrency") or 8)))
        inactive_days = max(0, int(state["config"].get("inactiveRepoDays") or 0))
        inactive_hours = max(0, int(state["config"].get("inactiveCheckIntervalHours") or 0))
        include_prereleases = bool(state["config"].get("includePrereleases", False))
        repo_batches = batched(starred_repos, batch_size)
        all_releases = []
        release_errors = []
        release_cache_updates = {}
        cache_hits = 0
        inactive_skips = 0

        with state_lock:
            state["starredRepos"] = starred_repos
            release_cache_snapshot = dict(state.get("releaseCache", {}))
            state["syncProgress"] = {
                "total": len(starred_repos),
                "processed": 0,
                "batch": 0,
                "batches": len(repo_batches),
                "phase": "fetching_releases",
                "cacheHits": cache_hits,
                "inactiveSkips": inactive_skips,
            }
            save_state()

        for batch_index, repo_batch in enumerate(repo_batches, start=1):
            batch_releases = []
            repos_to_fetch = []
            for repo in repo_batch:
                cache_key = release_cache_key(repo, include_prereleases)
                cached = release_cache_snapshot.get(cache_key)
                if should_skip_inactive_repo(repo, cached, inactive_days, inactive_hours):
                    inactive_skips += 1
                    cached_release = refresh_release_repo_metadata(repo, cached.get("release"))
                    if cached_release:
                        batch_releases.append(cached_release)
                else:
                    repos_to_fetch.append(repo)

            with state_lock:
                state["syncProgress"] = {
                    "total": len(starred_repos),
                    "processed": min((batch_index - 1) * batch_size, len(starred_repos)),
                    "batch": batch_index,
                    "batches": len(repo_batches),
                    "phase": "fetching_releases",
                    "cacheHits": cache_hits,
                    "inactiveSkips": inactive_skips,
                }
                save_state()

            if repos_to_fetch:
                with ThreadPoolExecutor(max_workers=min(batch_concurrency, len(repos_to_fetch))) as executor:
                    futures = {
                        executor.submit(
                            fetch_latest_release,
                            repo,
                            release_cache_snapshot.get(release_cache_key(repo, include_prereleases)),
                            include_prereleases,
                        ): repo
                        for repo in repos_to_fetch
                    }
                    for future in as_completed(futures):
                        repo = futures[future]
                        cache_key = release_cache_key(repo, include_prereleases)
                        try:
                            result = future.result()
                            release_cache_updates[cache_key] = result["cache"]
                            if result.get("cacheHit"):
                                cache_hits += 1
                            release = result["release"]
                            if release:
                                batch_releases.append(release)
                        except Exception as error:
                            release_errors.append(str(error))
                            cached_release = refresh_release_repo_metadata(
                                repo,
                                release_cache_snapshot.get(cache_key, {}).get("release"),
                            )
                            if cached_release:
                                batch_releases.append(cached_release)

            all_releases.extend(batch_releases)
            with state_lock:
                state["releases"] = merge_releases(state.get("releases", []), batch_releases)
                state["releaseCache"] = {
                    **state.get("releaseCache", {}),
                    **release_cache_updates,
                }
                state["syncProgress"] = {
                    "total": len(starred_repos),
                    "processed": min(batch_index * batch_size, len(starred_repos)),
                    "batch": batch_index,
                    "batches": len(repo_batches),
                    "phase": "waiting" if batch_index < len(repo_batches) else "finishing",
                    "cacheHits": cache_hits,
                    "inactiveSkips": inactive_skips,
                }
                save_state()

            if batch_index < len(repo_batches) and batch_delay:
                time.sleep(batch_delay)

        all_releases.sort(key=sort_release_key, reverse=True)
        with state_lock:
            starred_names = {repo["fullName"] for repo in starred_repos}
            state["releases"] = all_releases
            state["releaseCache"] = {
                repo_name: cache
                for repo_name, cache in state.get("releaseCache", {}).items()
                if repo_name.split("#", 1)[0] in starred_names
            }
            state["lastSyncAt"] = utc_now_iso()
            state["syncStatus"] = "idle"
            state["syncProgress"] = None
            state["syncError"] = (
                "部分仓库 release 获取失败：" + "；".join(release_errors[:3])
                if release_errors
                else None
            )
    except Exception as error:
        with state_lock:
            state["syncStatus"] = "error"
            state["syncProgress"] = None
            state["syncError"] = str(error)
    finally:
        with state_lock:
            syncing = False
            schedule_next_sync()
            save_state()


class GitFeedHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(PUBLIC_DIR), **kwargs)

    def send_json(self, status: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length > 1024 * 1024:
            raise ValueError("Request body is too large")
        body = self.rfile.read(length).decode("utf-8") if length else "{}"
        return json.loads(body or "{}")

    def do_GET(self) -> None:
        if self.path.startswith("/api/config"):
            with state_lock:
                self.send_json(HTTPStatus.OK, public_config())
            return

        if self.path.startswith("/api/releases"):
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            page = max(1, int(params.get("page", ["1"])[0]))
            page_size = min(50, max(5, int(params.get("pageSize", ["12"])[0])))
            start = (page - 1) * page_size
            with state_lock:
                releases = state.get("releases", [])
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "items": releases[start : start + page_size],
                        "page": page,
                        "pageSize": page_size,
                        "total": len(releases),
                        "hasMore": start + page_size < len(releases),
                    },
                )
            return

        super().do_GET()

    def do_PUT(self) -> None:
        if not self.path.startswith("/api/config"):
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return

        try:
            payload = self.read_json()
            interval = max(1, min(1440, int(payload.get("intervalMinutes") or 60)))
            batch_size = max(1, min(100, int(payload.get("batchSize") or 25)))
            batch_delay = max(0, min(3600, int(payload.get("batchDelaySeconds") or 10)))
            batch_concurrency = max(1, min(batch_size, int(payload.get("batchConcurrency") or 8)))
            inactive_days = max(0, min(3650, int(payload.get("inactiveRepoDays") or 365)))
            inactive_hours = max(0, min(8760, int(payload.get("inactiveCheckIntervalHours") or 24)))
            fetch_window_enabled = bool(payload.get("fetchWindowEnabled", False))
            fetch_window_start = str(payload.get("fetchWindowStart") or "09:00")
            fetch_window_end = str(payload.get("fetchWindowEnd") or "23:00")
            if parse_hhmm(fetch_window_start) is None or parse_hhmm(fetch_window_end) is None:
                raise ValueError("获取时间段格式无效")
            include_prereleases = bool(payload.get("includePrereleases", False))
            with state_lock:
                state["config"]["intervalMinutes"] = interval
                state["config"]["batchSize"] = batch_size
                state["config"]["batchDelaySeconds"] = batch_delay
                state["config"]["batchConcurrency"] = batch_concurrency
                state["config"]["inactiveRepoDays"] = inactive_days
                state["config"]["inactiveCheckIntervalHours"] = inactive_hours
                state["config"]["fetchWindowEnabled"] = fetch_window_enabled
                state["config"]["fetchWindowStart"] = fetch_window_start
                state["config"]["fetchWindowEnd"] = fetch_window_end
                state["config"]["includePrereleases"] = include_prereleases
                token = payload.get("token")
                if isinstance(token, str) and token.strip():
                    state["config"]["token"] = token.strip()
                state["syncError"] = None
                schedule_next_sync()
                save_state()
                self.send_json(HTTPStatus.OK, public_config())
        except Exception as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})

    def do_POST(self) -> None:
        if not self.path.startswith("/api/sync"):
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return

        try:
            payload = self.read_json()
        except Exception:
            payload = {}
        threading.Thread(target=sync_github, kwargs={"force": bool(payload.get("force", False))}, daemon=True).start()
        with state_lock:
            self.send_json(HTTPStatus.ACCEPTED, {"ok": True, "config": public_config()})


if __name__ == "__main__":
    load_state()
    with state_lock:
        schedule_next_sync()
        save_state()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), GitFeedHandler)
    print(f"GitFeed is running at http://localhost:{PORT}")
    server.serve_forever()
