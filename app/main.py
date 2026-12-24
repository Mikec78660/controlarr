import asyncio
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import catalog, db
from .proxmox import ProxmoxClient

WEB_DIR = Path(os.environ.get("WEB_DIR", Path(__file__).resolve().parent.parent / "web"))
BACKUP_ROOT = Path(os.environ.get("CONTROLARR_BACKUP_ROOT", "/backups"))
MEDIA_ROOT = Path(os.environ.get("CONTROLARR_MEDIA_ROOT", "/Media"))
AUTOGROW_INTERVAL = int(os.environ.get("CONTROLARR_AUTOGROW_INTERVAL", "300"))

VIDEO_EXTENSIONS = {
    ".mkv", ".mp4", ".avi", ".mov", ".m4v", ".wmv", ".ts", ".m2ts", ".webm",
    ".flv", ".mpg", ".mpeg", ".vob", ".rmvb", ".divx", ".3gp",
}
AUDIO_EXTENSIONS = {
    ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma",
    ".alac", ".ape", ".aiff", ".aif", ".dsf", ".mka",
}
_LIBRARY_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_LIBRARY_TTL = 60.0


def _has_ext(name: str, exts: set[str]) -> bool:
    return os.path.splitext(name)[1].lower() in exts


def _count_dir(root: Path) -> tuple[int, int]:
    """Return (top_level_dirs, matching_media_files_recursive)."""
    if not root.exists():
        return 0, 0
    try:
        top_dirs = sum(1 for e in os.scandir(root) if e.is_dir() and not e.name.startswith("."))
    except OSError:
        top_dirs = 0
    return top_dirs, 0


def _scan_library(root: Path = MEDIA_ROOT) -> dict:
    movies_root = root / "Movies"
    tv_root = root / "TV"
    music_root = root / "Music"

    # Movies: folders containing at least one video; loose videos at root count too.
    movies = 0
    if movies_root.exists():
        try:
            for entry in os.scandir(movies_root):
                if entry.name.startswith("."):
                    continue
                if entry.is_dir():
                    found = False
                    for _r, _d, files in os.walk(entry.path):
                        if any(_has_ext(f, VIDEO_EXTENSIONS) for f in files):
                            found = True
                            break
                    if found:
                        movies += 1
                elif entry.is_file() and _has_ext(entry.name, VIDEO_EXTENSIONS):
                    movies += 1
        except OSError:
            pass

    # TV: top-level show folders; episodes = video files anywhere under TV.
    shows = 0
    episodes = 0
    if tv_root.exists():
        try:
            shows = sum(1 for e in os.scandir(tv_root) if e.is_dir() and not e.name.startswith("."))
            for _r, _d, files in os.walk(tv_root):
                episodes += sum(1 for f in files if _has_ext(f, VIDEO_EXTENSIONS))
        except OSError:
            pass

    # Music: top-level = artists, second-level = albums, audio files = songs.
    artists = 0
    albums = 0
    songs = 0
    if music_root.exists():
        try:
            for artist in os.scandir(music_root):
                if artist.name.startswith(".") or not artist.is_dir():
                    continue
                artists += 1
                try:
                    albums += sum(1 for e in os.scandir(artist.path) if e.is_dir() and not e.name.startswith("."))
                except OSError:
                    pass
            for _r, _d, files in os.walk(music_root):
                songs += sum(1 for f in files if _has_ext(f, AUDIO_EXTENSIONS))
        except OSError:
            pass

    return {
        "movies": movies,
        "shows": shows,
        "episodes": episodes,
        "artists": artists,
        "albums": albums,
        "songs": songs,
        "paths": {
            "movies": str(movies_root),
            "tv": str(tv_root),
            "music": str(music_root),
        },
        "scanned_at": int(time.time()),
    }


def _library_stats(refresh: bool = False) -> dict:
    now = time.time()
    if not refresh and _LIBRARY_CACHE["data"] is not None and now - _LIBRARY_CACHE["ts"] < _LIBRARY_TTL:
        return _LIBRARY_CACHE["data"]
    data = _scan_library()
    _LIBRARY_CACHE.update(ts=now, data=data)
    return data


def _setting(name, env_name=None, default=None):
    val = db.get_setting(name)
    if val:
        return val
    if env_name:
        env_val = os.environ.get(env_name)
        if env_val:
            return env_val
    return default


