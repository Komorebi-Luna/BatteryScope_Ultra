# SPDX-License-Identifier: GPL-3.0-only
"""GitHub release update checking, verified staging and in-place update handoff."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

REPO = "Komorebi-Luna/BatteryScope_Ultra"
API_ROOT = "https://api.github.com"
RELEASES_URL = f"{API_ROOT}/repos/{REPO}/releases"
LATEST_URL = f"{RELEASES_URL}/latest"
APP_EXE_NAME = "BatteryScope_Ultra.exe"
HELPER_NAME = "BatteryScopeUpdater.exe"
MANIFEST_URLS = (
    "https://raw.githubusercontent.com/Komorebi-Luna/BatteryScope_Ultra/main/update.json",
    "https://gh-proxy.com/https://raw.githubusercontent.com/Komorebi-Luna/BatteryScope_Ultra/main/update.json",
)
MIRROR_PREFIXES = (
    "https://gh-proxy.com/",
    "https://ghproxy.net/",
)
MAX_DOWNLOAD = 600 * 1024 * 1024
MAX_EXTRACT = 900 * 1024 * 1024
_VERSION_RE = re.compile(r"[vV]?(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?")
_CHANGELOG_RE = re.compile(r"^CHANGELOG-V(\d+\.\d+\.\d+(?:\.\d+)?)\.md$", re.I)
_SUM_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")


class UpdateError(RuntimeError):
    """User-readable update failure."""


class UpdateCancelled(UpdateError):
    """The user cancelled a download or staging step."""


def parse_version(value) -> tuple[int, int, int, int] | None:
    if isinstance(value, (tuple, list)) and len(value) >= 2:
        try:
            nums = [int(x) for x in value]
        except (TypeError, ValueError):
            return None
        while len(nums) < 4:
            nums.append(0)
        return tuple(nums[:4])  # type: ignore[return-value]
    if value is None:
        return None
    m = _VERSION_RE.fullmatch(str(value).strip())
    if not m:
        return None
    major, minor, patch, build = m.groups()
    return int(major), int(minor), int(patch), int(build or 0)


def format_version(value) -> str:
    parts = parse_version(value)
    if parts is None:
        return ""
    if parts[3]:
        return f"{parts[0]}.{parts[1]}.{parts[2]}.{parts[3]}"
    return f"{parts[0]}.{parts[1]}.{parts[2]}"


def is_newer(candidate, current) -> bool:
    c, cur = parse_version(candidate), parse_version(current)
    if c is None or cur is None:
        return False
    return c > cur


def app_state_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if local:
        return Path(local) / "BatteryScope Ultra"
    return Path.home() / ".batteryscope-ultra"


def _state_file(name: str) -> Path:
    return app_state_dir() / name


def _read_json(path: Path, default):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_state() -> dict:
    data = _read_json(_state_file("update_state.json"), {})
    state = {
        "auto_check": True,
        "skipped_version": "",
        "last_run_version": "",
        "last_check_at": "",
    }
    if isinstance(data, dict):
        state.update(data)
    state["auto_check"] = bool(state.get("auto_check", True))
    return state


def save_state(patch: dict) -> dict:
    state = load_state()
    if isinstance(patch, dict):
        state.update(patch)
    try:
        _write_json(_state_file("update_state.json"), state)
    except OSError:
        pass
    return state


def pending_file() -> Path:
    return _state_file("pending_update.json")


def write_pending_update(from_version: str, to_version: str) -> None:
    _write_json(pending_file(), {
        "from_version": str(from_version),
        "to_version": str(to_version),
        "created_at": datetime.now().isoformat(timespec="seconds"),
    })


def read_pending_update() -> dict:
    data = _read_json(pending_file(), {})
    return data if isinstance(data, dict) else {}


def clear_pending_update() -> None:
    try:
        pending_file().unlink()
    except OSError:
        pass


def mark_version_seen(version: str) -> None:
    save_state({"last_run_version": format_version(version) or str(version)})
    clear_pending_update()


def _request_headers() -> dict:
    return {
        "User-Agent": f"BatteryScope-Ultra/{load_state().get('last_run_version') or 'app'}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _get_json(url: str, timeout: float = 8.0):
    req = urllib.request.Request(url, headers=_request_headers())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2_000_000)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise UpdateError("GitHub 接口访问受限或已限流，请稍后再试") from exc
        if exc.code == 404:
            raise UpdateError("未找到 GitHub 发布信息") from exc
        raise UpdateError(f"GitHub 返回 HTTP {exc.code}") from exc
    except Exception as exc:
        raise UpdateError("无法连接 GitHub，请检查网络") from exc
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise UpdateError("GitHub 返回内容无法解析") from exc


def _get_text(url: str, timeout: float = 8.0, limit: int = 2_000_000) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _request_headers()["User-Agent"]})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(limit + 1)
    except Exception as exc:
        raise UpdateError("无法下载更新说明") from exc
    if len(raw) > limit:
        raise UpdateError("更新说明过大")
    return raw.decode("utf-8-sig", errors="replace")


def normalize_release(release: dict) -> dict:
    if not isinstance(release, dict):
        raise UpdateError("发布信息格式异常")
    tag = str(release.get("tag_name") or "").strip()
    parts = parse_version(tag)
    if parts is None:
        raise UpdateError("发布标签版本号无法识别")
    version = format_version(parts)
    assets = {}
    for item in release.get("assets") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        url = str(item.get("browser_download_url") or "")
        if not name or not url:
            continue
        assets[name] = {
            "name": name,
            "size": int(item.get("size") or 0),
            "url": url,
            "id": item.get("id"),
        }
    zip_name = f"BatteryScope_Ultra_V{version}_Windows_x64.zip"
    changelog_name = f"CHANGELOG-V{version}.md"
    return {
        "version": version,
        "tag": tag,
        "name": str(release.get("name") or f"BatteryScope Ultra V{version}"),
        "body": str(release.get("body") or "").strip(),
        "html_url": str(release.get("html_url") or ""),
        "published_at": str(release.get("published_at") or ""),
        "draft": bool(release.get("draft")),
        "prerelease": bool(release.get("prerelease")),
        "assets": assets,
        "zip_name": zip_name,
        "changelog_name": changelog_name,
        "zip_asset": assets.get(zip_name),
        "sums_asset": assets.get("SHA256SUMS.txt"),
        "changelog_asset": assets.get(changelog_name),
    }


def release_changelog(release: dict, *, timeout: float = 8.0, use_asset: bool = True) -> str:
    """Return the complete changelog for a release; never fall back to an empty summary."""
    if use_asset and release.get("changelog_asset"):
        try:
            text = _get_text(release["changelog_asset"]["url"], timeout=timeout).strip()
            if text:
                return text
        except UpdateError:
            pass
    body = str(release.get("body") or "").strip()
    if body:
        return body
    raise UpdateError(f"V{release.get('version', '?')} 缺少完整更新日志")


def _check_github_api(current_version: str, *, timeout: float = 8.0) -> dict:
    latest_raw = _get_json(LATEST_URL, timeout=timeout)
    latest = normalize_release(latest_raw)
    if not is_newer(latest["version"], current_version):
        return {"latest": latest, "target": None, "releases": [], "notes": []}
    releases = []
    seen = set()
    try:
        raw_list = _get_json(f"{RELEASES_URL}?per_page=40", timeout=timeout)
    except UpdateError:
        raw_list = [latest_raw]
    if isinstance(raw_list, list):
        cur = parse_version(current_version)
        top = parse_version(latest["version"])
        for item in raw_list:
            try:
                rel = normalize_release(item)
            except UpdateError:
                continue
            ver = parse_version(rel["version"])
            if rel["draft"] or rel["prerelease"] or ver is None or cur is None or top is None:
                continue
            if cur < ver <= top and rel["version"] not in seen:
                releases.append(rel)
                seen.add(rel["version"])
    if latest["version"] not in seen:
        releases.append(latest)
    releases.sort(key=lambda r: parse_version(r["version"]) or (0, 0, 0, 0))
    notes = []
    for rel in sorted(releases, key=lambda r: parse_version(r["version"]) or (0, 0, 0, 0), reverse=True):
        # Newest release first; prefer the per-version CHANGELOG asset, body as fallback.
        text = ""
        if rel.get("changelog_asset"):
            try:
                text = _get_text(rel["changelog_asset"]["url"], timeout=timeout).strip()
            except UpdateError:
                text = ""
        if not text:
            text = rel["body"].strip()
        if not text:
            raise UpdateError(f"V{rel['version']} 缺少完整更新日志")
        notes.append({
            "version": rel["version"],
            "tag": rel["tag"],
            "title": rel["name"],
            "text": text,
        })
    target = dict(latest)
    target["notes"] = notes
    target["releases"] = releases
    target["package"] = select_package(target, current_version)
    return {"latest": latest, "target": target, "releases": releases, "notes": notes}


def collect_doc_changelogs(docs_dir: Path, up_to_version: str | None = None) -> list[dict]:
    docs_dir = Path(docs_dir)
    top = parse_version(up_to_version) if up_to_version else None
    found = []
    if docs_dir.is_dir():
        for path in sorted(docs_dir.glob("CHANGELOG-V*.md")):
            m = _CHANGELOG_RE.match(path.name)
            if not m:
                continue
            parts = parse_version(m.group(1))
            if parts is None or (top is not None and parts > top):
                continue
            try:
                text = path.read_text(encoding="utf-8-sig", errors="replace").strip()
            except OSError:
                continue
            if text:
                ver = format_version(parts)
                found.append({"version": ver, "tag": f"v{ver}",
                              "title": f"BatteryScope Ultra V{ver}", "text": text})
    found.sort(key=lambda r: parse_version(r["version"]) or (0, 0, 0, 0))
    return found


def local_changelogs(docs_dir: Path, from_version: str | None, to_version: str) -> list[dict]:
    to_parts = parse_version(to_version)
    from_parts = parse_version(from_version) if from_version else None
    if to_parts is None:
        return []
    all_docs = collect_doc_changelogs(docs_dir, format_version(to_parts))
    if from_parts is None:
        picked = [item for item in all_docs if parse_version(item["version"]) == to_parts]
    else:
        picked = [item for item in all_docs if from_parts < parse_version(item["version"]) <= to_parts]
    picked.sort(key=lambda r: parse_version(r["version"]) or (0, 0, 0, 0), reverse=True)
    return picked


def build_manifest(version: str, zip_path: Path, docs_dir: Path, *,
                   published_at: str | None = None, name: str | None = None,
                   deltas: list[dict] | None = None) -> dict:
    """Create the small update.json published in the repository (served by mirrors)."""
    ver_parts = parse_version(version)
    if ver_parts is None:
        raise ValueError("invalid version")
    ver = format_version(ver_parts)
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        raise ValueError("zip not found")
    zip_name = f"BatteryScope_Ultra_V{ver}_Windows_x64.zip"
    changelogs = collect_doc_changelogs(docs_dir, ver)
    if not any(item["version"] == ver for item in changelogs):
        raise ValueError(f"missing docs/CHANGELOG-V{ver}.md")
    manifest = {
        "schema": 1,
        "repo": REPO,
        "version": ver,
        "tag": f"v{ver}",
        "name": name or f"BatteryScope Ultra V{ver}",
        "published_at": published_at or datetime.now().isoformat(timespec="seconds"),
        "zip_name": zip_name,
        "zip_size": zip_path.stat().st_size,
        "zip_sha256": sha256_file(zip_path),
        "changelogs": changelogs,
    }
    if deltas:
        manifest["deltas"] = deltas
    return manifest


def _clean_delta(item: dict, version: str) -> dict | None:
    if not isinstance(item, dict):
        return None
    fp = parse_version(item.get("from"))
    tp = parse_version(item.get("to") or version)
    target = parse_version(version)
    if fp is None or tp is None or target is None or tp != target or fp >= tp:
        return None
    try:
        size = int(item.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    digest = str(item.get("sha256") or "").lower()
    urls = []
    for u in item.get("urls") or []:
        text = str(u or "").strip()
        if text.startswith("https://") and text not in urls:
            urls.append(text)
    if size <= 0 or not re.fullmatch(r"[0-9a-f]{64}", digest) or not urls:
        return None
    return {"from": format_version(fp), "to": format_version(tp), "size": size, "sha256": digest, "urls": urls}


def normalize_manifest(data: dict) -> dict:
    if not isinstance(data, dict):
        raise UpdateError("更新清单格式异常")
    if int(data.get("schema") or 0) != 1:
        raise UpdateError("更新清单版本不受支持")
    parts = parse_version(data.get("version"))
    if parts is None:
        raise UpdateError("更新清单版本号无法识别")
    version = format_version(parts)
    zip_name = f"BatteryScope_Ultra_V{version}_Windows_x64.zip"
    if data.get("zip_name") not in (None, zip_name):
        raise UpdateError("更新清单安装包名称不匹配")
    try:
        size = int(data.get("zip_size") or 0)
    except (TypeError, ValueError):
        size = 0
    digest = str(data.get("zip_sha256") or "").lower()
    if size <= 0 or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise UpdateError("更新清单缺少有效的安装包校验信息")
    changelogs = []
    for item in data.get("changelogs") or []:
        if not isinstance(item, dict):
            continue
        vp = parse_version(item.get("version"))
        text = str(item.get("text") or "").strip()
        if vp is None or not text:
            continue
        v = format_version(vp)
        changelogs.append({"version": v, "tag": f"v{v}", "title": str(item.get("title") or f"BatteryScope Ultra V{v}"), "text": text})
    changelogs.sort(key=lambda r: parse_version(r["version"]) or (0, 0, 0, 0))
    if not any(item["version"] == version for item in changelogs):
        raise UpdateError("更新清单缺少完整更新日志")
    tag = f"v{version}"
    deltas = []
    for item in data.get("deltas") or []:
        cleaned = _clean_delta(item, version)
        if cleaned is not None:
            deltas.append(cleaned)
    return {
        "version": version,
        "tag": tag,
        "name": str(data.get("name") or f"BatteryScope Ultra V{version}"),
        "published_at": str(data.get("published_at") or ""),
        "html_url": f"https://github.com/{REPO}/releases/tag/{tag}",
        "zip_name": zip_name,
        "zip_size": size,
        "zip_sha256": digest,
        "changelogs": changelogs,
        "deltas": deltas,
    }


def manifest_release(manifest: dict) -> dict:
    version = manifest["version"]
    tag = manifest["tag"]
    zip_name = manifest["zip_name"]
    zip_url = f"https://github.com/{REPO}/releases/download/{tag}/{zip_name}"
    asset = {"name": zip_name, "size": manifest["zip_size"], "url": zip_url, "id": None}
    return {
        "version": version,
        "tag": tag,
        "name": manifest["name"],
        "body": "",
        "html_url": manifest["html_url"],
        "published_at": manifest.get("published_at", ""),
        "draft": False,
        "prerelease": False,
        "assets": {zip_name: asset},
        "zip_name": zip_name,
        "changelog_name": f"CHANGELOG-V{version}.md",
        "zip_asset": asset,
        "sums_asset": None,
        "changelog_asset": None,
        "zip_sha256": manifest["zip_sha256"],
        "deltas": list(manifest.get("deltas") or []),
    }


def select_package(release: dict, current_version: str) -> dict:
    """Choose a matching incremental package for current_version, else the full ZIP."""
    cur = format_version(current_version) or str(current_version)
    target = str(release.get("version") or "")
    for delta in release.get("deltas") or []:
        if str(delta.get("from")) == cur and str(delta.get("to")) == target:
            return {
                "kind": "delta", "from": cur, "to": target,
                "size": int(delta.get("size") or 0),
                "sha256": str(delta.get("sha256") or "").lower(),
                "urls": list(delta.get("urls") or []),
            }
    asset = release.get("zip_asset") or (release.get("assets") or {}).get(release.get("zip_name", "")) or {}
    urls = []
    if asset.get("url"):
        urls.append(asset["url"])
    for u in release.get("download_urls") or []:
        if u not in urls:
            urls.append(u)
    return {
        "kind": "full", "from": cur, "to": target,
        "size": int(asset.get("size") or 0),
        "sha256": str(release.get("zip_sha256") or "").lower(),
        "urls": urls,
    }


def notes_from_changelogs(changelogs: list[dict], current_version: str, target_version: str) -> list[dict]:
    cur = parse_version(current_version)
    target = parse_version(target_version)
    if cur is None or target is None:
        return []
    picked = [item for item in changelogs if (parse_version(item["version"]) or (0, 0, 0, 0)) > cur
              and (parse_version(item["version"]) or (9, 9, 9, 9)) <= target]
    if not picked:
        picked = [item for item in changelogs if (parse_version(item["version"]) or (0, 0, 0, 0)) == target]
    picked.sort(key=lambda r: parse_version(r["version"]) or (0, 0, 0, 0), reverse=True)
    return [dict(item) for item in picked]


def _manifest_urls() -> list[str]:
    bucket = int(time.time() // 60)
    sep = "&" if "?" in MANIFEST_URLS[0] else "?"
    return [f"{url}{sep}t={bucket}" for url in MANIFEST_URLS]


def fetch_manifest(timeout: float = 5.0) -> dict:
    """Fetch update.json from raw/mirror routes; collect responses and pick the newest version.

    Branch CDNs may keep serving a previous manifest for a while after a new release, so the
    first successful response is not trusted blindly: highest valid version wins.
    """
    errors = []
    results = []

    def attempt(url: str):
        text = _get_text(url, timeout=min(4.0, timeout), limit=2_000_000)
        return normalize_manifest(json.loads(text))

    urls = _manifest_urls()
    pool = ThreadPoolExecutor(max_workers=len(urls))
    try:
        futures = {pool.submit(attempt, url): url for url in urls}
        try:
            for future in as_completed(futures, timeout=min(4.0, timeout) + 1.2):
                try:
                    results.append(future.result())
                except Exception as exc:
                    errors.append(f"{futures[future]}: {exc}")
                if len(results) + len(errors) >= len(futures):
                    break
        except Exception as exc:
            errors.append(str(exc))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if not results:
        raise UpdateError("无法获取更新清单（所有更新线路均不可用）")
    results.sort(key=lambda m: parse_version(m.get("version")) or (0, 0, 0, 0), reverse=True)
    return results[0]


def check_for_update(current_version: str, *, timeout: float = 8.0) -> dict:
    try:
        manifest = fetch_manifest(timeout=min(4.0, timeout))
        latest = manifest_release(manifest)
        if not is_newer(latest["version"], current_version):
            return {"latest": latest, "target": None, "releases": [], "notes": [], "source": "manifest"}
        notes = notes_from_changelogs(manifest["changelogs"], current_version, latest["version"])
        target = dict(latest, notes=notes)
        target["package"] = select_package(target, current_version)
        return {"latest": latest, "target": target, "releases": [], "notes": notes, "source": "manifest"}
    except UpdateError:
        pass
    # GitHub API fallback (used outside mainland China or if every manifest mirror is unavailable)
    result = _check_github_api(current_version, timeout=timeout)
    result["source"] = "github"
    return result


def combine_notes(notes: list[dict]) -> str:
    chunks = []
    for item in notes:
        text = str((item or {}).get("text") or "").strip()
        if text:
            chunks.append(text)
    return "\n\n---\n\n".join(chunks)


def startup_changelog(docs_dir: Path, current_version: str, *, legacy_data_exists: bool = False) -> dict | None:
    """Decide whether this is the first launch after an update and return its full changelog."""
    cur = parse_version(current_version)
    if cur is None:
        return None
    state = load_state()
    pending = read_pending_update()
    from_version = None
    reason = ""
    if pending:
        to_parts = parse_version(pending.get("to_version"))
        if to_parts == cur:
            fp = parse_version(pending.get("from_version"))
            from_version = format_version(fp) if fp and fp < cur else None
            reason = "update"
    if not reason:
        last = parse_version(state.get("last_run_version"))
        if last and last < cur:
            from_version = format_version(last)
            reason = "upgrade"
        elif not state.get("last_run_version"):
            from_version = None
            reason = "manual_upgrade" if legacy_data_exists else "first_run"
    if not reason:
        return None
    notes = local_changelogs(docs_dir, from_version, format_version(cur))
    if not notes:
        notes = [{
            "version": format_version(cur),
            "tag": f"v{format_version(cur)}",
            "title": f"BatteryScope Ultra V{format_version(cur)}",
            "text": f"# BatteryScope Ultra V{format_version(cur)} 更新日志\n\n已更新到新版本，但安装包内未找到对应更新日志文件。",
        }]
    return {
        "from_version": from_version,
        "to_version": format_version(cur),
        "reason": reason,
        "notes": notes,
        "text": combine_notes(notes),
        "pending": bool(pending),
    }


def cleanup_stale_updates() -> None:
    root = app_state_dir() / "updates"
    if not root.is_dir():
        return
    cutoff = time.time() - 2 * 86400
    try:
        for path in root.iterdir():
            try:
                if path.stat().st_mtime < cutoff:
                    if path.is_dir():
                        shutil.rmtree(path, ignore_errors=True)
                    else:
                        path.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _download_to(url: str, dest: Path, *, expected_size: int | None = None,
                 progress=None, cancel=None, timeout: float = 30.0, attempts: int = 3) -> Path:
    """Stream download with long per-read timeout and Range resume; never fails at 8s."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    base_headers = {"User-Agent": _request_headers()["User-Agent"], "Cache-Control": "no-cache"}
    target_size = int(expected_size) if expected_size else 0
    if target_size and tmp.exists() and tmp.stat().st_size > target_size:
        tmp.unlink(missing_ok=True)
    last_err = None
    for attempt in range(1, attempts + 1):
        if cancel is not None and cancel.is_set():
            raise UpdateCancelled("已取消更新")
        offset = tmp.stat().st_size if tmp.exists() else 0
        if target_size and offset == target_size:
            os.replace(tmp, dest)
            return dest
        headers = dict(base_headers)
        if offset > 0:
            headers["Range"] = f"bytes={offset}-"
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                if offset > 0 and status == 206:
                    mode = "ab"; done = offset
                    total = target_size or (offset + int(resp.headers.get("Content-Length") or 0))
                else:
                    mode = "wb"; done = 0
                    total = target_size or int(resp.headers.get("Content-Length") or 0)
                with open(tmp, mode) as out:
                    while True:
                        if cancel is not None and cancel.is_set():
                            raise UpdateCancelled("已取消更新")
                        chunk = resp.read(32 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        done += len(chunk)
                        if done > MAX_DOWNLOAD:
                            raise UpdateError("更新包超过大小限制")
                        if progress:
                            progress(done, total)
                if target_size and done != target_size:
                    raise UpdateError("下载中断，文件不完整")
                os.replace(tmp, dest)
                return dest
        except UpdateCancelled:
            raise
        except UpdateError as exc:
            last_err = exc
        except Exception as exc:
            last_err = exc
        if attempt < attempts:
            time.sleep(1.2 * attempt)
    raise UpdateError("下载更新包失败，请检查网络后重试") from last_err


def parse_checksums(text: str) -> dict[str, str]:
    checksums = {}
    for line in str(text or "").splitlines():
        m = _SUM_RE.match(line.strip())
        if m:
            checksums[m.group(2).strip()] = m.group(1).lower()
    return checksums


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_rel_path(name: str) -> str:
    rel = str(name or "").replace("\\", "/").strip("/")
    if (not rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel)
            or any(part in ("", ".", "..") for part in rel.split("/"))):
        raise UpdateError("更新包包含不安全的路径")
    return rel


