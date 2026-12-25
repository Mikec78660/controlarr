import asyncio
import base64
import hashlib
import os
import secrets
import shlex
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import autoconfig, catalog, db
from .proxmox import ProxmoxClient

WEB_DIR = Path(os.environ.get("WEB_DIR", Path(__file__).resolve().parent.parent / "web"))
BACKUP_ROOT = Path(os.environ.get("CONTROLARR_BACKUP_ROOT", "/backups"))
MEDIA_ROOT = Path(os.environ.get("CONTROLARR_MEDIA_ROOT", "/Media"))
AUTOGROW_INTERVAL = int(os.environ.get("CONTROLARR_AUTOGROW_INTERVAL", "300"))
TEMPLATE_STORAGE = os.environ.get("CONTROLARR_TEMPLATE_STORAGE", "local")
_DEPLOYING: set[str] = set()


def _log(level: str, message: str):
    """Write an action to the controlarr events log (and container stdout)."""
    db.add_event(level, message)
    print(f"[{level}] {message}", flush=True)


def _setting(name, env_name=None, default=None):
    val = db.get_setting(name)
    if val:
        return val
    if env_name:
        env_val = os.environ.get(env_name)
        if env_val:
            return env_val
    return default


def _host_media_root() -> str:
    return _setting("host_media_root", "CONTROLARR_HOST_MEDIA_ROOT", "/mnt/storage/dev-media")


def _host_scratch_root() -> str:
    return _setting("host_scratch_root", "CONTROLARR_HOST_SCRATCH_ROOT", "/mnt/storage/dev-scratch")


def _host_backup_root() -> str:
    return _setting("host_backup_root", "CONTROLARR_HOST_BACKUP_ROOT", "/mnt/storage/controlarr-backups")


def _webui_url(inst: dict) -> str | None:
    """Public web UI URL for an instance, when the service catalog defines a port."""
    svc = catalog.SERVICES.get(inst.get("app")) or {}
    port = svc.get("web_port")
    if not port:
        return None
    host = (inst.get("hostname") or f"{inst.get('slug')}.lan").strip().rstrip("/")
    return f"http://{host}:{port}"


_QBT_WEBUI_INIT = r'''import os
import pathlib
import sys

conf = pathlib.Path(os.environ.get("CONTROLARR_QBT_CONF", "/config/qBittorrent/qBittorrent.conf"))
migration = os.environ.get("CONTROLARR_QBT_MIGRATION", "12")
save_path = os.environ.get("CONTROLARR_QBT_SAVE_PATH", "/downloads")
temp_path = os.environ.get("CONTROLARR_QBT_TEMP_PATH", "/downloads/incomplete")
temp_enabled = os.environ.get("CONTROLARR_QBT_TEMP_ENABLED", "").lower() == "true"
webui_port = os.environ.get("QBT_WEBUI_PORT") or os.environ.get("WEBUI_PORT") or "8080"
user = os.environ.get("CONTROLARR_WEBUI_USER", "").strip()
hash_value = os.environ.get("CONTROLARR_WEBUI_HASH", "").strip()
if not user or not hash_value:
    sys.exit(0)
marker = pathlib.Path("/config/.controlarr-webui")
sig = user + ":" + hash_value
conf.parent.mkdir(parents=True, exist_ok=True)
if conf.exists():
    try:
        if marker.read_text().strip() == sig:
            sys.exit(0)
    except OSError:
        pass
else:
    conf.write_text(
        "[LegalNotice]\nAccepted=true\n\n"
        "[Meta]\nMigrationVersion=" + migration + "\n\n"
        "[BitTorrent]\n"
        "Session\\DefaultSavePath=" + save_path + "\n"
        "Session\\Port=6881\n"
        "Session\\TempPath=" + temp_path + "\n"
        + ("Session\\TempPathEnabled=true\n" if temp_enabled else "")
        + "\n[WebUI]\n"
        "Address=*\n"
        "ServerDomains=*\n"
        "Port=" + webui_port + "\n"
    )
text = conf.read_text()
lines = text.splitlines()
out = []
section = ""
for line in lines:
    s = line.strip()
    if s.startswith("[") and s.endswith("]"):
        section = s[1:-1].strip()
    if section == "WebUI" and (s.startswith("Username=") or s.startswith("Password_PBKDF2=")):
        continue
    if section == "Preferences" and s.startswith("WebUI\\Username="):
        out.append("WebUI\\Username=" + user)
        continue
    if section == "Preferences" and s.startswith("WebUI\\Password_PBKDF2="):
        out.append('WebUI\\Password_PBKDF2="@ByteArray(' + hash_value + ')"')
        continue
    out.append(line)
text = "\n".join(out).rstrip() + "\n"
if "[WebUI]" not in text:
    text += "\n[WebUI]\n"
lines = text.splitlines()
out = []
in_webui = False
added = False
for line in lines:
    s = line.strip()
    if s.startswith("[") and s.endswith("]"):
        if in_webui and not added:
            out.append("Username=" + user)
            out.append('Password_PBKDF2="@ByteArray(' + hash_value + ')"')
            added = True
        in_webui = s == "[WebUI]"
    out.append(line)
if in_webui and not added:
    out.append("Username=" + user)
    out.append('Password_PBKDF2="@ByteArray(' + hash_value + ')"')
    added = True
conf.write_text("\n".join(out) + "\n")
try:
    conf.chmod(0o600)
except OSError:
    pass
marker.write_text(sig + "\n")
try:
    marker.chmod(0o600)
except OSError:
    pass
'''


