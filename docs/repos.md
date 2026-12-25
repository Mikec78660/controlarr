# Service repositories and images

Controlarr deploys each service as an unprivileged Proxmox LXC imported directly
from an OCI image (PVE 9 `pct create` with an OCI archive; no Docker inside the
LXC). Catalog entries carry both `oci_image` (what is pulled) and `repo` (the
GitHub fork where our changes live).

## Forks

| Service | GitHub repo | Branch (upstream default) | Image currently used by catalog |
|---------|-------------|---------------------------|---------------------------------|
| Sonarr | https://github.com/Mikec78660/Sonarr | develop | lscr.io/linuxserver/sonarr:latest |
| Radarr | https://github.com/Mikec78660/Radarr | develop | lscr.io/linuxserver/radarr:latest |
| Lidarr | https://github.com/Mikec78660/Lidarr | develop | lscr.io/linuxserver/lidarr:latest |
| Chaptarr | https://github.com/Mikec78660/Chaptarr | develop | docker.io/chaptarr/chaptarr:latest |
| Prowlarr | https://github.com/Mikec78660/Prowlarr | develop | lscr.io/linuxserver/prowlarr:latest |
| qBittorrent | https://github.com/Mikec78660/qBittorrent | master | lscr.io/linuxserver/qbittorrent:latest |
| qBittorrent (official) | https://github.com/qbittorrent/docker-qbittorrent-nox | main | ghcr.io/qbittorrent/docker-qbittorrent-nox:latest |
| Bazarr | https://github.com/morpheus65535/bazarr | master | ghcr.io/linuxserver/bazarr:latest |
| NeutArr | https://github.com/I-am-PUID-0/NeutArr | dev | docker.io/iampuid0/neutarr:latest |
| Tdarr (server + node) | https://github.com/Mikec78660/Tdarr | master | ghcr.io/haveagitgat/tdarr:latest / tdarr_node:latest |
| bitmagnet | https://github.com/Mikec78660/bitmagnet | main | ghcr.io/mikec78660/bitmagnet:latest |
| bitmagnet-db | upstream postgres:16 | — | postgres:16 |
| controlarr | https://github.com/Mikec78660/controlarr | main | ghcr.io/mikec78660/controlarr:latest |

Note: in `/opt/bitmagnet` the remotes are reversed vs the other forks —
`origin` is the real upstream (bitmagnet-io/bitmagnet) and `github` is our fork.

## Keeping forks rebase-clean

- Keep our changes as small, linear commits on the upstream default branch;
  never merge upstream into our branch and avoid reformatting untouched files.
- Put container/CI plumbing in `.github/workflows/` only; keep app patches
  focused so `git fetch upstream && git rebase upstream/<branch>` stays trivial.
- Forks Sonarr/Radarr/Lidarr/Prowlarr/qBittorrent/Tdarr currently have zero
  custom commits; bitmagnet has 3 linear feature commits on top of upstream main.
- When fork images are added, add a GitHub Actions workflow that builds and pushes
  `ghcr.io/mikec78660/<service>:latest` and switch that service's `oci_image` in
  `app/catalog.py` to our registry. controlarr publishes an OCI archive on the rolling release via
  `.github/workflows/docker.yml`.

## Install command

```bash
curl -fsSL https://raw.githubusercontent.com/Mikec78660/controlarr/main/installer/install-controllarr.sh | bash
```

`installer/install-controllarr.sh` is standalone (safe to pipe to bash): it
installs skopeo if missing, pulls `ghcr.io/mikec78660/controlarr:latest` as an
OCI archive into `/var/lib/vz/template/cache`, creates the LXC on the Proxmox
host it runs on, applies mp0-mp5 and environment (Options -> Environment), and
starts the UI. The deploy modal in the UI calls `GET /api/pve/nodes` to list
cluster nodes for the target-host dropdown; without Proxmox API credentials it
shows the local node from `CONTROLARR_PVE_NODE`.
