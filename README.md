# controlarr

Control plane + Proxmox installer for the media stack (Sonarr, Radarr, Lidarr,
Chaptarr, Bazarr, NeutArr, Prowlarr, qBittorrent, Tdarr, bitmagnet, Jellyfin).

The controlarr LXC runs the web UI, tracks every deployed app instance, drives
backups, and provides the shared backup store that every app writes into.

## Quick install (on a Proxmox VE host)

```bash
curl -fsSL https://raw.githubusercontent.com/Mikec78660/controlarr/main/installer/install-controllarr.sh | bash
```

The script installs controlarr as an unprivileged LXC on the Proxmox host it is run on,
using the published OCI image (downloaded as an OCI archive from the rolling GitHub
release, `controlarr_latest.tar`, with `ghcr.io/mikec78660/controlarr:latest` via
skopeo as fallback; no Docker inside the LXC). Override defaults with env vars, e.g. `CT_HOSTNAME=controlarr-dev CT_ID=136`.
It binds the standard mount points, seeds `CONTROLARR_PVE_NODE` with the local Proxmox
node, and starts the UI on port 8080.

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
| mp5 | /Media/Books       | Books library (Chaptarr audiobooks/eBooks)|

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
- Bazarr (subtitles companion for Sonarr/Radarr) is in the catalog. Autoconfig
  discovers its API key, wires it to the active Sonarr/Radarr instances, sets
  its backup folder to `/Backups/<slug>`, and manual backups are stored under
  the shared backup root. NeutArr (missing-media hunter/upgrader for *arr apps)
  is also in the catalog; controlarr generates a per-instance first-run token,
  passes it as `NEUTARR_SETUP_TOKEN` when deploying, and shows it on the NeutArr
  instance card with a Copy button so you do not need to read `/config/.setup-token`
  inside the LXC. NeutArr has no API-triggered backup endpoint.
- Every service LXC gets mp0-mp5, including `/Backups` (mp4) and `/Media/Books` (mp5). Backups live on the
  controlarr LXC rootfs (`/var/lib/controlarr/backups`) and are exported over
  NFSv3 (unfs3 on port 2049). The Proxmox host mounts the export at
  `/mnt/storage/controlarr-backups` and binds it into LXCs as mp4; the installer
  sets up that mount and persists it in `/etc/fstab`.
- qBittorrent keeps its default download path at `/downloads`. Autoconfig creates
  one qBittorrent category per Arr instance slug with save path
  `/Scratch/<slug>` (for example `/Scratch/radarr-dev`), so downloads land in
  the shared `/Scratch` tree where Tdarr can process them before import.
- Removing an instance from the dashboard also deletes its Proxmox LXC via the
  API (force stop + purge), unless the LXC is already gone.
- GitHub Actions (`.github/workflows/docker.yml`) builds the OCI archive and attaches
  `controlarr_latest.tar` to the rolling GitHub release.
- Deploy modal asks the Proxmox API for cluster nodes (`/api/pve/nodes`) and shows a
  host dropdown (online nodes first, local host marked); falls back to the local node
  when no PVE API token is configured. See `docs/repos.md` for the service repos.
- Service LXCs are created directly from OCI images with PVE 9 `pct create`
  (an OCI archive in the template cache becomes the CT rootfs and the image
  Entrypoint/Cmd runs as PID 1). No nested Docker, no apt bootstrap — this is
  what keeps CPU/RAM/disk overhead minimal. Environment is set through Proxmox
  LXC Options -> Environment (`lxc.environment.runtime` lines), including GPU
  device passthrough lines for `tdarr-node`.
''',
