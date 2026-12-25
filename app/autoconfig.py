"""Automatic setup of Arr services: API keys, root folders, Prowlarr apps and download clients."""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any

import httpx

from . import catalog, db

ARR_API = {"sonarr": "v3", "radarr": "v3", "lidarr": "v1", "prowlarr": "v1", "chaptarr": "v1"}
ROOT_PATHS = {"sonarr": "/Media/TV", "radarr": "/Media/Movies", "lidarr": "/Media/Music", "chaptarr": "/Media/Books"}
PROWLARR_IMPL = {"sonarr": "Sonarr", "radarr": "Radarr", "lidarr": "Lidarr", "chaptarr": "Readarr"}
# NeutArr manages Sonarr/Radarr/Lidarr/Readarr; Chaptarr is API-compatible with Readarr.
NEUTARR_APP_KINDS = {"sonarr": "sonarr", "radarr": "radarr", "lidarr": "lidarr", "readarr": "chaptarr"}
_ARR_KINDS = set(ARR_API)
_APP_KINDS = {"sonarr", "radarr", "lidarr", "chaptarr"}

_LOCK = asyncio.Lock()
_TASKS: set[asyncio.Task] = set()
_WARNED_NO_PASSWORD: set[str] = set()


def _log(level: str, message: str):
    db.add_event(level, message)
    print(f"[{level}] {message}", flush=True)


def _setting(name: str, env_name: str | None = None, default=None):
    val = db.get_setting(name)
    if val:
        return val
    if env_name:
        env_val = os.environ.get(env_name)
        if env_val:
            return env_val
    return default


def _default_username() -> str:
    return (_setting("webui_default_username", "CONTROLARR_WEBUI_USERNAME", "admin") or "admin").strip() or "admin"


def _webui_url(inst: dict) -> str | None:
    svc = catalog.SERVICES.get(inst.get("app")) or {}
    port = svc.get("web_port")
    if not port:
        return None
    host = (inst.get("hostname") or f"{inst.get('slug')}.lan").strip().rstrip("/")
    return f"http://{host}:{port}"


def _webui_username(inst: dict) -> str:
    cfg = inst.get("config") or {}
    return (cfg.get("webui_username") or "").strip() or _default_username()


def _plain_webui_password(inst: dict) -> str | None:
    """Plaintext qBittorrent WebUI password, when controlarr stored it at save time."""
    cfg = inst.get("config") or {}
    secret = str(cfg.get("webui_password_secret") or "").strip()
    if secret:
        return secret
    # An explicit per-instance hash means the default password may not apply.
    if (cfg.get("webui_password_hash") or "").strip():
        return None
    default = str(_setting("webui_default_password_secret") or "").strip()
    return default or None


def _api_root(inst: dict, kind: str) -> str:
    cfg = inst.get("config") or {}
    root = str(cfg.get("api_root") or "").strip().rstrip("/")
    return root or f"/api/{ARR_API[kind]}"


def _headers(api_key: str) -> dict[str, str]:
    return {"X-Api-Key": api_key, "Content-Type": "application/json"}


async def _discover_key(client: httpx.AsyncClient, inst: dict, kind: str) -> tuple[dict, bool]:
    """Read /initialize.json (unauthenticated) and persist the API key/root."""
    cfg = dict(inst.get("config") or {})
    url = _webui_url(inst)
    error = ""
    if url:
        try:
            r = await client.get(url + "/initialize.json")
            if r.status_code == 200:
                data = r.json() or {}
                key = str(data.get("apiKey") or "").strip()
                root = str(data.get("apiRoot") or "").strip().rstrip("/") or f"/api/{ARR_API[kind]}"
                if key:
                    changed = (
                        cfg.get("api_key") != key
                        or cfg.get("api_root") != root
                        or cfg.get("api_key_source") != "discovered"
                    )
                    cfg["api_key"] = key
                    cfg["api_root"] = root
                    cfg["api_key_source"] = "discovered"
                    if changed:
                        inst["config"] = cfg
                        db.save_instance(inst)
                        _log("info", f"autoconfig: captured API key for {inst['slug']}")
                    else:
                        inst["config"] = cfg
                    return cfg, True
            else:
                error = f"HTTP {r.status_code}"
        except Exception as e:  # noqa: BLE001
            error = str(e)
    if cfg.get("api_key"):
        inst["config"] = cfg
        return cfg, True
    if error:
        _log("warn", f"autoconfig: {inst['slug']}: could not read API key from initialize.json ({error})")
    return cfg, False


