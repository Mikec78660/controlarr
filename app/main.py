import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import catalog, db
from .proxmox import ProxmoxClient

WEB_DIR = Path(os.environ.get("WEB_DIR", Path(__file__).resolve().parent.parent / "web"))

app = FastAPI(title="controlarr", version="0.1.0")
db.init()


class InstanceIn(BaseModel):
    slug: str
    app: str
    hostname: str | None = None
    pve_node: str | None = None
    vmid: int | None = None
    status: str = "planned"
    config: dict = {}


@app.get("/api/health")
async def health():
    return {"ok": True, "service": "controlarr", "version": app.version, "backup_root": os.environ.get("CONTROLARR_BACKUP_ROOT", "/backups")}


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
    payload = body.model_dump()
    payload["hostname"] = body.hostname or f"{body.slug}.lan"
    db.save_instance(payload)
    db.add_event("info", f"instance {body.slug} saved ({body.status})")
    return {"ok": True, "instance": payload}


@app.delete("/api/instances/{slug}")
async def remove_instance(slug: str):
    if not db.delete_instance(slug):
        raise HTTPException(404, "instance not found")
    return {"ok": True}


@app.get("/api/settings")
async def get_settings():
    return {
        "pve_url": db.get_setting("pve_url", ""),
        "pve_node": db.get_setting("pve_node", ""),
        "domain": db.get_setting("domain", "lan"),
        "pve_token_id_set": bool(db.get_setting("pve_token_id")),
        "pve_token_secret_set": bool(db.get_setting("pve_token_secret")),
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


@app.get("/api/pve/status")
async def pve_status():
    url = db.get_setting("pve_url")
    tid = db.get_setting("pve_token_id")
    sec = db.get_setting("pve_token_secret")
    if not (url and tid and sec):
        return {"configured": False, "nodes": [], "resources": []}
    client = ProxmoxClient(url, tid, sec)
    try:
        nodes = await client.nodes()
        res = await client.cluster_resources()
        return {"configured": True, "nodes": nodes, "resources": res}
    except Exception as e:  # noqa: BLE001
        return {"configured": True, "error": str(e), "nodes": [], "resources": []}


if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/")
async def index():
    index_file = WEB_DIR / "index.html"
    if not index_file.exists():
        return {"message": "controlarr API is running; web UI not installed"}
    return FileResponse(index_file)
