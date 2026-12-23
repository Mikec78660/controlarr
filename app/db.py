import json
import os
import sqlite3
import time

DB_PATH = os.environ.get("CONTROLARR_DB", "/data/controlarr.db")


def connect():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init():
    con = connect()
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS instances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT UNIQUE NOT NULL,
            app TEXT NOT NULL,
            hostname TEXT NOT NULL,
            pve_node TEXT,
            vmid INTEGER,
            status TEXT NOT NULL DEFAULT 'planned',
            config TEXT NOT NULL DEFAULT '{}',
            cores INTEGER NOT NULL DEFAULT 1,
            memory_mb INTEGER NOT NULL DEFAULT 512,
            disk_gb REAL NOT NULL DEFAULT 4,
            autogrow_enabled INTEGER NOT NULL DEFAULT 0,
            autogrow_threshold INTEGER NOT NULL DEFAULT 90,
            autogrow_increment_gb REAL NOT NULL DEFAULT 0.5,
            restore_from_backup INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts INTEGER NOT NULL,
            level TEXT NOT NULL,
            message TEXT NOT NULL
        );
        """
    )
    cols = {r["name"] for r in con.execute("PRAGMA table_info(instances)")}
    migrations = {
        "cores": "INTEGER NOT NULL DEFAULT 1",
        "memory_mb": "INTEGER NOT NULL DEFAULT 512",
        "disk_gb": "REAL NOT NULL DEFAULT 4",
        "autogrow_enabled": "INTEGER NOT NULL DEFAULT 0",
        "autogrow_threshold": "INTEGER NOT NULL DEFAULT 90",
        "autogrow_increment_gb": "REAL NOT NULL DEFAULT 0.5",
        "restore_from_backup": "INTEGER NOT NULL DEFAULT 0",
    }
    for col, ddl in migrations.items():
        if col not in cols:
            con.execute(f"ALTER TABLE instances ADD COLUMN {col} {ddl}")
    con.commit()
    con.close()


def get_setting(key, default=None):
    with connect() as con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key, value):
    with connect() as con:
        con.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        con.commit()


def add_event(level, message):
    with connect() as con:
        con.execute("INSERT INTO events(ts,level,message) VALUES(?,?,?)", (int(time.time()), level, message))
        con.commit()


def list_events(limit=50):
    with connect() as con:
        rows = con.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def list_instances():
    with connect() as con:
        rows = con.execute("SELECT * FROM instances ORDER BY id").fetchall()
        return [dict(r) | {"config": json.loads(r["config"])} for r in rows]


def get_instance(slug):
    with connect() as con:
        row = con.execute("SELECT * FROM instances WHERE slug=?", (slug,)).fetchone()
        return (dict(row) | {"config": json.loads(row["config"])}) if row else None


def save_instance(payload):
    with connect() as con:
        con.execute(
            """INSERT INTO instances(slug,app,hostname,pve_node,vmid,status,config,cores,memory_mb,disk_gb,
                                      autogrow_enabled,autogrow_threshold,autogrow_increment_gb,restore_from_backup,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(slug) DO UPDATE SET app=excluded.app, hostname=excluded.hostname,
               pve_node=excluded.pve_node, vmid=excluded.vmid, status=excluded.status, config=excluded.config,
               cores=excluded.cores, memory_mb=excluded.memory_mb, disk_gb=excluded.disk_gb,
               autogrow_enabled=excluded.autogrow_enabled, autogrow_threshold=excluded.autogrow_threshold,
               autogrow_increment_gb=excluded.autogrow_increment_gb,
               restore_from_backup=excluded.restore_from_backup""",
            (
                payload["slug"],
                payload["app"],
                payload.get("hostname", f"{payload['slug']}.lan"),
                payload.get("pve_node"),
                payload.get("vmid"),
                payload.get("status", "planned"),
                json.dumps(payload.get("config", {})),
                int(payload.get("cores", 1)),
                int(payload.get("memory_mb", 512)),
                float(payload.get("disk_gb", 4)),
                int(bool(payload.get("autogrow_enabled", False))),
                int(payload.get("autogrow_threshold", 90)),
                float(payload.get("autogrow_increment_gb", 0.5)),
                int(bool(payload.get("restore_from_backup", False))),
                int(time.time()),
            ),
        )
        con.commit()


def update_instance_status(slug, status):
    with connect() as con:
        con.execute("UPDATE instances SET status=? WHERE slug=?", (status, slug))
        con.commit()


def update_instance_disk(slug, disk_gb):
    with connect() as con:
        con.execute("UPDATE instances SET disk_gb=? WHERE slug=?", (disk_gb, slug))
        con.commit()


def delete_instance(slug):
    with connect() as con:
        cur = con.execute("DELETE FROM instances WHERE slug=?", (slug,))
        con.commit()
        return cur.rowcount