async def _discover_bazarr_key(client: httpx.AsyncClient, inst: dict) -> tuple[dict, bool]:
    """Read Bazarr's API key from the unauthenticated UI bootstrap page."""
    cfg = dict(inst.get("config") or {})
    url = _webui_url(inst)
    error = ""
    if url:
        try:
            r = await client.get(url + "/")
            if r.status_code == 200:
                m = re.search(r'apiKey["\']?\s*[:=]\s*["\']?([0-9a-fA-F]{32})', r.text)
                key = m.group(1) if m else ""
                if key:
                    changed = cfg.get("api_key") != key or cfg.get("api_key_source") != "discovered"
                    cfg["api_key"] = key
                    cfg["api_key_source"] = "discovered"
                    inst["config"] = cfg
                    if changed:
                        db.save_instance(inst)
                        _log("info", f"autoconfig: captured API key for {inst['slug']}")
                    return cfg, True
                error = "apiKey not found in page"
            else:
                error = f"HTTP {r.status_code}"
        except Exception as e:  # noqa: BLE001
            error = str(e)
    if cfg.get("api_key"):
        inst["config"] = cfg
        return cfg, True
    if error:
        _log("warn", f"autoconfig: {inst['slug']}: could not discover Bazarr API key ({error})")
    return cfg, False


async def _sync_bazarr(client: httpx.AsyncClient, inst: dict, cfg: dict, arrs: list[tuple[dict, dict, str]]) -> str:
    """Point Bazarr at active Sonarr/Radarr instances and the shared backup folder."""
    base = _webui_url(inst)
    key = str(cfg.get("api_key") or "").strip()
    if not base or not key:
        return "skipped"
    slug = inst["slug"]
    backup_dir = Path(os.environ.get("CONTROLARR_BACKUP_ROOT", "/backups")) / slug
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(backup_dir, 0o777)
    except OSError as e:  # noqa: BLE001
        _log("warn", f"autoconfig: {slug}: could not prepare backup folder {backup_dir}: {e}")
    form: dict[str, str] = {"settings-backup-folder": f"/Backups/{slug}"}
    for kind in ("sonarr", "radarr"):
        target = next(
            ((i, c) for i, c, k in arrs if k == kind and str(c.get("api_key") or "").strip()),
            None,
        )
        if target:
            ti, tc = target
            tsvc = catalog.SERVICES.get(ti.get("app")) or {}
            port = tsvc.get("web_port")
            if not port:
                continue
            form[f"settings-general-use_{kind}"] = "true"
            form[f"settings-{kind}-ip"] = str(ti.get("hostname") or f"{ti.get('slug')}.lan")
            form[f"settings-{kind}-port"] = str(port)
            form[f"settings-{kind}-base_url"] = "/"
            form[f"settings-{kind}-ssl"] = "false"
            form[f"settings-{kind}-apikey"] = str(tc.get("api_key") or "")
        else:
            form[f"settings-general-use_{kind}"] = "false"
    r = await client.post(
        f"{base}/api/system/settings",
        headers={"X-API-KEY": key},
        data=form,
    )
    if r.status_code >= 400:
        raise RuntimeError(f"settings HTTP {r.status_code} {r.text[:300]}")
    return "updated"