def _client():
    url = _setting("pve_url", "CONTROLARR_PVE_URL")
    tid = _setting("pve_token_id", "CONTROLARR_PVE_TOKEN_ID")
    sec = _setting("pve_token_secret", "CONTROLARR_PVE_TOKEN_SECRET")
    if not (url and tid and sec):
        return None
    return ProxmoxClient(url, tid, sec)


def _local_node():
    return db.get_setting("pve_node") or os.environ.get("CONTROLARR_PVE_NODE") or ""


def _fallback_nodes():
    node = _local_node()
    return [{"node": node, "status": "unknown", "online": True, "local": True}] if node else []


def _dir_stats(path: Path) -> dict:
    total = 0
    files = 0
    latest = 0
    if path.exists():
        for root, _dirs, names in os.walk(path):
            for n in names:
                try:
                    st = os.stat(os.path.join(root, n))
                except OSError:
                    continue
                total += st.st_size
                files += 1
                latest = max(latest, int(st.st_mtime))
    return {"bytes": total, "files": files, "last_modified": latest or None}


def _list_backups() -> list[dict]:
    if not BACKUP_ROOT.exists():
        return []
    out = []
    for entry in sorted(BACKUP_ROOT.iterdir()):
        if entry.is_dir():
            out.append({"slug": entry.name, "path": str(entry), **_dir_stats(entry)})
        elif entry.is_file():
            out.append({"slug": entry.stem, "path": str(entry), **_dir_stats(entry.parent)})
    return out


def _list_backup_files() -> list[dict]:
    """Flat list of every saved backup file under BACKUP_ROOT."""
    if not BACKUP_ROOT.exists():
        return []
    rows = []
    for root, dirs, names in os.walk(BACKUP_ROOT):
        rel_root = Path(root).relative_to(BACKUP_ROOT)
        if len(rel_root.parts) >= 1:
            dirs[:] = [d for d in dirs if not d.startswith(".")]
        if len(rel_root.parts) > 1:
            dirs[:] = []
        for n in names:
            if n.startswith("."):
                continue
            p = Path(root) / n
            try:
                st = p.stat()
            except OSError:
                continue
            rel = p.relative_to(BACKUP_ROOT)
            slug = rel.parts[0] if len(rel.parts) > 1 else p.stem
            rows.append({
                "slug": slug,
                "name": n,
                "path": str(p),
                "bytes": st.st_size,
                "size": st.st_size,
                "modified": int(st.st_mtime),
            })
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return rows


async def _autogrow_once():
    client = _client()
    if not client:
        return
    for inst in db.list_instances():
        if not inst.get("autogrow_enabled") or not inst.get("vmid") or not inst.get("pve_node"):
            continue
        try:
            st = await client.lxc_status(inst["pve_node"], inst["vmid"])
        except Exception as e:  # noqa: BLE001
            db.add_event("warn", f"autogrow: status check failed for {inst['slug']}: {e}")
            continue
        if not st or st.get("status") != "running":
            continue
        maxdisk = st.get("maxdisk") or 0
        disk = st.get("disk") or 0
        if not maxdisk:
            continue
        pct = disk / maxdisk * 100.0
        threshold = inst.get("autogrow_threshold") or 90
        if pct < threshold:
            continue
        inc = inst.get("autogrow_increment_gb") or 0.5
        try:
            await client.lxc_resize(inst["pve_node"], inst["vmid"], disk="rootfs", size=f"+{inc}G")
            new_gb = round((inst.get("disk_gb") or 0) + inc, 2)
            db.update_instance_disk(inst["slug"], new_gb)
            db.add_event("info", f"autogrow: resized {inst['slug']} by +{inc}G (was {pct:.0f}% full)")
        except Exception as e:  # noqa: BLE001
            db.add_event("warn", f"autogrow: resize failed for {inst['slug']}: {e}")


async def _autogrow_loop():
    while True:
        try:
            await _autogrow_once()
        except Exception as e:  # noqa: BLE001
            db.add_event("warn", f"autogrow loop error: {e}")
        await asyncio.sleep(AUTOGROW_INTERVAL)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    task = None
    if AUTOGROW_INTERVAL > 0:
        task = asyncio.create_task(_autogrow_loop())
    try:
        yield
    finally:
        if task:
            task.cancel()