def _pbkdf2_hash(password: str) -> str:
    """qBittorrent-compatible PBKDF2-SHA512 hash, stored as base64(salt):base64(key)."""
    salt = secrets.token_bytes(16)
    key = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, 100000, 64)
    return f"{base64.b64encode(salt).decode()}:{base64.b64encode(key).decode()}"


def _qbt_profile(inst: dict) -> dict[str, str]:
    """Runtime layout differences between LinuxServer and official qBittorrent images."""
    svc = catalog.SERVICES.get(inst.get("app")) or {}
    if svc.get("qbt_variant") == "official":
        return {
            "conf": "/config/qBittorrent/config/qBittorrent.conf",
            "migration": "9999",
            "save_path": "/downloads",
            "temp_path": "/downloads/temp",
            "temp_enabled": "true",
            "exec": "/sbin/tini -g -- /entrypoint.sh",
        }
    return {
        "conf": "/config/qBittorrent/qBittorrent.conf",
        "migration": "12",
        "save_path": "/downloads",
        "temp_path": "/downloads/incomplete",
        "temp_enabled": "false",
        "exec": "/init",
    }


def _qbt_entrypoint(inst: dict) -> str:
    blob = base64.b64encode(_QBT_WEBUI_INIT.encode()).decode()
    profile = _qbt_profile(inst)
    return f"/bin/sh -c 'echo {blob} | base64 -d | python3 -; exec {profile['exec']}'"


def _default_webui_username() -> str:
    return (_setting("webui_default_username", "CONTROLARR_WEBUI_USERNAME", "admin") or "admin").strip() or "admin"


def _webui_credentials(inst: dict) -> tuple[str, str, str]:
    """Return (username, pbkdf2_hash, source); hash is empty when not configured."""
    cfg = inst.get("config") or {}
    username = (cfg.get("webui_username") or "").strip() or _default_webui_username()
    instance_hash = (cfg.get("webui_password_hash") or "").strip()
    if instance_hash:
        return username, instance_hash, "instance"
    default_hash = (_setting("webui_default_password_hash", "CONTROLARR_WEBUI_PASSWORD_HASH", "") or "").strip()
    if default_hash:
        return username, default_hash, "default"
    return username, "", ""


def _qbt_config_env(inst: dict) -> tuple[dict[str, str], str | None]:
    username, hash_value, _source = _webui_credentials(inst)
    if not hash_value:
        return {}, None
    profile = _qbt_profile(inst)
    return (
        {
            "CONTROLARR_WEBUI_USER": username,
            "CONTROLARR_WEBUI_HASH": hash_value,
            "CONTROLARR_QBT_CONF": profile["conf"],
            "CONTROLARR_QBT_MIGRATION": profile["migration"],
            "CONTROLARR_QBT_SAVE_PATH": profile["save_path"],
            "CONTROLARR_QBT_TEMP_PATH": profile["temp_path"],
            "CONTROLARR_QBT_TEMP_ENABLED": profile["temp_enabled"],
        },
        _qbt_entrypoint(inst),
    )


def _ensure_setup_token(inst: dict, env_name: str | None = None) -> str:
    """Return a per-instance first-run setup token, generating and persisting one if needed."""
    if not env_name:
        return ""
    cfg = dict(inst.get("config") or {})
    token = str(cfg.get("setup_token") or "").strip()
    if len(token) < 16:
        token = secrets.token_urlsafe(24)
        cfg["setup_token"] = token
        inst["config"] = cfg
        if inst.get("slug"):
            db.save_instance(inst)
    return token


def _public_instance(inst: dict) -> dict:
    """Instance payload safe for the dashboard: never return credential hashes."""
    out = dict(inst)
    cfg = dict(out.get("config") or {})
    pwd_hash = cfg.pop("webui_password_hash", None)
    cfg.pop("webui_password", None)
    cfg.pop("webui_password_secret", None)
    out["config"] = cfg
    out["webui_password_set"] = bool(pwd_hash)
    out["webui_username"] = cfg.get("webui_username") or _default_webui_username()
    return out


def _consume_webui_secrets(incoming: dict | None, existing: dict | None = None) -> dict:
    """Store WebUI passwords as PBKDF2 hashes and drop the plaintext field."""
    cfg = dict(existing or {})
    data = dict(incoming or {})
    if "webui_username" in data:
        username = str(data.pop("webui_username") or "").strip()
        if username:
            cfg["webui_username"] = username
        else:
            cfg.pop("webui_username", None)
    data.pop("webui_password_secret", None)
    password = data.pop("webui_password", None)
    if password:
        cfg["webui_password_hash"] = _pbkdf2_hash(str(password))
        # Needed for service-to-service setup (qBittorrent download client credentials);
        # hidden from all public API responses.
        cfg["webui_password_secret"] = str(password)
    cfg.update(data)
    return cfg