async def _ensure_root_folder(client: httpx.AsyncClient, inst: dict, kind: str, cfg: dict) -> str:
    base = _webui_url(inst)
    root = _api_root(inst, kind)
    key = str(cfg["api_key"])
    path = ROOT_PATHS[kind]
    headers = _headers(key)
    r = await client.get(f"{base}{root}/rootfolder", headers=headers)
    r.raise_for_status()
    items = r.json() or []
    for item in items:
        if str(item.get("path") or "").rstrip("/") == path.rstrip("/"):
            return "exists"
    body: dict[str, Any] = {"path": path}
    if kind == "lidarr":
        body["name"] = path.rstrip("/").split("/")[-1]
        body["defaultTags"] = []
        for endpoint, field in (
            ("qualityprofile", "defaultQualityProfileId"),
            ("metadataprofile", "defaultMetadataProfileId"),
            ("languageprofile", "defaultLanguageProfileId"),
        ):
            try:
                pr = await client.get(f"{base}{root}/{endpoint}", headers=headers)
                if pr.status_code == 200:
                    profiles = pr.json() or []
                    if isinstance(profiles, list) and profiles:
                        body[field] = profiles[0].get("id")
            except Exception:  # noqa: BLE001
                pass
    elif kind == "chaptarr":
        # Chaptarr is a Readarr fork with per-media-type root folder settings.
        # A Mixed folder accepts both audiobooks and ebooks under one path.
        body.update({
            "name": "Books",
            "folderType": 0,
            "placeEbooksWithAudiobooks": True,
            "isCalibreLibrary": False,
            "defaultTags": [],
        })
        for media in ("audiobook", "ebook"):
            settings: dict[str, Any] = {}
            for endpoint, field in (
                ("qualityprofile", "qualityProfileId"),
                ("metadataprofile", "metadataProfileId"),
            ):
                pr = await client.get(
                    f"{base}{root}/{endpoint}?mediaType={media}", headers=headers
                )
                if pr.status_code == 200:
                    profiles = pr.json() or []
                    if isinstance(profiles, list) and profiles:
                        settings[field] = profiles[0].get("id")
            if "qualityProfileId" not in settings or "metadataProfileId" not in settings:
                raise RuntimeError(f"Chaptarr has no {media} quality/metadata profile")
            body[media] = settings
    rr = await client.post(f"{base}{root}/rootfolder", headers=headers, json=body)
    if rr.status_code >= 400:
        raise RuntimeError(f"POST rootfolder {path} failed: HTTP {rr.status_code} {rr.text[:300]}")
    return "added"


def _fields_map(item: dict) -> dict[str, Any]:
    return {f.get("name"): f.get("value") for f in (item.get("fields") or []) if f.get("name")}


def _override_fields(template: dict, existing: dict | None, overrides: dict[str, Any]) -> list[dict]:
    """Build complete fields list from schema template / existing item with overrides."""
    tmpl_fields = {f.get("name"): f for f in (template.get("fields") or []) if f.get("name")}
    out: list[dict] = []
    seen: set[str] = set()
    source = existing.get("fields") if existing else template.get("fields")
    for f in source or []:
        name = f.get("name")
        if not name:
            continue
        val = overrides.get(name, f.get("value"))
        out.append({"name": name, "value": val})
        seen.add(name)
    for name, f in tmpl_fields.items():
        if name in seen:
            continue
        out.append({"name": name, "value": overrides.get(name, f.get("value"))})
    return out