app = FastAPI(title="controlarr", version="0.2.0", lifespan=lifespan)


class InstanceIn(BaseModel):
    slug: str
    app: str
    hostname: str | None = None
    pve_node: str | None = None
    vmid: int | None = None
    status: str = "planned"
    config: dict = {}
    cores: int | None = None
    memory_mb: int | None = None
    disk_gb: float | None = None
    autogrow_enabled: bool | None = None
    autogrow_threshold: int | None = None
    autogrow_increment_gb: float | None = None
    restore_from_backup: bool | None = None


@app.get("/api/health")
async def health():
    return {
        "ok": True,
        "service": "controlarr",
        "version": app.version,
        "backup_root": str(BACKUP_ROOT),
        "autogrow_interval": AUTOGROW_INTERVAL,
    }


@app.get("/api/catalog")
async def get_catalog():
    return {"mounts": catalog.MOUNTS, "services": catalog.SERVICES}


@app.get("/api/instances")
async def get_instances():
    return {"instances": db.list_instances()}


@app.post("/api/instances")
async def upsert_instance(body: InstanceIn):
    if body.app not in catalog.SERVICES:
        raise HTTPException(400, f"unknown app {body.app}")
    svc = catalog.SERVICES[body.app]
    payload: dict[str, Any] = body.model_dump()
    payload["hostname"] = body.hostname or f"{body.slug}.lan"
    payload["cores"] = body.cores if body.cores is not None else svc.get("cores", 1)
    payload["memory_mb"] = body.memory_mb if body.memory_mb is not None else svc.get("memory_mb", 512)
    payload["disk_gb"] = body.disk_gb if body.disk_gb is not None else svc.get("disk_gb", 4)
    payload["autogrow_enabled"] = (
        body.autogrow_enabled if body.autogrow_enabled is not None else svc.get("autogrow_default", False)
    )
    payload["autogrow_threshold"] = body.autogrow_threshold or 90
    payload["autogrow_increment_gb"] = body.autogrow_increment_gb or 0.5
    payload["restore_from_backup"] = bool(body.restore_from_backup)
    db.save_instance(payload)
    db.add_event("info", f"instance {body.slug} saved ({body.status}, restore={payload['restore_from_backup']})")
    return {"ok": True, "instance": payload}


@app.get("/api/instances/{slug}")
async def get_instance(slug: str):
    inst = db.get_instance(slug)
    if not inst:
        raise HTTPException(404, "instance not found")
    return {"instance": inst}


class InstancePatch(BaseModel):
    autogrow_enabled: bool | None = None
    autogrow_threshold: int | None = None
    autogrow_increment_gb: float | None = None
    cores: int | None = None
    memory_mb: int | None = None
    disk_gb: float | None = None
    restore_from_backup: bool | None = None
    config: dict | None = None


@app.patch("/api/instances/{slug}")
async def patch_instance(slug: str, body: InstancePatch):
    inst = db.get_instance(slug)
    if not inst:
        raise HTTPException(404, "instance not found")
    old_disk = float(inst.get("disk_gb") or 0)
    changes = body.model_dump(exclude_none=True)
    if "config" in changes:
        cfg = dict(inst.get("config") or {})
        cfg.update(changes.pop("config"))
        inst["config"] = cfg
    for k, v in changes.items():
        inst[k] = v
    db.save_instance(inst)

    # Apply resource changes to the running LXC through the Proxmox API when configured.
    client = _client()
    if client and inst.get("vmid") and inst.get("pve_node"):
        pve_data = {}
        if "cores" in changes:
            pve_data["cores"] = str(int(inst["cores"]))
        if "memory_mb" in changes:
            pve_data["memory"] = str(int(inst["memory_mb"]))
        try:
            if pve_data:
                await client.lxc_update_config(inst["pve_node"], inst["vmid"], pve_data)
            if "disk_gb" in changes and float(inst["disk_gb"]) > old_disk:
                delta = round(float(inst["disk_gb"]) - old_disk, 2)
                await client.lxc_resize(inst["pve_node"], inst["vmid"], disk="rootfs", size=f"+{delta}G")
        except Exception as e:  # noqa: BLE001
            db.add_event("warn", f"settings apply failed for {slug}: {e}")
    db.add_event("info", f"instance {slug} settings updated")
    return {"ok": True, "instance": inst}