async def _apply_qbt_webui_credentials(client: ProxmoxClient, node: str, vmid: int, inst: dict, base_env: dict | None = None) -> bool:
    """Write qBittorrent WebUI credentials into CT env/entrypoint for the next boot."""
    additions, entrypoint = _qbt_config_env(inst)
    if not entrypoint:
        return False
    username = additions.get("CONTROLARR_WEBUI_USER", "")
    try:
        cur = await client.lxc_config(node, vmid)
        env_pairs: dict[str, str] = {}
        for part in str(cur.get("env") or "").split("\0"):
            if "=" in part:
                k, v = part.split("=", 1)
                env_pairs[k] = v
        for k, v in (base_env or {}).items():
            env_pairs[str(k)] = str(v)
        env_pairs.update(additions)
        update = {
            "env": "\0".join(f"{k}={v}" for k, v in env_pairs.items()),
            "entrypoint": entrypoint,
        }
        upid = await client.lxc_update_config(node, vmid, update)
        if isinstance(upid, str) and upid.startswith("UPID"):
            await client.wait_task(node, upid, timeout=180)
        _log("info", f"{inst.get('slug', vmid)}: qBittorrent WebUI credentials staged for user {username}")
        return True
    except Exception as e:  # noqa: BLE001
        _log("error", f"{inst.get('slug', vmid)}: failed to stage qBittorrent WebUI credentials: {e}")
        return False