async def _sync_prowlarr_apps(
    client: httpx.AsyncClient,
    prowlarr: dict,
    prowlarr_cfg: dict,
    arrs: list[tuple[dict, dict, str]],
) -> dict[str, int]:
    """Ensure every Sonarr/Radarr/Lidarr instance is linked as a Prowlarr application."""
    result = {"added": 0, "updated": 0, "existing": 0, "errors": 0}
    base = _webui_url(prowlarr)
    root = _api_root(prowlarr, "prowlarr")
    key = str(prowlarr_cfg["api_key"])
    headers = _headers(key)
    try:
        sr = await client.get(f"{base}{root}/applications/schema", headers=headers)
        sr.raise_for_status()
        schema = sr.json() or []
        ar = await client.get(f"{base}{root}/applications", headers=headers)
        ar.raise_for_status()
        existing = ar.json() or []
    except Exception as e:  # noqa: BLE001
        _log("warn", f"autoconfig: {prowlarr['slug']}: could not read Prowlarr applications: {e}")
        result["errors"] += 1
        return result

    for arr, arr_cfg, kind in arrs:
        impl = PROWLARR_IMPL.get(kind)
        if not impl:
            continue
        tmpl = next((s for s in schema if s.get("implementation") == impl), None)
        if not tmpl:
            _log("warn", f"autoconfig: {prowlarr['slug']}: Prowlarr schema has no {impl} application")
            result["errors"] += 1
            continue
        arr_url = _webui_url(arr)
        match = None
        for app in existing:
            if app.get("implementation") != impl:
                continue
            fm = _fields_map(app)
            if str(fm.get("baseUrl") or "").rstrip("/") == (arr_url or "").rstrip("/"):
                match = app
                break
        overrides = {
            "prowlarrUrl": base,
            "baseUrl": arr_url,
            "apiKey": arr_cfg["api_key"],
        }
        if match:
            payload = dict(match)
            payload["name"] = arr["slug"]
            payload["syncLevel"] = "fullSync"
            payload["enable"] = True
            payload["fields"] = _override_fields(tmpl, match, overrides)
            payload["tags"] = match.get("tags") or []
            try:
                pr = await client.put(f"{base}{root}/applications/{match['id']}", headers=headers, json=payload)
                if pr.status_code >= 400:
                    raise RuntimeError(f"HTTP {pr.status_code} {pr.text[:300]}")
                result["existing"] += 1
            except Exception as e:  # noqa: BLE001
                _log("warn", f"autoconfig: {prowlarr['slug']}: failed updating {arr['slug']} application: {e}")
                result["errors"] += 1
            continue
        payload = {
            "name": arr["slug"],
            "syncLevel": "fullSync",
            "implementation": tmpl.get("implementation") or impl,
            "implementationName": tmpl.get("implementationName") or impl,
            "configContract": tmpl.get("configContract") or f"{impl}Settings",
            "fields": _override_fields(tmpl, None, overrides),
            "tags": [],
            "enable": True,
        }
        try:
            pr = await client.post(f"{base}{root}/applications", headers=headers, json=payload)
            if pr.status_code >= 400:
                raise RuntimeError(f"HTTP {pr.status_code} {pr.text[:300]}")
            added = pr.json() or {}
            existing.append(added)
            result["added"] += 1
            _log("info", f"autoconfig: added {arr['slug']} to {prowlarr['slug']} applications")
        except Exception as e:  # noqa: BLE001
            _log("warn", f"autoconfig: {prowlarr['slug']}: failed adding {arr['slug']} application: {e}")
            result["errors"] += 1
    return result


