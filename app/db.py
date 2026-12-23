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


def list_instances():
    with connect() as con:
        rows = con.execute("SELECT * FROM instances ORDER BY id").fetchall()
        return [dict(r) | {"config": json.loads(r["config"])} for r in rows]


def save_instance(payload):
    with connect() as con:
        con.execute(
            """INSERT INTO instances(slug,app,hostname,pve_node,vmid,status,config,created_at)
               VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(slug) DO UPDATE SET app=excluded.app, hostname=excluded.hostname,
               pve_node=excluded.pve_node, vmid=excluded.vmid, status=excluded.status,
               config=excluded.config""",
            (
                payload["slug"],
                payload["app"],
                payload.get("hostname", f"{payload['slug']}.lan"),
                payload.get("pve_node"),
                payload.get("vmid"),
                payload.get("status", "planned"),
                json.dumps(payload.get("config", {})),
                int(time.time()),
            ),
        )
        con.commit()


def delete_instance(slug):
    with connect() as con:
        cur = con.execute("DELETE FROM instances WHERE slug=?", (slug,))
        con.commit()
        return cur.rowcount