async def _deploy_instance(slug: str):
    """Provision an LXC from the service OCI image through the Proxmox API."""
    try:
        inst = db.get_instance(slug)
        if not inst:
            return
        svc = catalog.SERVICES.get(inst["app"]) or {}
        client = _client()
        node = inst.get("pve_node") or _local_node()
        if not client:
            raise RuntimeError("Proxmox API not configured (set pve_url and API token in Settings)")
        if not node:
            raise RuntimeError("no Proxmox node selected")
        if svc.get("webui_auth") == "qbittorrent" and not _qbt_config_env(inst)[1]:
            raise RuntimeError(
                "qBittorrent requires a WebUI password: enter one on the instance/deploy form "
                "or set a default WebUI password in Settings"
            )
        if inst.get("status") != "deploying":
            inst["status"] = "deploying"
            db.save_instance(inst)
        _log("info", f"deploy {slug}: started ({inst['app']}) on node {node}")

        # 1. Make sure the OCI template is on the target node.
        filename = f"{slug}_oci.tar"
        template_present = False
        try:
            content = await client._get(
                f"/nodes/{node}/storage/{TEMPLATE_STORAGE}/content?content=vztmpl"
            )
            for c in content or []:
                if str(c.get("volid", "")).endswith("/" + filename) or c.get("volname") == filename:
                    template_present = True
                    break
        except Exception as e:  # noqa: BLE001
            _log("warn", f"deploy {slug}: template list failed on {node}: {e}")

        if template_present:
            _log("info", f"deploy {slug}: template {filename} already on {node}")
        else:
            local_tar = Path("/tmp") / filename
            try:
                if svc.get("oci_tar_url"):
                    _log("info", f"deploy {slug}: downloading OCI archive {svc['oci_tar_url']}")
                    async with httpx.AsyncClient(timeout=900, follow_redirects=True) as hc:
                        async with hc.stream("GET", svc["oci_tar_url"]) as r:
                            r.raise_for_status()
                            with open(local_tar, "wb") as fh:
                                async for chunk in r.aiter_bytes():
                                    fh.write(chunk)
                else:
                    image = svc.get("oci_image")
                    if not image:
                        raise RuntimeError(f"service {inst['app']} has no oci_image")
                    _log("info", f"deploy {slug}: pulling {image} with skopeo")
                    proc = await asyncio.create_subprocess_exec(
                        "skopeo", "copy", f"docker://{image}", f"oci-archive:{local_tar}",
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    )
                    _out, err = await proc.communicate()
                    if proc.returncode != 0:
                        raise RuntimeError(f"skopeo failed: {err.decode(errors='replace')[-800:]}")
                size_mb = local_tar.stat().st_size / 1048576
                _log("info", f"deploy {slug}: uploading {filename} ({size_mb:.1f} MB) to {node}:{TEMPLATE_STORAGE}")
                upid = await client.upload_vztmpl(node, TEMPLATE_STORAGE, filename, str(local_tar))
                await client.wait_task(node, upid, timeout=900)
                _log("info", f"deploy {slug}: template uploaded on {node}")
            finally:
                try:
                    local_tar.unlink()
                except OSError:
                    pass

        # 2. Pick a rootfs storage that supports container volumes.
        storage = "local-lvm"
        try:
            storages = await client._get(f"/nodes/{node}/storage")
            candidates = []
            for s in storages or []:
                content_types = str(s.get("content", "")).split(",")
                if "rootdir" in content_types and s.get("active", 1):
                    candidates.append(s.get("storage"))
            if candidates:
                for pref in ("local-lvm", "local-zfs", "ocilocal"):
                    if pref in candidates:
                        storage = pref
                        break
                else:
                    storage = candidates[0]
        except Exception as e:  # noqa: BLE001
            _log("warn", f"deploy {slug}: storage lookup failed, using {storage}: {e}")

        # 3. Create the container.
        if inst.get("vmid"):
            vmid = int(inst["vmid"])
        else:
            vmid = int(await client.next_id())
        _log("info", f"deploy {slug}: creating LXC {vmid} from {filename} ({inst['disk_gb']}G on {storage})")
        create_data = {
            "vmid": vmid,
            "ostemplate": f"{TEMPLATE_STORAGE}:vztmpl/{filename}",
            "hostname": (inst.get("hostname") or f"{slug}.lan").removesuffix(".lan"),
            "cores": int(inst.get("cores") or 1),
            "memory": int(inst.get("memory_mb") or 512),
            "swap": 512,
            "rootfs": f"{storage}:{inst.get('disk_gb') or 4}",
            "net0": "name=eth0,bridge=vmbr0,ip=dhcp,host-managed=1",
            "unprivileged": 1,
            "onboot": 1,
        }
        upid = await client.lxc_create(node, create_data)
        await client.wait_task(node, upid, timeout=300)
        inst = db.get_instance(slug) or inst
        inst["vmid"] = vmid
        inst["pve_node"] = node
        db.save_instance(inst)
        _log("info", f"deploy {slug}: LXC {vmid} created")

        # 4. Configure runtime environment + Proxmox notes (API token is fine).
        cfg_data: dict[str, Any] = {}
        media = _host_media_root()
        scratch = _host_scratch_root()
        backups = _host_backup_root()
        mount_cfg = {
            "mp0": f"{media}/Movies,mp=/Media/Movies",
            "mp1": f"{media}/TV,mp=/Media/TV",
            "mp2": f"{media}/Music,mp=/Media/Music",
            "mp3": f"{scratch},mp=/Scratch",
            "mp4": f"{backups},mp=/Backups",
            "mp5": f"{media}/Books,mp=/Media/Books",
        }
        try:
            cur = await client.lxc_config(node, vmid)
            # Some OCI images (e.g. postgres) declare a bare Entrypoint such as
            # "docker-entrypoint.sh". PVE copies that string verbatim; LXC then
            # fails to exec it because it is not an absolute path. Wrap it so
            # the container's PATH resolves the binary.
            raw_entrypoint = str(svc.get("entrypoint") or cur.get("entrypoint") or "").strip()
            if raw_entrypoint and not raw_entrypoint.startswith("/"):
                cfg_data["entrypoint"] = "/bin/sh -c " + shlex.quote("exec " + raw_entrypoint)
            env_pairs: dict[str, str] = {}
            for part in str(cur.get("env") or "").split("\0"):
                if "=" in part:
                    k, v = part.split("=", 1)
                    env_pairs[k] = v
            for k, v in (svc.get("env") or {}).items():
                env_pairs[str(k)] = str(v)
            if inst.get("app") == "bitmagnet":
                db_insts = [
                    x for x in db.list_instances()
                    if x.get("app") == "bitmagnet-db" and x.get("slug") != slug
                ]
                if db_insts:
                    dev_slug = str(slug).endswith("-dev")
                    same = [x for x in db_insts if str(x.get("slug", "")).endswith("-dev") == dev_slug]
                    db_inst = (same or db_insts)[0]
                    env_pairs["POSTGRES_HOST"] = db_inst.get("hostname") or f"{db_inst['slug']}.lan"
            if svc.get("webui_auth") == "qbittorrent":
                qbt_env, qbt_entrypoint = _qbt_config_env(inst)
                if qbt_entrypoint:
                    env_pairs.update(qbt_env)
                    cfg_data["entrypoint"] = qbt_entrypoint
            setup_env = svc.get("setup_token_env")
            if setup_env:
                env_pairs[str(setup_env)] = _ensure_setup_token(inst, str(setup_env))
            if env_pairs:
                cfg_data["env"] = "\0".join(f"{k}={v}" for k, v in env_pairs.items())
        except Exception as e:  # noqa: BLE001
            _log("warn", f"deploy {slug}: could not read existing OCI env: {e}")
            fallback_env = {str(k): str(v) for k, v in (svc.get("env") or {}).items()}
            if svc.get("webui_auth") == "qbittorrent":
                qbt_env, qbt_entrypoint = _qbt_config_env(inst)
                if qbt_entrypoint:
                    fallback_env.update(qbt_env)
                    cfg_data["entrypoint"] = qbt_entrypoint
            setup_env = svc.get("setup_token_env")
            if setup_env:
                fallback_env[str(setup_env)] = _ensure_setup_token(inst, str(setup_env))
            if fallback_env:
                cfg_data["env"] = "\0".join(f"{k}={v}" for k, v in fallback_env.items())
        web_url = _webui_url(inst)
        if web_url:
            cfg_data["description"] = f"{svc.get('name', inst.get('app'))}: {web_url}"
        if cfg_data:
            try:
                upid = await client.lxc_update_config(node, vmid, cfg_data)
                if isinstance(upid, str) and upid.startswith("UPID"):
                    await client.wait_task(node, upid, timeout=180)
                _log("info", f"deploy {slug}: environment and Proxmox notes configured")
            except Exception as e:  # noqa: BLE001
                _log("warn", f"deploy {slug}: environment/notes apply warning: {e}")
        # Host bind mounts are only allowed for a root@pam password ticket on PVE;
        # API tokens (root@pam!token) get 403 even with full permissions.
        try:
            upid = await client.lxc_update_config(node, vmid, mount_cfg)
            if isinstance(upid, str) and upid.startswith("UPID"):
                await client.wait_task(node, upid, timeout=180)
            _log("info", f"deploy {slug}: mounts configured: " + ", ".join(f"{k}={v}" for k, v in mount_cfg.items()))
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            mount_desc = ", ".join(f"{k}={v}" for k, v in mount_cfg.items())
            if "root@pam" in msg or "403" in msg or "only allowed for root" in msg:
                _log(
                    "error",
                    f"deploy {slug}: mounts not applied — Proxmox requires the root@pam password ticket for bind mounts; "
                    f"set 'Proxmox root@pam password' on the top-bar Settings page (not the per-instance Settings dialog). Tried: {mount_desc}. Error: {e}",
                )
            else:
                _log("warn", f"deploy {slug}: mounts config failed: {e}")
        if svc.get("needs_gpu"):
            gpu_cfg = {}
            for idx, dev in enumerate([
                "/dev/dri", "/dev/nvidiactl", "/dev/nvidia0",
                "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools", "/dev/nvidia-modeset",
            ]):
                gpu_cfg[f"dev{idx}"] = dev
            try:
                upid = await client.lxc_update_config(node, vmid, gpu_cfg)
                if isinstance(upid, str) and upid.startswith("UPID"):
                    await client.wait_task(node, upid, timeout=180)
                _log("info", f"deploy {slug}: GPU devices passed through")
            except Exception as e:  # noqa: BLE001
                _log("warn", f"deploy {slug}: GPU passthrough config failed: {e}")

        # 5. Start the container.
        _log("info", f"deploy {slug}: starting LXC {vmid}")
        upid = await client.lxc_start(node, vmid)
        await client.wait_task(node, upid, timeout=300)
        inst = db.get_instance(slug) or inst
        inst["vmid"] = vmid
        inst["pve_node"] = node
        inst["status"] = "running"
        db.save_instance(inst)
        _log("info", f"deploy {slug}: complete — CT {vmid} running on {node}")
        autoconfig.schedule(reason=f"deploy {slug}", wait_slug=slug)
    except Exception as e:  # noqa: BLE001
        _log("error", f"deploy {slug} failed: {e}")
        inst = db.get_instance(slug)
        if inst:
            inst["status"] = "error"
            db.save_instance(inst)
    finally:
        _DEPLOYING.discard(slug)