async def _sync_download_clients(
    client: httpx.AsyncClient,
    arr: dict,
    arr_cfg: dict,
    kind: str,
    qbts: list[tuple[dict, dict]],
) -> dict[str, int]:
    """Ensure every qBittorrent instance is configured as a download client in an Arr app."""
    result = {"added": 0, "updated": 0, "errors": 0, "missing_password": 0}
    base = _webui_url(arr)
    root = _api_root(arr, kind)
    key = str(arr_cfg["api_key"])
    headers = _headers(key)
    try:
        sr = await client.get(f"{base}{root}/downloadclient/schema", headers=headers)
        sr.raise_for_status()
        schema = sr.json() or []
        dr = await client.get(f"{base}{root}/downloadclient", headers=headers)
        dr.raise_for_status()
        existing = dr.json() or []
    except Exception as e:  # noqa: BLE001
        _log("warn", f"autoconfig: {arr['slug']}: could not read download clients: {e}")
        result["errors"] += 1
        return result
    tmpl = next(
        (s for s in schema if str(s.get("implementation") or "").lower().startswith("qbit")),
        None,
    )
    if not tmpl:
        _log("warn", f"autoconfig: {arr['slug']}: Arr schema has no qBittorrent download client")
        result["errors"] += 1
        return result

    for qbt, qbt_cfg in qbts:
        password = _plain_webui_password(qbt)
        if not password:
            result["missing_password"] += 1
            if qbt["slug"] not in _WARNED_NO_PASSWORD:
                _WARNED_NO_PASSWORD.add(qbt["slug"])
                _log(
                    "warn",
                    f"autoconfig: {qbt['slug']} has no stored WebUI password — re-save its password in "
                    f"Instances → Settings (or set the default in Settings) then reboot it to enable "
                    f"automatic download-client setup",
                )
            continue
        svc = catalog.SERVICES.get(qbt.get("app")) or {}
        host = (qbt.get("hostname") or f"{qbt['slug']}.lan").strip()
        port = int(svc.get("web_port") or 8080)
        username = _webui_username(qbt)
        want_default = bool(qbt_cfg.get("default_download_client", True))
        priority = 1 if want_default else 2
        overrides: dict[str, Any] = {
            "host": host,
            "port": port,
            "useSsl": False,
            "urlBase": "",
            "username": username,
            "password": password,
        }
        for f in tmpl.get("fields") or []:
            name = str(f.get("name") or "")
            low = name.lower()
            if "category" in low:
                # Use the instance slug for both the normal and post-import category so
                # multiple instances of the same Arr app never share a download queue.
                overrides[name] = arr["slug"]

        match = None
        for dc in existing:
            if dc.get("implementation") != tmpl.get("implementation"):
                continue
            fm = _fields_map(dc)
            if str(fm.get("host") or "") == host and str(fm.get("port") or "") == str(port):
                match = dc
                break
        if not match:
            match = next(
                (dc for dc in existing if dc.get("name") == qbt["slug"]), None
            )
        try:
            if match:
                payload = dict(match)
                payload["name"] = qbt["slug"]
                payload["enable"] = True
                payload["priority"] = priority
                payload["fields"] = _override_fields(tmpl, match, overrides)
                resp = await client.put(f"{base}{root}/downloadclient/{match['id']}", headers=headers, json=payload)
                if resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code} {resp.text[:300]}")
                updated = resp.json() or payload
                for idx, dc in enumerate(existing):
                    if dc.get("id") == match.get("id"):
                        existing[idx] = updated
                result["updated"] += 1
            else:
                payload = {
                    "enable": True,
                    "protocol": tmpl.get("protocol") or "torrent",
                    "priority": priority,
                    "removeCompletedDownloads": tmpl.get("removeCompletedDownloads", True),
                    "removeFailedDownloads": tmpl.get("removeFailedDownloads", True),
                    "name": qbt["slug"],
                    "implementation": tmpl.get("implementation"),
                    "implementationName": tmpl.get("implementationName") or "qBittorrent",
                    "configContract": tmpl.get("configContract") or "QBittorrentSettings",
                    "fields": _override_fields(tmpl, None, overrides),
                    "tags": [],
                }
                resp = await client.post(f"{base}{root}/downloadclient", headers=headers, json=payload)
                if resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code} {resp.text[:300]}")
                created = resp.json() or {**payload, "id": -1}
                existing.append(created)
                result["added"] += 1
                _log(
                    "info",
                    f"autoconfig: added {qbt['slug']} as download client in {arr['slug']}"
                    + (" (default)" if want_default else ""),
                )
        except Exception as e:  # noqa: BLE001
            _log("warn", f"autoconfig: {arr['slug']}: failed configuring {qbt['slug']} download client: {e}")
            result["errors"] += 1
            continue

        if want_default:
            # Make this client preferred over other priority-1 download clients.
            current_id = next(
                (dc.get("id") for dc in existing if dc.get("name") == qbt["slug"]),
                match.get("id") if match else None,
            )
            for dc in list(existing):
                if dc.get("id") == current_id:
                    continue
                try:
                    if int(dc.get("priority") or 1) != 1:
                        continue
                    other = dict(dc)
                    other["priority"] = 2
                    r = await client.put(
                        f"{base}{root}/downloadclient/{dc['id']}", headers=headers, json=other
                    )
                    if r.status_code < 400:
                        for idx, cur in enumerate(existing):
                            if cur.get("id") == dc.get("id"):
                                existing[idx] = r.json() or other
                except Exception:  # noqa: BLE001
                    pass
    return result