@app.delete("/api/instances/{slug}")
async def remove_instance(slug: str):
    if not db.delete_instance(slug):
        raise HTTPException(404, "instance not found")
    return {"ok": True}


async def _power(slug: str, action: str):
    inst = db.get_instance(slug)
    if not inst:
        raise HTTPException(404, "instance not found")
    if not inst.get("vmid") or not inst.get("pve_node"):
        raise HTTPException(400, "instance has no vmid/pve_node")
    client = _client()
    if not client:
        raise HTTPException(503, "Proxmox API not configured (set pve_url, pve_token_id, pve_token_secret in settings)")
    try:
        if action == "start":
            await client.lxc_start(inst["pve_node"], inst["vmid"])
            db.update_instance_status(slug, "running")
        elif action == "stop":
            await client.lxc_stop(inst["pve_node"], inst["vmid"])
            db.update_instance_status(slug, "stopped")
        elif action == "reboot":
            await client._request("POST", f"/nodes/{inst['pve_node']}/lxc/{inst['vmid']}/status/reboot")
        else:
            raise HTTPException(400, "unknown action")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        db.add_event("warn", f"power {action} failed for {slug}: {e}")
        raise HTTPException(502, str(e)) from e
    db.add_event("info", f"instance {slug} {action}")
    return {"ok": True, "action": action}


@app.post("/api/instances/{slug}/start")
async def start_instance(slug: str):
    return await _power(slug, "start")


@app.post("/api/instances/{slug}/stop")
async def stop_instance(slug: str):
    return await _power(slug, "stop")


@app.post("/api/instances/{slug}/reboot")
async def reboot_instance(slug: str):
    return await _power(slug, "reboot")


@app.post("/api/instances/{slug}/backup")
async def backup_instance(slug: str):
    """Trigger a service backup via the app API and store the archive in the backup root."""
    inst = db.get_instance(slug)
    if not inst:
        raise HTTPException(404, "instance not found")
    svc = catalog.SERVICES.get(inst.get("app")) or {}
    arr_kind = svc.get("arr_kind")
    api_versions = {"sonarr": "v3", "radarr": "v3", "lidarr": "v1", "prowlarr": "v1"}
    if arr_kind not in api_versions:
        raise HTTPException(400, f"backup is not supported for {inst.get('app')} (supported: sonarr, radarr, lidarr, prowlarr)")
    cfg = inst.get("config") or {}
    api_key = (cfg.get("api_key") or "").strip()
    if not api_key:
        raise HTTPException(400, "set the service API key in the instance Edit settings first")
    ver = api_versions[arr_kind]
    port = svc.get("web_port")
    base = f"http://{inst['hostname']}:{port}"
    headers = {"X-Api-Key": api_key}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.get(f"{base}/api/{ver}/system/backup", headers=headers)
            r.raise_for_status()
            before = r.json() or []
            before_ids = {b.get("id") for b in before}
            r = await client.post(f"{base}/api/{ver}/command", headers=headers, json={"name": "Backup"})
            r.raise_for_status()
            fresh = []
            for _ in range(40):
                await asyncio.sleep(0.5)
                r = await client.get(f"{base}/api/{ver}/system/backup", headers=headers)
                r.raise_for_status()
                items = r.json() or []
                fresh = [b for b in items if b.get("id") not in before_ids]
                if fresh:
                    break
            if not fresh:
                raise HTTPException(504, "backup command did not produce a new backup in time")
            backup = max(fresh, key=lambda b: b.get("time") or "")
            dl_path = backup.get("path") or ""
            if not dl_path.startswith("/"):
                dl_path = "/" + dl_path
            dl = None
            for _ in range(30):
                dl = await client.get(f"{base}{dl_path}", headers=headers)
                if dl.status_code == 200 and dl.content:
                    break
                await asyncio.sleep(1)
            if dl is None:
                raise HTTPException(504, "backup download failed")
            dl.raise_for_status()
            content = dl.content
            filename = os.path.basename(backup.get("name") or dl_path.split("/")[-1])
            dest_dir = BACKUP_ROOT / slug
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / filename
            dest.write_bytes(content)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        db.add_event("warn", f"backup failed for {slug}: {e}")
        raise HTTPException(502, f"backup failed: {e}") from e
    result = {
        "slug": slug,
        "name": filename,
        "path": str(dest),
        "bytes": len(content),
        "time": backup.get("time"),
        "type": backup.get("type"),
    }
    db.add_event("info", f"backup created for {slug}: {filename} ({len(content)} bytes)")
    return {"ok": True, "backup": result}


