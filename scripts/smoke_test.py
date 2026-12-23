import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CONTROLARR_DB", "/tmp/controlarr-test.db")
os.environ.setdefault("WEB_DIR", "/opt/arr-suite/controlarr/web")
from fastapi.testclient import TestClient
from app.main import app

with TestClient(app) as c:
    print("health:", c.get("/api/health").json())
    print("catalog services:", len(c.get("/api/catalog").json()["services"]))
    r = c.get("/")
    print("index:", r.status_code, len(r.text))
    print("post instance:", c.post("/api/instances", json={"slug": "smoke-test", "app": "sonarr", "status": "planned"}).json())
    print("instances:", c.get("/api/instances").json())
    print("delete:", c.delete("/api/instances/smoke-test").json())