async def _ensure_qbt_categories(
    client: httpx.AsyncClient,
    qbt: dict,
    qbt_cfg: dict,
    arrs: list[tuple[dict, dict, str]],
) -> dict[str, int]:
    """Ensure every Arr instance slug exists as a qBittorrent category.

    qBittorrent keeps its default download path at /downloads; each Arr instance
    gets a category whose save path is /Scratch/<slug>, so its downloads land in
    the shared Scratch tree for Tdarr processing.
    """
    result = {"added": 0, "updated": 0, "errors": 0, "missing_password": 0}
    password = _plain_webui_password(qbt)
    if not password:
        result["missing_password"] += 1
        return result
    base = _webui_url(qbt)
    if not base:
        return result
    username = _webui_username(qbt)
    try:
        lr = await client.post(
            f"{base}/api/v2/auth/login",
            data={"username": username, "password": password},
        )
        if lr.status_code >= 400 or lr.text.strip().lower().startswith("fail"):
            raise RuntimeError(f"login HTTP {lr.status_code} {lr.text[:120]}")
        cr = await client.get(f"{base}/api/v2/torrents/categories")
        cr.raise_for_status()
        raw = cr.json() or {}
        if isinstance(raw, list):
            cats = {str(c.get("name")): c for c in raw if isinstance(c, dict)}
        else:
            cats = raw
    except Exception as e:  # noqa: BLE001
        _log("warn", f"autoconfig: {qbt['slug']}: could not read qBittorrent categories: {e}")
        result["errors"] += 1
        return result

    for arr, _arr_cfg, _kind in arrs:
        slug = str(arr.get("slug") or "").strip()
        if not slug:
            continue
        save_path = f"/Scratch/{slug}"
        cur = cats.get(slug)
        try:
            if not cur:
                r = await client.post(
                    f"{base}/api/v2/torrents/createCategory",
                    data={"category": slug, "savePath": save_path},
                )
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code} {r.text[:200]}")
                result["added"] += 1
                _log("info", f"autoconfig: created qBittorrent category {slug} in {qbt['slug']} -> {save_path}")
            elif str(cur.get("savePath") or "").rstrip("/") != save_path:
                r = await client.post(
                    f"{base}/api/v2/torrents/editCategory",
                    data={"category": slug, "savePath": save_path},
                )
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code} {r.text[:200]}")
                result["updated"] += 1
                _log("info", f"autoconfig: set qBittorrent category {slug} in {qbt['slug']} -> {save_path}")
        except Exception as e:  # noqa: BLE001
            _log("warn", f"autoconfig: {qbt['slug']}: failed ensuring category {slug}: {e}")
            result["errors"] += 1
    return result


async def _sync_neutarr(
    client: httpx.AsyncClient,
    inst: dict,
    cfg: dict,
    arrs: list[tuple[dict, dict, str]],
) -> dict[str, int]:
    """Point NeutArr at active Sonarr/Radarr/Lidarr/Chaptarr(Readarr) instances."""
    result = {"updated": 0, "errors": 0, "setup_required": 0}
    base = _webui_url(inst)
    if not base:
        return result
    headers: dict[str, str] = {"Content-Type": "application/json"}
    api_key = str(cfg.get("api_key") or "").strip()
    if api_key:
        headers["X-Api-Key"] = api_key

    # NeutArr blocks every API route with 401 "Setup required" until the first
    # admin user exists. Wait for login setup instead of logging an error.
    try:
        sr = await client.get(f"{base}/api/auth/status")
        if sr.status_code == 200 and not (sr.json() or {}).get("has_users"):
            result["setup_required"] = 1
            return result
    except Exception:  # noqa: BLE001
        pass

    for napp, kind in NEUTARR_APP_KINDS.items():
        targets = [
            (ti, tc) for ti, tc, k in arrs
            if k == kind and str(tc.get("api_key") or "").strip()
        ]
        if not targets:
            continue
        url = f"{base}/api/settings/{napp}"
        try:
            r = await client.get(url, headers=headers)
            if r.status_code == 401:
                result["setup_required"] = 1
                return result
            r.raise_for_status()
            settings = r.json() or {}
            before = json.dumps(settings, sort_keys=True)
            instances = [dict(item) for item in (settings.get("instances") or []) if isinstance(item, dict)]
            for ti, tc in targets:
                target_url = _webui_url(ti)
                if not target_url:
                    continue
                name = str(ti.get("slug") or "").strip()
                key = str(tc.get("api_key") or "").strip()
                found = next(
                    (
                        item for item in instances
                        if str(item.get("name") or "").strip() == name
                        or str(item.get("api_url") or "").rstrip("/") == target_url.rstrip("/")
                    ),
                    None,
                )
                if found is not None:
                    found["name"] = name
                    found["api_url"] = target_url
                    found["api_key"] = key
                    found["enabled"] = True
                else:
                    instances.append({
                        "name": name,
                        "api_url": target_url,
                        "api_key": key,
                        "enabled": True,
                    })
            # Drop the untouched "Default" placeholder once real instances exist.
            if any(str(i.get("api_url") or "").strip() for i in instances):
                instances = [
                    i for i in instances
                    if not (
                        str(i.get("name") or "").strip().casefold() == "default"
                        and not str(i.get("api_url") or "").strip()
                        and not str(i.get("api_key") or "").strip()
                    )
                ]
            settings["instances"] = instances
            if json.dumps(settings, sort_keys=True) != before:
                pr = await client.post(url, headers=headers, json=settings)
                if pr.status_code >= 400:
                    raise RuntimeError(f"HTTP {pr.status_code} {pr.text[:300]}")
                result["updated"] += 1
                _log("info", f"autoconfig: updated NeutArr {inst['slug']} {napp} instances")
        except Exception as e:  # noqa: BLE001
            _log("warn", f"autoconfig: {inst['slug']}: NeutArr {napp} setup failed: {e}")
            result["errors"] += 1
    return result