def _start_deploy(slug: str):
    if slug in _DEPLOYING:
        return False
    _DEPLOYING.add(slug)
    asyncio.create_task(_deploy_instance(slug))
    return True


async def _sync_instance_statuses(instances: list[dict]) -> list[dict]:
    """Refresh instance existence/state from Proxmox without blocking the UI."""
    client = _client()
    if not client:
        for inst in instances:
            inst["exists"] = bool(inst.get("vmid"))
        return instances
    try:
        resources = await client.cluster_resources()
    except Exception:  # noqa: BLE001
        for inst in instances:
            inst["exists"] = bool(inst.get("vmid"))
        return instances
    by_vmid: dict[int, dict] = {}
    by_name: dict[str, dict] = {}
    for r in resources or []:
        if r.get("type") != "lxc":
            continue
        try:
            vm = int(r.get("vmid"))
        except (TypeError, ValueError):
            continue
        by_vmid[vm] = r
        if r.get("name"):
            by_name[str(r["name"])] = r
    for inst in instances:
        if inst.get("status") == "deploying":
            inst["exists"] = bool(inst.get("vmid"))
            continue
        vmid = inst.get("vmid")
        res = by_vmid.get(int(vmid)) if vmid else None
        # Adopt an existing CT by container name if the DB record lost its vmid.
        if not res and not vmid:
            short = (inst.get("hostname") or "").removesuffix(".lan")
            match = by_name.get(inst["slug"]) or (by_name.get(short) if short else None)
            if match:
                res = match
                vmid = int(match["vmid"])
                inst["vmid"] = vmid
                inst["pve_node"] = match.get("node") or inst.get("pve_node")
                db.save_instance(inst)
                _log("info", f"instance {inst['slug']}: linked existing LXC {vmid} on {inst['pve_node']}")
        old = inst.get("status")
        if not vmid:
            inst["exists"] = False
            inst.setdefault("status", "planned")
            continue
        if not res:
            live = "missing"
            inst["exists"] = False
        else:
            inst["exists"] = True
            live = "running" if res.get("status") == "running" else "stopped"
            if res.get("node"):
                inst["pve_node"] = res.get("node")
        inst["status"] = live
        if live != old:
            db.update_instance_status(inst["slug"], live)
            _log("info" if live == "running" else "warn", f"instance {inst['slug']} status: {old} -> {live}")
    return instances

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


