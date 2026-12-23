# controlarr architecture

## Goals

- One installer run on a Proxmox node creates selected service LXCs.
- Every LXC uses Docker for the service and shares a fixed mount-point schema.
- Shared media/scratch storage is NFS so LXCs can move between Proxmox hosts.
- The controlarr LXC is the only stateful thing that needs a backup: it stores
  every other app's backups and can recreate any LXC from them.

## Installer model

`installer/install-controllarr.sh` provisions the control LXC itself.
`installer/deploy-service.sh` provisions a service LXC from a catalog entry:

1. create unprivileged Debian LXC with DHCP, nesting=1, keyctl=1
2. apply standard mount points mp0-mp4
3. install Docker in the LXC
4. run the service container (image, ports, volumes, env)
5. configure the app backup target to /Backups
6. register the instance with controlarr over its HTTP API using the DNS name

## Addressing

Containers get DHCP leases from the LAN. DNS/DHCP (pihole/dnsmasq) registers the
CT hostname, so all integration URLs use hostnames: `http://sonarr.lan:8989`,
`http://tdarr.lan:8266`, etc. Dev instances use `<slug>-dev.lan`.

## Storage

- Dev shares live on pve-1 (`pve-1.lan`), under `/mnt/storage/dev-*`.
- Media and scratch are NFS exports mounted on the Proxmox host (e.g. under
  /mnt/pve/<share>) and bound into LXCs as standard Proxmox mount points:
  mp0=/Media/Movies, mp1=/Media/TV, mp2=/Media/Music, mp3=/Scratch.
- Unprivileged LXCs cannot mount NFS themselves: even with features mount=nfs
  the kernel refuses mount(2) for the nfs fstype inside a user namespace
  (EPERM). Host-managed NFS mount + Proxmox mp bind is the portable, working
  method; keep the mount definition per node (installer ensures it).
- Backups: each app's config backup directory is pointed at `/Backups` (mp4).
  controlarr serves this directory over NFS (or host bind on a single node during
  dev) and triggers backups through each app's API.

## Multiple instances

App catalogs define types, instances define deployments. All links between apps
(Prowlarr -> Sonarr/Radarr, Sonarr -> qBittorrent, Tdarr references) are keyed by
instance slug, never by app type, so `radarr-4k` and `radarr-1080p` can coexist.