async def auto_configure(reason: str = "manual") -> dict[str, int]:
    """Discover keys and reconcile root folders, Prowlarr apps and qBittorrent clients."""
    summary = {
        "keys": 0,
        "roots_added": 0,
        "prowlarr_added": 0,
        "prowlarr_updated": 0,
        "downloads_added": 0,
        "downloads_updated": 0,
        "categories_added": 0,
        "categories_updated": 0,
        "bazarr_updated": 0,
        "neutarr_updated": 0,
        "errors": 0,
    }
    instances = db.list_instances()
    active = [
        inst for inst in instances
        if inst.get("status") not in ("stopped", "missing", "error", "planned", "deploying")
        and (inst.get("vmid") or inst.get("status") == "running")
    ]
    arrs: list[tuple[dict, dict, str]] = []
    qbts: list[tuple[dict, dict]] = []
    bazarrs: list[tuple[dict, dict]] = []
    neutarrs: list[tuple[dict, dict]] = []
    async with httpx.AsyncClient(timeout=12) as client:
        # 1. Capture API keys from every running Arr service.
        for inst in active:
            svc = catalog.SERVICES.get(inst.get("app")) or {}
            kind = svc.get("arr_kind")
            if kind in _ARR_KINDS:
                cfg, ok = await _discover_key(client, inst, kind)
                if ok:
                    summary["keys"] += 1
                    arrs.append((inst, cfg, kind))
            elif svc.get("webui_auth") == "qbittorrent":
                qbts.append((inst, dict(inst.get("config") or {})))
            elif svc.get("webui_auth") == "bazarr":
                cfg, ok = await _discover_bazarr_key(client, inst)
                if ok:
                    summary["keys"] += 1
                    bazarrs.append((inst, cfg))
            elif inst.get("app") == "neutarr":
                neutarrs.append((inst, dict(inst.get("config") or {})))

        # 2. Ensure media root folders exist in Sonarr/Radarr/Lidarr.
        for inst, cfg, kind in arrs:
            if kind not in _APP_KINDS:
                continue
            try:
                res = await _ensure_root_folder(client, inst, kind, cfg)
                if res == "added":
                    summary["roots_added"] += 1
                    _log("info", f"autoconfig: added root folder {ROOT_PATHS[kind]} to {inst['slug']}")
            except Exception as e:  # noqa: BLE001
                _log("warn", f"autoconfig: {inst['slug']}: root folder setup failed: {e}")
                summary["errors"] += 1

        # 3. Link every Arr app as a Prowlarr application.
        target_arrs = [(i, c, k) for i, c, k in arrs if k in _APP_KINDS]
        for inst, cfg, kind in arrs:
            if kind != "prowlarr":
                continue
            res = await _sync_prowlarr_apps(client, inst, cfg, target_arrs)
            summary["prowlarr_added"] += res["added"]
            summary["prowlarr_updated"] += res["updated"]
            summary["errors"] += res["errors"]

        # 4. Add qBittorrent as download client in every Arr app.
        if qbts:
            for inst, cfg, kind in arrs:
                if kind not in _APP_KINDS:
                    continue
                res = await _sync_download_clients(client, inst, cfg, kind, qbts)
                summary["downloads_added"] += res["added"]
                summary["downloads_updated"] += res["updated"]
                summary["errors"] += res["errors"]

            # 5. Ensure each Arr instance has a qBittorrent category saving to /Scratch/<slug>.
            target_arrs = [(i, c, k) for i, c, k in arrs if k in _APP_KINDS]
            for qbt, qbt_cfg in qbts:
                res = await _ensure_qbt_categories(client, qbt, qbt_cfg, target_arrs)
                summary["categories_added"] += res["added"]
                summary["categories_updated"] += res["updated"]
                summary["errors"] += res["errors"]

        # 6. Point Bazarr at Sonarr/Radarr and the shared backup folder.
        for inst, cfg in bazarrs:
            try:
                res = await _sync_bazarr(client, inst, cfg, arrs)
                if res == "updated":
                    summary["bazarr_updated"] += 1
                    _log("info", f"autoconfig: configured Bazarr {inst['slug']}")
            except Exception as e:  # noqa: BLE001
                _log("warn", f"autoconfig: {inst['slug']}: Bazarr setup failed: {e}")
                summary["errors"] += 1

        # 7. Point NeutArr at every active Arr instance (requires first-run setup).
        for inst, cfg in neutarrs:
            try:
                res = await _sync_neutarr(client, inst, cfg, arrs)
                if res["updated"]:
                    summary["neutarr_updated"] += res["updated"]
                    _log("info", f"autoconfig: configured NeutArr {inst['slug']} integrations")
                elif res.get("setup_required"):
                    _log("info", f"autoconfig: {inst['slug']}: waiting for NeutArr first-run setup")
                summary["errors"] += res["errors"]
            except Exception as e:  # noqa: BLE001
                _log("warn", f"autoconfig: {inst['slug']}: NeutArr setup failed: {e}")
                summary["errors"] += 1

    _log(
        "info",
        f"autoconfig ({reason}): keys={summary['keys']} rootfolders+{summary['roots_added']} "
        f"prowlarr+{summary['prowlarr_added']} downloadclients+{summary['downloads_added']} "
        f"categories+{summary['categories_added']}/{summary['categories_updated']} "
        f"bazarr={summary['bazarr_updated']} neutarr={summary['neutarr_updated']} errors={summary['errors']}",
    )
    return summary


