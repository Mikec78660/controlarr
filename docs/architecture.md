# controlarr architecture

## Goals

- One installer run on a Proxmox node creates selected service LXCs.
- Every service LXC is imported directly from its OCI image and shares a fixed mount-point schema. No Docker runs inside the LXC.
- Shared media/scratch storage is NFS so LXCs can move between Proxmox hosts.
- The controlarr LXC is the only stateful thing that needs a backup: it stores
  every other app's backups and can recreate any LXC from them.

## Installer model

`installer/install-controllarr.sh` provisions the control LXC itself.
`installer/deploy-service.sh` provisions a service LXC from a catalog entry:

1. pull the app image as an OCI archive into the Proxmox template cache (`skopeo copy docker://... oci-archive:...`) — or use a prebuilt archive
2. `pct create` an unprivileged LXC directly from that OCI archive (PVE 9 imports the image, creates the base dirs and maps Entrypoint/Cmd to `lxc.init.cmd`; `cwd` from the image)
3. apply standard mount points mp0-mp5 and runtime environment via `lxc.environment.runtime` lines in the CT config (Proxmox Options -> Environment)
4. for GPU services (tdarr-node) append device passthrough: `/dev/dri` and/or `/dev/nvidia*` bind mounts + cgroup2 allow rules
5. start the CT; the app runs as PID 1 (no Docker inside)
6. configure the app backup target to /Backups
7. register the instance with controlarr over its HTTP API using the DNS name

Note: PVE's OCI `env:` import is not reliably applied to PID 1, so defaults
(PUID/PGID/TZ and app-specific vars) are written explicitly as
`lxc.environment.runtime:` lines.

## Addressing

Containers get DHCP leases from the LAN. DNS/DHCP (pihole/dnsmasq) registers the
CT hostname, so all integration URLs use hostnames: `http://sonarr.lan:8989`,
`http://tdarr.lan:8266`, etc. Dev instances use `<slug>-dev.lan`.

## Storage

- Dev shares live on pve-1 (`pve-1.lan`), under `/mnt/storage/dev-*`.
- Media and scratch are NFS exports mounted on the Proxmox host (e.g. under
  /mnt/pve/<share>) and bound into LXCs as standard Proxmox mount points:
  mp0=/Media/Movies, mp1=/Media/TV, mp2=/Media/Music, mp3=/Scratch, mp4=/Backups, mp5=/Media/Books.
- Unprivileged LXCs cannot mount NFS themselves: even with features mount=nfs
  the kernel refuses mount(2) for the nfs fstype inside a user namespace
  (EPERM). Host-managed NFS mount + Proxmox mp bind is the portable, working
  method; keep the mount definition per node (installer ensures it).
- Backups: stored on the controlarr LXC rootfs at `/var/lib/controlarr/backups`
  (`CONTROLARR_BACKUP_ROOT`). controlarr serves that folder over NFSv3 (unfs3,
  because unprivileged LXCs cannot use Ganesha's `open_by_handle_at`) on
  port 2049. The Proxmox host mounts the export (e.g.
  `/mnt/storage/controlarr-backups`) and binds it into service LXCs as mp4
  `/Backups`; controlarr triggers backups through each app's API.

## Multiple instances

App catalogs define types, instances define deployments. All links between apps
(Prowlarr -> Sonarr/Radarr, Sonarr -> qBittorrent, Tdarr references) are keyed by
instance slug, never by app type, so `radarr-4k` and `radarr-1080p` can coexist.
qBittorrent's default save path stays `/downloads`; controlarr autoconfig creates
a category for each Arr instance slug whose save path is `/Scratch/<slug>` so
downloads for that instance land in the shared Scratch tree.