def _client():
    url = _setting("pve_url", "CONTROLARR_PVE_URL")
    tid = _setting("pve_token_id", "CONTROLARR_PVE_TOKEN_ID")
    sec = _setting("pve_token_secret", "CONTROLARR_PVE_TOKEN_SECRET")
    root_pw = _setting("pve_root_password", "CONTROLARR_PVE_ROOT_PASSWORD")
    if not (url and (root_pw or (tid and sec))):
        return None
    return ProxmoxClient(url, tid or "", sec or "", root_password=root_pw or None)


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
    deploy: bool | None = None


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
    instances = await _sync_instance_statuses(db.list_instances())
    public = []
    for inst in instances:
        inst["web_url"] = _webui_url(inst)
        public.append(_public_instance(inst))
    return {"instances": public}


@app.post("/api/instances")
async def upsert_instance(body: InstanceIn):
    if body.app not in catalog.SERVICES:
        raise HTTPException(400, f"unknown app {body.app}")
    svc = catalog.SERVICES[body.app]
    existing = db.get_instance(body.slug)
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
    payload["pve_node"] = body.pve_node or _local_node() or None
    payload["config"] = _consume_webui_secrets(
        body.config,
        (existing or {}).get("config") if existing else None,
    )
    if svc.get("setup_token_env"):
        payload["config"]["setup_token"] = payload["config"].get("setup_token") or ""
        _ensure_setup_token(payload, str(svc.get("setup_token_env")))
    want_deploy = body.deploy is True
    if want_deploy and not payload.get("vmid"):
        payload["status"] = "deploying"
    db.save_instance(payload)
    _log("info", f"instance {body.slug} saved ({payload['status']}, restore={payload['restore_from_backup']})")
    if want_deploy:
        if _start_deploy(body.slug):
            _log("info", f"deploy {body.slug}: queued on node {payload.get('pve_node')}")
        saved = db.get_instance(body.slug)
        return {"ok": True, "instance": _public_instance(saved) if saved else None, "deploying": True}
    return {"ok": True, "instance": _public_instance(db.get_instance(body.slug) or payload)}


@app.post("/api/instances/{slug}/deploy")
async def deploy_instance(slug: str):
    inst = db.get_instance(slug)
    if not inst:
        raise HTTPException(404, "instance not found")
    if inst.get("status") == "deploying" or slug in _DEPLOYING:
        return {"ok": True, "deploying": True}
    if inst.get("vmid") and inst.get("status") in ("running", "stopped"):
        raise HTTPException(400, f"LXC {inst['vmid']} already exists for {slug}")
    inst["status"] = "deploying"
    if not inst.get("pve_node"):
        inst["pve_node"] = _local_node() or None
    db.save_instance(inst)
    _log("info", f"deploy {slug}: queued on node {inst.get('pve_node')}")
    _start_deploy(slug)
    return {"ok": True, "deploying": True, "instance": _public_instance(db.get_instance(slug) or {})}


@app.get("/api/instances/{slug}")
async def get_instance(slug: str):
    inst = db.get_instance(slug)
    if not inst:
        raise HTTPException(404, "instance not found")
    inst["web_url"] = _webui_url(inst)
    return {"instance": _public_instance(inst)}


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
    incoming_cfg = dict(changes.get("config") or {})
    webui_changed = any(k in incoming_cfg for k in ("webui_username", "webui_password"))
    svc = catalog.SERVICES.get(inst.get("app")) or {}
    setup_env = svc.get("setup_token_env")
    if "config" in changes:
        inst["config"] = _consume_webui_secrets(changes.pop("config"), inst.get("config") or {})
    for k, v in changes.items():
        inst[k] = v
    if setup_env:
        _ensure_setup_token(inst, str(setup_env))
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
            svc = catalog.SERVICES.get(inst.get("app")) or {}
            if webui_changed and svc.get("webui_auth") == "qbittorrent":
                if await _apply_qbt_webui_credentials(client, inst["pve_node"], int(inst["vmid"]), inst):
                    db.add_event("info", f"{slug}: WebUI credentials staged; reboot the instance to apply")
            if setup_env:
                token = _ensure_setup_token(inst, str(setup_env))
                if token:
                    cur = await client.lxc_config(inst["pve_node"], int(inst["vmid"]))
                    env_pairs: dict[str, str] = {}
                    for part in str(cur.get("env") or "").split("\0"):
                        if "=" in part:
                            k, v = part.split("=", 1)
                            env_pairs[k] = v
                    if env_pairs.get(str(setup_env)) != token:
                        env_pairs[str(setup_env)] = token
                        upid = await client.lxc_update_config(
                            inst["pve_node"],
                            int(inst["vmid"]),
                            {"env": "\0".join(f"{k}={v}" for k, v in env_pairs.items())},
                        )
                        if isinstance(upid, str) and upid.startswith("UPID"):
                            await client.wait_task(inst["pve_node"], upid, timeout=180)
                        db.add_event("info", f"{slug}: first-run setup token staged; reboot the instance to apply")
        except Exception as e:  # noqa: BLE001
            db.add_event("warn", f"settings apply failed for {slug}: {e}")
    svc = catalog.SERVICES.get(inst.get("app")) or {}
    if svc.get("webui_auth") == "qbittorrent" and not webui_changed and "default_download_client" in incoming_cfg:
        autoconfig.schedule(reason=f"settings {slug}")
    db.add_event("info", f"instance {slug} settings updated")
    return {"ok": True, "instance": _public_instance(inst)}