async def _wait_ready(slug: str, timeout: float = 90.0):
    """Wait for a freshly deployed app's HTTP endpoint to respond."""
    deadline = asyncio.get_running_loop().time() + timeout
    url = ""
    kind = ""
    while asyncio.get_running_loop().time() < deadline:
        inst = db.get_instance(slug)
        if not inst:
            return
        svc = catalog.SERVICES.get(inst.get("app")) or {}
        kind = svc.get("arr_kind") or ("qbittorrent" if svc.get("webui_auth") == "qbittorrent" else "")
        base = _webui_url(inst)
        if not base:
            return
        target = base + ("/initialize.json" if svc.get("arr_kind") else "/")
        try:
            async with httpx.AsyncClient(timeout=4) as c:
                r = await c.get(target)
                if r.status_code < 500:
                    return
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(2)
    if kind:
        _log("warn", f"autoconfig: timed out waiting for {slug} to become ready")


async def _run_after(reason: str, wait_slug: str | None):
    if wait_slug:
        await _wait_ready(wait_slug)
        await asyncio.sleep(2)
    async with _LOCK:
        try:
            await auto_configure(reason)
        except Exception as e:  # noqa: BLE001
            _log("warn", f"autoconfig ({reason}) failed: {e}")


def schedule(reason: str = "manual", wait_slug: str | None = None):
    """Run autoconfig in the background; safe to call from request/deploy handlers."""
    task = asyncio.create_task(_run_after(reason, wait_slug))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task
