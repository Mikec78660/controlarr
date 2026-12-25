"""Service catalog: OCI images deployed directly as Proxmox LXCs."""

ALL_MOUNTS = ["mp0", "mp1", "mp2", "mp3", "mp4", "mp5"]

MOUNTS = {
    "mp0": {"container_path": "/Media/Movies", "kind": "movies"},
    "mp1": {"container_path": "/Media/TV", "kind": "tv"},
    "mp2": {"container_path": "/Media/Music", "kind": "music"},
    "mp3": {"container_path": "/Scratch", "kind": "scratch"},
    "mp4": {"container_path": "/Backups", "kind": "backups"},
    "mp5": {"container_path": "/Media/Books", "kind": "books"},
}

_COMMON_LSIO_ENV = {"PUID": "1000", "PGID": "1000", "TZ": "Europe/Warsaw"}

_SERVICES = {
    "sonarr": {
        "name": "Sonarr",
        "description": "TV series collection manager",
        "oci_image": "lscr.io/linuxserver/sonarr:latest",
        "repo": "https://github.com/Mikec78660/Sonarr",
        "web_port": 8989,
        "config_path": "/config",
        "arr_kind": "sonarr",
        "env": {**_COMMON_LSIO_ENV},
        "cores": 1, "memory_mb": 768, "disk_gb": 4,
    },
    "radarr": {
        "name": "Radarr",
        "description": "Movie collection manager",
        "oci_image": "lscr.io/linuxserver/radarr:latest",
        "repo": "https://github.com/Mikec78660/Radarr",
        "web_port": 7878,
        "config_path": "/config",
        "arr_kind": "radarr",
        "env": {**_COMMON_LSIO_ENV},
        "cores": 1, "memory_mb": 768, "disk_gb": 4,
    },
    "lidarr": {
        "name": "Lidarr",
        "description": "Music collection manager",
        "oci_image": "lscr.io/linuxserver/lidarr:latest",
        "repo": "https://github.com/Mikec78660/Lidarr",
        "web_port": 8686,
        "config_path": "/config",
        "arr_kind": "lidarr",
        "env": {**_COMMON_LSIO_ENV},
        "cores": 1, "memory_mb": 1024, "disk_gb": 4,
    },
    "chaptarr": {
        "name": "Chaptarr",
        "description": "Book collection manager (audiobooks and eBooks)",
        "oci_image": "docker.io/chaptarr/chaptarr:latest",
        "repo": "https://github.com/Mikec78660/Chaptarr",
        "web_port": 8789,
        "config_path": "/config",
        "arr_kind": "chaptarr",
        "env": {**_COMMON_LSIO_ENV},
        "cores": 1, "memory_mb": 1024, "disk_gb": 4,
    },
    "prowlarr": {
        "name": "Prowlarr",
        "description": "Indexer manager",
        "oci_image": "lscr.io/linuxserver/prowlarr:latest",
        "repo": "https://github.com/Mikec78660/Prowlarr",
        "web_port": 9696,
        "config_path": "/config",
        "arr_kind": "prowlarr",
        "env": {**_COMMON_LSIO_ENV},
        "cores": 1, "memory_mb": 512, "disk_gb": 2,
    },
    "qbittorrent": {
        "name": "qBittorrent",
        "description": "BitTorrent client (LinuxServer image)",
        "oci_image": "lscr.io/linuxserver/qbittorrent:latest",
        "repo": "https://github.com/Mikec78660/qBittorrent",
        "web_port": 8080,
        "config_path": "/config",
        "arr_kind": None,
        "webui_auth": "qbittorrent",
        "qbt_variant": "lsio",
        "env": {**_COMMON_LSIO_ENV, "WEBUI_PORT": "8080"},
        "cores": 1, "memory_mb": 2048, "disk_gb": 4,
    },
    "qbittorrent-nox": {
        "name": "qBittorrent (official)",
        "description": "Official qBittorrent-nox client (qbittorrent/docker-qbittorrent-nox)",
        "oci_image": "ghcr.io/qbittorrent/docker-qbittorrent-nox:latest",
        "repo": "https://github.com/qbittorrent/docker-qbittorrent-nox",
        "web_port": 8080,
        "config_path": "/config",
        "arr_kind": None,
        "webui_auth": "qbittorrent",
        "qbt_variant": "official",
        "env": {
            "PUID": "1000", "PGID": "1000", "TZ": "Europe/Warsaw",
            "QBT_LEGAL_NOTICE": "confirm",
            "QBT_WEBUI_PORT": "8080",
            "QBT_TORRENTING_PORT": "6881",
        },
        "cores": 1, "memory_mb": 2048, "disk_gb": 4,
    },
    "tdarr": {
        "name": "Tdarr (server)",
        "description": "Transcode automation server — pair with one or more GPU Tdarr nodes",
        "oci_image": "ghcr.io/haveagitgat/tdarr:latest",
        "repo": "https://github.com/Mikec78660/Tdarr",
        "web_port": 8265,
        "api_port": 8266,
        "config_path": "/app/configs",
        "arr_kind": None,
        "env": {"TZ": "Europe/Warsaw", "serverPort": "8266", "webUIPort": "8265"},
        "cores": 1, "memory_mb": 2048, "disk_gb": 4,
    },
    "tdarr-node": {
        "name": "Tdarr node",
        "description": "Tdarr worker (GPU recommended) — deploy on a host with the GPU",
        "oci_image": "ghcr.io/haveagitgat/tdarr_node:latest",
        "repo": "https://github.com/Mikec78660/Tdarr",
        "web_port": None,
        "config_path": "/app/configs",
        "arr_kind": None,
        "needs_gpu": True,
        "default_slug": "tdarr-node",
        "env": {"TZ": "Europe/Warsaw", "serverURL": "http://tdarr.lan:8266", "nodeName": "tdarr-node"},
        "cores": 1, "memory_mb": 2048, "disk_gb": 2,
    },
    "bitmagnet": {
        "name": "bitmagnet",
        "description": "DHT indexer (web app)",
        "oci_image": "ghcr.io/mikec78660/bitmagnet:latest",
        "oci_tar_url": "https://github.com/Mikec78660/bitmagnet/releases/download/rolling/bitmagnet_latest.tar",
        "repo": "https://github.com/Mikec78660/bitmagnet",
        "web_port": 3333,
        "config_path": "/root/.config/bitmagnet",
        "arr_kind": None,
        "entrypoint": "bitmagnet worker run --keys=http_server --keys=queue_server --keys=dht_crawler",
        "env": {"TZ": "Europe/Warsaw", "POSTGRES_HOST": "bitmagnet-db.lan", "POSTGRES_PASSWORD": "postgres"},
        "cores": 1, "memory_mb": 512, "disk_gb": 2,
    },
    "bitmagnet-db": {
        "name": "bitmagnet DB",
        "description": "PostgreSQL database for bitmagnet",
        "oci_image": "postgres:16",
        "web_port": None,
        "config_path": "/var/lib/postgresql/data",
        "arr_kind": None,
        "env": {"POSTGRES_DB": "bitmagnet", "POSTGRES_USER": "postgres", "POSTGRES_PASSWORD": "postgres"},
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
