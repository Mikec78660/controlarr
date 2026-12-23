import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CONTROLARR_DB", "/tmp/controlarr-test2.db")
os.environ.setdefault("CONTROLARR_BACKUP_ROOT", "/tmp/controlarr-backups-test")
os.environ.setdefault("WEB_DIR", "/opt/arr-suite/controlarr/web")
os.makedirs("/tmp/controlarr-backups-test/sonarr", exist_ok=True)
with open("/tmp/controlarr-backups-test/sonarr/test.zip", "wb") as fh:
    fh.write(b"x" * 100)

from fastapi.testclient import TestClient
from app.main import app

with TestClient(app) as c:
    print("health:", c.get("/api/health").json())
    cat = c.get("/api/catalog").json()
    print("services:", sorted(cat["services"]))
    print("tdarr-node:", cat["services"]["tdarr-node"]["mounts"], cat["services"]["tdarr-node"].get("needs_gpu"))
    r = c.post("/api/instances", json={"slug": "sonarr-dev", "app": "sonarr", "restore_from_backup": True})
    print("post:", r.json()["instance"])
    print("instances:", c.get("/api/instances").json()["instances"])
    print("backup sonarr:", c.get("/api/backups/sonarr").json())
    print("backups:", c.get("/api/backups").json()["backups"])
    print("patch:", c.patch("/api/instances/sonarr-dev", json={"autogrow_enabled": True, "autogrow_threshold": 85}).json()["instance"]["autogrow_enabled"])
    print("power unconfigured:", c.post("/api/instances/sonarr-dev/start").status_code)
    print("delete:", c.delete("/api/instances/sonarr-dev").json())