@app.delete("/api/instances/{slug}")
async def remove_instance(slug: str):
    inst = db.get_instance(slug)
    if not inst:
        raise HTTPException(404, "instance not found")
    vmid = inst.get("vmid")
    node = inst.get("pve_node") or (_local_node() if vmid else None)
    lxc_deleted = False
    if vmid and node:
        client = _client()
        if not client:
            _log("error", f"remove {slug}: Proxmox API not configured; refusing to remove dashboard entry while LXC {vmid} exists")
            raise HTTPException(503, "Proxmox API not configured; cannot delete LXC " + str(vmid))
        try:
            exists = True
            try:
                await client.lxc_status(node, vmid)
            except httpx.HTTPStatusError as e:
                body = (e.response.text or "").lower()
                if e.response.status_code == 404 or "does not exist" in body or "no such" in body:
                    exists = False
                else:
                    raise
            if exists:
                upid = await client.lxc_delete(node, vmid, purge=True, force=True)
                if isinstance(upid, str) and upid.startswith("UPID"):
                    await client.wait_task(node, upid, timeout=180)
                lxc_deleted = True
                _log("info", f"remove {slug}: LXC {vmid} deleted from {node}")
            else:
                _log("warn", f"remove {slug}: LXC {vmid} no longer exists on {node}")
        except Exception as e:  # noqa: BLE001
            _log("error", f"remove {slug}: failed to delete LXC {vmid} on {node}: {e}")
            raise HTTPException(502, f"failed to delete LXC {vmid}: {e}") from e
    if not db.delete_instance(slug):
        raise HTTPException(404, "instance not found")
    suffix = " (LXC deleted)" if lxc_deleted else " (no LXC linked)"
    _log("info", f"instance {slug} removed from controlarr{suffix}")
    return {"ok": True, "lxc_deleted": lxc_deleted}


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
    svc = catalog.SERVICES.get(inst.get("app")) or {}
    if action in ("start", "reboot") and (
        svc.get("arr_kind") or svc.get("webui_auth") in ("qbittorrent", "bazarr")
    ):
        autoconfig.schedule(reason=f"{action} {slug}", wait_slug=slug)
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


async def _backup_bazarr(inst: dict, svc: dict) -> dict:
    """Create a Bazarr backup via its API and keep the archive in the shared backup store."""
    slug = inst["slug"]
    cfg = inst.get("config") or {}
    api_key = (cfg.get("api_key") or "").strip()
    if not api_key:
        raise HTTPException(400, "set the service API key in the instance Edit settings first")
    base = f"http://{inst['hostname']}:{svc.get('web_port')}"
    headers = {"X-API-KEY": api_key}
    dest_dir = BACKUP_ROOT / slug
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(dest_dir, 0o777)
    except OSError:
        pass
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            # Ensure Bazarr writes into the bind mount visible to controlarr and the service.
            sr = await client.post(
                f"{base}/api/system/settings",
                headers=headers,
                data={"settings-backup-folder": f"/Backups/{slug}"},
            )
            if sr.status_code >= 400:
                _log("warn", f"backup {slug}: could not set Bazarr backup folder: HTTP {sr.status_code} {sr.text[:200]}")
            r = await client.get(f"{base}/api/system/backups", headers=headers)
            r.raise_for_status()
            payload = r.json() or {}
            items = payload.get("data") if isinstance(payload, dict) else payload
            before_names = {
                str(b.get("filename") or "")
                for b in (items or [])
                if isinstance(b, dict)
            }
            r = await client.post(f"{base}/api/system/backups", headers=headers)
            r.raise_for_status()
            fresh: list[dict] = []
            for _ in range(60):
                await asyncio.sleep(0.5)
                r = await client.get(f"{base}/api/system/backups", headers=headers)
                r.raise_for_status()
                payload = r.json() or {}
                items = payload.get("data") if isinstance(payload, dict) else payload
                fresh = [
                    b for b in (items or [])
                    if isinstance(b, dict) and str(b.get("filename") or "") not in before_names
                ]
                if fresh:
                    break
            if not fresh:
                raise HTTPException(504, "backup command did not produce a new backup in time")
            backup = max(fresh, key=lambda b: str(b.get("filename") or ""))
            filename = os.path.basename(str(backup.get("filename") or ""))
            if not filename:
                raise HTTPException(502, "Bazarr returned a backup without a filename")
            dest = dest_dir / filename
            for _ in range(20):
                if dest.exists() and dest.stat().st_size > 0:
                    break
                await asyncio.sleep(0.5)
            content = b""
            if dest.exists() and dest.stat().st_size > 0:
                content = dest.read_bytes()
            else:
                dl = None
                for dl_path in (
                    f"/system/backup/download/{filename}",
                    f"/api/system/backup/download/{filename}",
                ):
                    dl = await client.get(f"{base}{dl_path}", headers=headers)
                    if dl.status_code == 200 and dl.content:
                        break
                if dl is None or dl.status_code != 200 or not dl.content:
                    raise HTTPException(
                        502, f"Bazarr backup {filename} not found in shared /Backups/{slug} and download failed"
                    )
                content = dl.content
                dest.write_bytes(content)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        db.add_event("warn", f"backup failed for {slug}: {e}")
        raise HTTPException(502, f"backup failed: {e}") from e
    stat = dest.stat()
    result = {
        "slug": slug,
        "name": filename,
        "path": str(dest),
        "bytes": len(content),
        "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stat.st_mtime)),
        "type": backup.get("type") or "backup",
    }
    db.add_event("info", f"backup created for {slug}: {filename} ({len(content)} bytes)")
    return {"ok": True, "backup": result}