@app.get("/api/instances/{slug}/status")
async def instance_status(slug: str):
    inst = db.get_instance(slug)
    if not inst:
        raise HTTPException(404, "instance not found")
    client = _client()
    if not client or not inst.get("vmid") or not inst.get("pve_node"):
        return {"configured": False, "status": inst.get("status")}
    try:
        st = await client.lxc_status(inst["pve_node"], inst["vmid"])
        return {"configured": True, "status": st.get("status"), "raw": st}
    except Exception as e:  # noqa: BLE001
        return {"configured": True, "error": str(e)}


@app.get("/api/library")
async def library_stats(refresh: bool = False):
    return await asyncio.to_thread(_library_stats, refresh)


@app.get("/api/backups")
async def list_backups():
    return {"backup_root": str(BACKUP_ROOT), "backups": _list_backups(), "files": _list_backup_files()}


@app.get("/api/backups/{slug}")
async def get_backup(slug: str):
    path = BACKUP_ROOT / slug
    stats = _dir_stats(path)
    return {"slug": slug, "exists": path.exists(), "path": str(path), **stats}


@app.get("/api/events")
async def list_events():
    return {"events": db.list_events()}


@app.get("/api/settings")
async def get_settings():
    return {
        "pve_url": _setting("pve_url", "CONTROLARR_PVE_URL", ""),
        "pve_node": _setting("pve_node", None, os.environ.get("CONTROLARR_PVE_NODE", "")),
        "domain": db.get_setting("domain", "lan"),
        "pve_token_id_set": bool(_setting("pve_token_id", "CONTROLARR_PVE_TOKEN_ID")),
        "pve_token_secret_set": bool(_setting("pve_token_secret", "CONTROLARR_PVE_TOKEN_SECRET")),
    }


class SettingsIn(BaseModel):
    pve_url: str | None = None
    pve_node: str | None = None
    domain: str | None = None
    pve_token_id: str | None = None
    pve_token_secret: str | None = None


@app.put("/api/settings")
async def put_settings(body: SettingsIn):
    for k, v in body.model_dump(exclude_none=True).items():
        db.set_setting(k, v)
    return await get_settings()


@app.get("/api/pve/nodes")
async def pve_nodes():
    """Cluster node list for the deploy host dropdown.

    With Proxmox API credentials (settings or CONTROLARR_PVE_* env) returns all
    cluster nodes from GET /nodes. Without credentials falls back to the node
    controlarr itself was installed on (CONTROLARR_PVE_NODE).
    """
    client = _client()
    if not client:
        return {"configured": False, "nodes": _fallback_nodes()}
    local = os.environ.get("CONTROLARR_PVE_NODE", "")
    try:
        raw = await client.nodes()
        nodes = []
        for n in raw or []:
            name = n.get("node")
            if not name:
                continue
            nodes.append({
                "node": name,
                "status": n.get("status"),
                "online": n.get("status") == "online",
                "local": name == local,
                "maxcpu": n.get("maxcpu"),
                "maxmem": n.get("maxmem"),
            })
        nodes.sort(key=lambda x: (not x.get("online"), x["node"]))
        return {"configured": True, "local_node": local or None, "nodes": nodes}
    except Exception as e:  # noqa: BLE001
        return {"configured": True, "error": str(e), "local_node": local or None, "nodes": _fallback_nodes()}


@app.get("/api/pve/status")
async def pve_status():
    client = _client()
    if not client:
        return {"configured": False, "nodes": _fallback_nodes(), "resources": []}
    try:
        nodes = await client.nodes()
        res = await client.cluster_resources()
        return {"configured": True, "nodes": nodes, "resources": res}
    except Exception as e:  # noqa: BLE001
        return {"configured": True, "error": str(e), "nodes": _fallback_nodes(), "resources": []}


if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/")
async def index():
    index_file = WEB_DIR / "index.html"
    if not index_file.exists():
        return {"message": "controlarr API is running; web UI not installed"}
    return FileResponse(index_file)