def safe_extract_zip(zip_path: Path, dest: Path) -> Path:
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    total = 0
    try:
        zf = zipfile.ZipFile(zip_path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise UpdateError("更新包不是有效的 ZIP 文件") from exc
    with zf:
        if zf.testzip() is not None:
            raise UpdateError("更新包 CRC 校验失败")
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            _safe_rel_path(name)
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise UpdateError("更新包包含符号链接")
            total += int(info.file_size)
            if total > MAX_EXTRACT:
                raise UpdateError("更新包解压后超过大小限制")
            target = (root / name).resolve()
            if not target.is_relative_to(root):
                raise UpdateError("更新包路径越界")
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(info) as inp, open(target, "wb") as out:
                    shutil.copyfileobj(inp, out, 256 * 1024)
            except OSError as exc:
                raise UpdateError(f"解压更新包失败：{exc}") from exc
    return dest


def find_package_root(extracted_dir: Path) -> Path:
    extracted_dir = Path(extracted_dir)
    matches = []
    for p in extracted_dir.rglob(APP_EXE_NAME):
        if p.is_file() and (p.parent / "_internal").is_dir():
            matches.append(p.parent)
    if not matches:
        raise UpdateError("更新包中未找到主程序与 _internal 目录")
    if len(matches) > 1:
        raise UpdateError("更新包结构异常：存在多个主程序")
    return matches[0]


def _zip_relative_files(zip_path: Path) -> tuple[str, dict[str, bytes]]:
    with zipfile.ZipFile(Path(zip_path)) as zf:
        if zf.testzip() is not None:
            raise UpdateError("安装包 CRC 校验失败")
        infos = [i for i in zf.infolist() if not i.is_dir()]
        roots = {i.filename.replace("\\", "/").split("/", 1)[0] for i in infos}
        if len(roots) != 1:
            raise UpdateError("安装包顶层目录结构异常")
        root = next(iter(roots))
        files = {}
        for info in infos:
            name = info.filename.replace("\\", "/")
            if not name.startswith(root + "/"):
                raise UpdateError("安装包路径异常")
            rel = _safe_rel_path(name[len(root) + 1:])
            files[rel] = zf.read(info)
        return root, files


def build_delta_package(old_zip: Path, new_zip: Path, from_version: str, to_version: str,
                        out_zip: Path) -> dict:
    """Create an overlay update ZIP containing only changed/added files (7 MB vs 42 MB full)."""
    from_v = format_version(from_version)
    to_v = format_version(to_version)
    if not from_v or not to_v or not is_newer(to_v, from_v):
        raise UpdateError("增量包版本信息无效")
    old_root, old_files = _zip_relative_files(Path(old_zip))
    new_root, new_files = _zip_relative_files(Path(new_zip))
    if old_root != new_root:
        raise UpdateError("新旧安装包顶层目录不一致，无法生成增量包")
    removed = sorted(rel for rel in set(old_files) - set(new_files) if not rel.startswith("data/"))
    entries = []
    included: dict[str, bytes] = {}
    for rel in sorted(new_files):
        if rel.startswith("data/"):
            continue
        data = new_files[rel]
        if rel in old_files and old_files[rel] == data:
            continue
        included[rel] = data
        entries.append({"path": rel, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    if f"docs/CHANGELOG-V{to_v}.md" not in included:
        raise UpdateError("新版本缺少更新日志文件，无法生成增量包")
    delta_manifest = {
        "schema": 1,
        "from": from_v,
        "to": to_v,
        "files": entries,
        "remove": removed,
    }
    out_zip = Path(out_zip)
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel, data in included.items():
            zf.writestr(rel, data)
        zf.writestr("delta_manifest.json", json.dumps(delta_manifest, ensure_ascii=False, indent=2))
    return delta_manifest


def _validate_delta_package(staging: Path, version: str, current_version: str) -> dict:
    manifest_path = staging / "delta_manifest.json"
    if not manifest_path.is_file():
        raise UpdateError("增量更新包缺少清单文件")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise UpdateError("增量更新包清单无法解析") from exc
    if (not isinstance(data, dict) or data.get("schema") != 1
            or str(data.get("from")) != format_version(current_version)
            or str(data.get("to")) != format_version(version)):
        raise UpdateError("增量更新包与当前版本不匹配")
    expected = {}
    for item in data.get("files") or []:
        if not isinstance(item, dict):
            raise UpdateError("增量包文件清单异常")
        rel = _safe_rel_path(item.get("path"))
        if rel == "delta_manifest.json":
            raise UpdateError("增量包文件清单异常")
        digest = str(item.get("sha256") or "").lower()
        size = int(item.get("size") or 0)
        p = staging / rel
        if not p.is_file() or p.stat().st_size != size or sha256_file(p) != digest:
            raise UpdateError(f"增量包文件校验失败：{rel}")
        expected[rel] = digest
    actual = {p.relative_to(staging).as_posix() for p in staging.rglob("*") if p.is_file() and p.name != "delta_manifest.json"}
    if actual != set(expected):
        raise UpdateError("增量包包含未在清单中的文件")
    changelog = f"docs/CHANGELOG-V{format_version(version)}.md"
    if changelog not in expected:
        raise UpdateError("增量包缺少完整更新日志，已取消安装")
    removals = []
    for item in data.get("remove") or []:
        removals.append(_safe_rel_path(item))
    (staging / "_delta_remove.txt").write_text("\n".join(removals) + ("\n" if removals else ""), encoding="utf-8")
    manifest_path.unlink(missing_ok=True)
    return {"files": len(expected), "remove": removals}


def download_candidates(url: str) -> list[str]:
    """Return direct URL followed by working GitHub mirror routes."""
    urls = [url]
    if url.startswith("https://github.com/") or url.startswith("https://raw.githubusercontent.com/"):
        for prefix in MIRROR_PREFIXES:
            candidate = prefix + url
            if candidate not in urls:
                urls.append(candidate)
    return urls


def prepare_update(release: dict, current_version: str, *, base_dir: Path | None = None,
                   progress=None, status=None, cancel=None, run_self_test: bool = True) -> dict:
    """Download, verify and stage a delta (preferred) or full release."""
    version = str(release.get("version") or "")
    if not version or not is_newer(version, current_version):
        raise UpdateError("没有可安装的新版本")
    package = release.get("package") or select_package(release, current_version)
    kind = str(package.get("kind") or "full")
    is_delta = kind == "delta"
    expected = str(package.get("sha256") or "").lower()
    size = int(package.get("size") or 0)
    urls = [u for u in (package.get("urls") or []) if isinstance(u, str) and u.startswith("https://")]
    zip_asset = release.get("zip_asset") or (release.get("assets") or {}).get(release.get("zip_name", ""))
    if not is_delta:
        if package.get("kind") != "full" or (not zip_asset or not zip_asset.get("url")):
            raise UpdateError("发布中缺少 Windows 安装包")
        zip_asset = package.get("zip_asset") or zip_asset
        if not urls and zip_asset.get("url"):
            urls = [zip_asset["url"]]
        if not re.fullmatch(r"[0-9a-f]{64}", expected):
            sums_asset = release.get("sums_asset") or (release.get("assets") or {}).get("SHA256SUMS.txt")
            if not sums_asset or not sums_asset.get("url"):
                raise UpdateError("发布中缺少校验信息，无法校验更新包")
            if status:
                status("正在获取校验文件…")
            checksums = parse_checksums(_get_text(sums_asset["url"], timeout=20))
            expected = checksums.get(zip_asset.get("name", ""), "")
            if not expected:
                raise UpdateError("校验文件中缺少更新包记录")
        size = int(zip_asset.get("size") or size or 0)
    if not urls:
        raise UpdateError("发布中缺少可用的下载地址")
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or size <= 0:
        raise UpdateError("更新包校验信息无效")
    base = Path(base_dir) if base_dir else app_state_dir() / "updates" / version
    base.mkdir(parents=True, exist_ok=True)
    zip_path = base / (f"BatteryScope_Ultra_V{version}_delta.zip" if is_delta
                       else (release.get("zip_name") or f"BatteryScope_Ultra_V{version}_Windows_x64.zip"))
    reuse = False
    if zip_path.is_file() and zip_path.stat().st_size == size and sha256_file(zip_path) == expected:
        reuse = True
    if reuse:
        if progress:
            progress(size, size)
    else:
        candidates = []
        for u in urls:
            for c in download_candidates(u):
                if c not in candidates:
                    candidates.append(c)
        label = "增量更新包" if is_delta else "更新包"
        last_error = None
        ok = False
        part = zip_path.with_name(zip_path.name + ".part")
        for index, url in enumerate(candidates, 1):
            if cancel is not None and cancel.is_set():
                raise UpdateCancelled("已取消更新")
            if status:
                status(f"正在下载{label}…（线路 {index}/{len(candidates)}）")
            try:
                zip_path.unlink(missing_ok=True)
                part.unlink(missing_ok=True)
                _download_to(url, zip_path, expected_size=size or None, progress=progress,
                             cancel=cancel, timeout=30.0, attempts=3)
            except UpdateCancelled:
                raise
            except UpdateError as exc:
                last_error = exc
                continue
            if sha256_file(zip_path) == expected:
                ok = True
                break
            last_error = UpdateError("更新包 SHA-256 校验失败")
            zip_path.unlink(missing_ok=True)
        if not ok:
            raise UpdateError(f"更新包下载失败：{last_error or '所有更新线路均不可用'}")
    if cancel is not None and cancel.is_set():
        raise UpdateCancelled("已取消更新")
    if status:
        status("正在校验 SHA-256…")
    if sha256_file(zip_path) != expected:
        zip_path.unlink(missing_ok=True)
        raise UpdateError("更新包 SHA-256 校验失败，已删除下载文件")
    if cancel is not None and cancel.is_set():
        raise UpdateCancelled("已取消更新")
    staging = base / ("staging-delta" if is_delta else "staging")
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    if status:
        status("正在解压并检查增量更新包…" if is_delta else "正在解压并检查更新包…")
    safe_extract_zip(zip_path, staging)
    if is_delta:
        info = _validate_delta_package(staging, version, current_version)
        return {
            "version": version,
            "mode": "delta",
            "from": format_version(current_version),
            "to": version,
            "staging": str(staging),
            "exe": str(staging / APP_EXE_NAME),
            "zip": str(zip_path),
            "size": zip_path.stat().st_size,
            "delta_files": info["files"],
            "delta_remove": len(info["remove"]),
        }
    root = find_package_root(staging)
    changelog = root / "docs" / f"CHANGELOG-V{version}.md"
    if not changelog.is_file() or changelog.stat().st_size < 20:
        raise UpdateError("更新包缺少完整更新日志，已取消安装")
    if cancel is not None and cancel.is_set():
        raise UpdateCancelled("已取消更新")
    if run_self_test:
        if status:
            status("正在试运行新版本自检…")
        env = dict(os.environ)
        env["BATTERYSCOPE_NO_UPDATE_CHECK"] = "1"
        try:
            proc = subprocess.run([str(root / APP_EXE_NAME), "--self-test"], cwd=str(root),
                                  env=env, timeout=120, capture_output=True,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as exc:
            raise UpdateError("新版本自检启动失败，已取消更新") from exc
        if proc.returncode != 0:
            raise UpdateError("新版本未通过自检，已取消更新")
    if cancel is not None and cancel.is_set():
        raise UpdateCancelled("已取消更新")
    return {
        "version": version,
        "mode": "full",
        "staging": str(root),
        "exe": str(root / APP_EXE_NAME),
        "zip": str(zip_path),
        "size": zip_path.stat().st_size,
    }


def stage_helper(helper_src: Path) -> Path:
    helper_src = Path(helper_src)
    if not helper_src.is_file():
        raise UpdateError("更新组件缺失，请重新下载完整发布包")
    target_dir = app_state_dir() / "updates" / "helper"
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / f"{HELPER_NAME[:-4]}-{os.getpid()}.exe"
    shutil.copyfile(helper_src, dest)
    return dest


def launch_helper(helper: Path, *, pid: int, staging: Path, target: Path, backup: Path,
                  log: Path, old_version: str, new_version: str, mode: str = "full") -> None:
    if not Path(helper).is_file():
        raise UpdateError("更新组件不存在")
    args = [
        str(helper), "--mode", "delta" if mode == "delta" else "full",
        "--pid", str(int(pid)), "--staging", str(staging),
        "--target", str(target), "--exe", APP_EXE_NAME, "--backup", str(backup),
        "--log", str(log), "--old-version", str(old_version), "--new-version", str(new_version),
    ]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(args, close_fds=True, creationflags=flags, cwd=str(Path(helper).parent))