@app.post("/api/instances/{slug}/backup")
async def backup_instance(slug: str):
    """Trigger a service backup via the app API and store the archive in the backup root."""
    inst = db.get_instance(slug)
    if not inst:
        raise HTTPException(404, "instance not found")
    svc = catalog.SERVICES.get(inst.get("app")) or {}
    if svc.get("webui_auth") == "bazarr":
        return await _backup_bazarr(inst, svc)
    arr_kind = svc.get("arr_kind")
    api_versions = {"sonarr": "v3", "radarr": "v3", "lidarr": "v1", "prowlarr": "v1", "chaptarr": "v1"}
    if arr_kind not in api_versions:
        raise HTTPException(400, f"backup is not supported for {inst.get('app')} (supported: sonarr, radarr, lidarr, prowlarr, chaptarr, bazarr)")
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


@app.get("/api/keys")
async def list_api_keys():
    """Central list of Arr/Prowlarr URLs and API keys for wiring other services."""
    rows = []
    for inst in db.list_instances():
        svc = catalog.SERVICES.get(inst.get("app")) or {}
        kind = svc.get("arr_kind")
        if kind not in autoconfig.ARR_API:
            continue
        cfg = inst.get("config") or {}
        rows.append({
            "slug": inst["slug"],
            "app": inst["app"],
            "name": svc.get("name") or inst["app"],
            "kind": kind,
            "hostname": inst.get("hostname"),
            "url": _webui_url(inst),
            "api_key": cfg.get("api_key") or "",
            "api_key_source": cfg.get("api_key_source") or ("manual" if cfg.get("api_key") else ""),
            "api_root": autoconfig._api_root(inst, kind),
            "status": inst.get("status"),
        })
    rows.sort(key=lambda r: r["slug"])
    return {"keys": rows}


@app.post("/api/autoconfigure")
async def trigger_autoconfigure():
    autoconfig.schedule(reason="manual")
    return {"ok": True, "scheduled": True}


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
async def list_events(limit: int = 200):
    limit = max(1, min(int(limit or 200), 1000))
    return {"events": db.list_events(limit)}


@app.get("/api/settings")
async def get_settings():
    return {
        "pve_url": _setting("pve_url", "CONTROLARR_PVE_URL", ""),
        "pve_node": _setting("pve_node", None, os.environ.get("CONTROLARR_PVE_NODE", "")),
        "domain": db.get_setting("domain", "lan"),
        "host_media_root": _host_media_root(),
        "host_scratch_root": _host_scratch_root(),
        "host_backup_root": _host_backup_root(),
        "pve_token_id_set": bool(_setting("pve_token_id", "CONTROLARR_PVE_TOKEN_ID")),
        "pve_token_secret_set": bool(_setting("pve_token_secret", "CONTROLARR_PVE_TOKEN_SECRET")),
        "pve_root_password_set": bool(_setting("pve_root_password", "CONTROLARR_PVE_ROOT_PASSWORD")),
        "webui_default_username": _default_webui_username(),
        "webui_default_password_set": bool(_setting("webui_default_password_hash", "CONTROLARR_WEBUI_PASSWORD_HASH")),
    }


class SettingsIn(BaseModel):
    pve_url: str | None = None
    pve_node: str | None = None
    domain: str | None = None
    host_media_root: str | None = None
    host_scratch_root: str | None = None
    host_backup_root: str | None = None
    pve_token_id: str | None = None
    pve_token_secret: str | None = None
    pve_root_password: str | None = None
    webui_default_username: str | None = None
    webui_default_password: str | None = None


@app.put("/api/settings")
async def put_settings(body: SettingsIn):
    data = body.model_dump(exclude_none=True)
    webui_password = data.pop("webui_default_password", None)
    if "webui_default_username" in data:
        username = str(data.pop("webui_default_username") or "").strip()
        db.set_setting("webui_default_username", username or "admin")
    if webui_password:
        db.set_setting("webui_default_password_hash", _pbkdf2_hash(str(webui_password)))
        db.set_setting("webui_default_password_secret", str(webui_password))
    for k, v in data.items():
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


@app.middleware("http")
async def _no_store_web_assets(request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
async def index():
    index_file = WEB_DIR / "index.html"
    if not index_file.exists():
        return {"message": "controlarr API is running; web UI not installed"}
    return FileResponse(index_file)
