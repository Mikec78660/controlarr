# controlarr

Control plane + Proxmox installer for the media stack (Sonarr, Radarr, Lidarr,
Prowlarr, qBittorrent, Tdarr, bitmagnet, Jellyfin).

The controlarr LXC runs the web UI, tracks every deployed app instance, drives
backups, and provides the shared backup store that every app writes into.

## Repo layout

- `app/`        FastAPI backend + SQLite metadata store
- `web/`        dashboard frontend (served by the backend)
- `installer/`  Proxmox-host scripts that create LXCs directly from OCI images (no Docker inside the LXC)
- `docs/`       architecture, mount-point standard, app integration notes

## Standard LXC mount points

| mp  | Container path     | Purpose                                   |
|-----|--------------------|-------------------------------------------|
| mp0 | /Media/Movies      | Movies library                            |
| mp1 | /Media/TV          | TV library                                |
| mp2 | /Media/Music       | Music library                             |
| mp3 | /Scratch           | Downloads / Tdarr staging / health checks |
| mp4 | /Backups           | App backups from controlarr               |

The numbering is fixed even when an app does not use a given library, so every
LXC has the same layout and can be moved or rebuilt without surprises.

## Naming

Apps are instances identified by a slug (`sonarr`, `radarr`, `radarr-4k`,
`sonarr-dev`, ...). DNS names are `<slug>.lan` (dev containers on pve-1 use the
`-dev` suffix). Containers use DHCP; the pihole DNS/DHCP server registers the
lease hostname, so the rest of the stack can reference `http://sonarr.lan:8989`
instead of an IP.

## Features

- Deploy modal per service; checks the backup store for the chosen slug and
  offers restore-from-backup when a backup exists.
- Instance lifecycle: start / stop / reboot buttons drive the LXC via the
  Proxmox API (set API URL + token in Settings).
- Defaults sized from production usage: 1 vCPU and modest RAM for every app;
  all values editable per instance at deploy time or later in Proxmox.
- Auto-grow disk per instance: at threshold (default 90%) grow rootfs by
  increment (default 0.5 GB); background check every 300s, configurable via
  `CONTROLARR_AUTOGROW_INTERVAL`.
- Tdarr is split into `tdarr` (server) and `tdarr-node` (GPU worker) catalog
  entries so nodes can live on GPU hosts independently of the server.
- Catalog includes `bitmagnet` and `bitmagnet-db` as separate services.
- Every LXC gets mp0-mp4, including `/Backups` (mp4).
- Service LXCs are created directly from OCI images with PVE 9 `pct create`
  (an OCI archive in the template cache becomes the CT rootfs and the image
  Entrypoint/Cmd runs as PID 1). No nested Docker, no apt bootstrap — this is
  what keeps CPU/RAM/disk overhead minimal. Environment is set through Proxmox
  LXC Options -> Environment (`lxc.environment.runtime` lines), including GPU
  device passthrough lines for `tdarr-node`.
''',
