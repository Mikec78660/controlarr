"""Service catalog: what controlarr knows how to deploy."""

ALL_MOUNTS = ["mp0", "mp1", "mp2", "mp3", "mp4"]

MOUNTS = {
    "mp0": {"container_path": "/Media/Movies", "kind": "movies"},
    "mp1": {"container_path": "/Media/TV", "kind": "tv"},
    "mp2": {"container_path": "/Media/Music", "kind": "music"},
    "mp3": {"container_path": "/Scratch", "kind": "scratch"},
    "mp4": {"container_path": "/Backups", "kind": "backups"},
}

_SERVICES = {
    "sonarr": {
        "name": "Sonarr",
        "description": "TV series collection manager",
        "image": "lscr.io/linuxserver/sonarr:latest",
        "web_port": 8989,
        "config_path": "/config",
        "arr_kind": "sonarr",
        "cores": 1, "memory_mb": 768, "disk_gb": 4,
    },
    "radarr": {
        "name": "Radarr",
        "description": "Movie collection manager",
        "image": "lscr.io/linuxserver/radarr:latest",
        "web_port": 7878,
        "config_path": "/config",
        "arr_kind": "radarr",
        "cores": 1, "memory_mb": 768, "disk_gb": 4,
    },
    "lidarr": {
        "name": "Lidarr",
        "description": "Music collection manager",
        "image": "lscr.io/linuxserver/lidarr:latest",
        "web_port": 8686,
        "config_path": "/config",
        "arr_kind": "lidarr",
        "cores": 1, "memory_mb": 1024, "disk_gb": 4,
    },
    "prowlarr": {
        "name": "Prowlarr",
        "description": "Indexer manager",
        "image": "lscr.io/linuxserver/prowlarr:latest",
        "web_port": 9696,
        "config_path": "/config",
        "arr_kind": "prowlarr",
        "cores": 1, "memory_mb": 512, "disk_gb": 2,
    },
    "qbittorrent": {
        "name": "qBittorrent",
        "description": "BitTorrent client",
        "image": "lscr.io/linuxserver/qbittorrent:latest",
        "web_port": 8080,
        "config_path": "/config",
        "arr_kind": None,
        "cores": 1, "memory_mb": 2048, "disk_gb": 4,
    },
    "tdarr": {
        "name": "Tdarr (server)",
        "description": "Transcode automation server — pair with one or more GPU Tdarr nodes",
        "image": "ghcr.io/haveagitgat/tdarr:latest",
        "web_port": 8265,
        "api_port": 8266,
        "config_path": "/app/configs",
        "arr_kind": None,
        "cores": 1, "memory_mb": 2048, "disk_gb": 4,
    },
    "tdarr-node": {
        "name": "Tdarr node",
        "description": "Tdarr worker (GPU recommended) — deploy on a host with the GPU",
        "image": "ghcr.io/haveagitgat/tdarr_node:latest",
        "web_port": None,
        "config_path": "/app/configs",
        "arr_kind": None,
        "needs_gpu": True,
        "default_slug": "tdarr-node",
        "cores": 1, "memory_mb": 2048, "disk_gb": 2,
    },
    "bitmagnet": {
        "name": "bitmagnet",
        "description": "DHT indexer (web app)",
        "image": "ghcr.io/mikec78660/bitmagnet:latest",
        "web_port": 3333,
        "config_path": "/root/.config/bitmagnet",
        "arr_kind": None,
        "cores": 1, "memory_mb": 512, "disk_gb": 2,
    },
    "bitmagnet-db": {
        "name": "bitmagnet DB",
        "description": "PostgreSQL database for bitmagnet",
        "image": "postgres:16",
        "web_port": None,
        "config_path": "/var/lib/postgresql/data",
        "arr_kind": None,
        "cores": 1, "memory_mb": 512, "disk_gb": 4,
    },
}

SERVICES = {}
for _id, _svc in _SERVICES.items():
    _svc = dict(_svc)
    _svc.setdefault("default_slug", _id)
    _svc["mounts"] = ALL_MOUNTS
    _svc["backup_subdir"] = _svc["default_slug"]
    _svc.setdefault("autogrow_default", False)
    SERVICES[_id] = _svc
