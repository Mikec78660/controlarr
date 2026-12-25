#!/usr/bin/env bash
# Deploy a catalog service as a Proxmox LXC created directly from its OCI image.
# No nested Docker: PVE 9 pct create imports an OCI archive as the CT rootfs and
# runs the image Entrypoint/Cmd as PID 1. Config comes from Proxmox LXC Options ->
# Environment (lxc.environment.runtime lines in the CT config).
#
# Usage (on the Proxmox node): deploy-service.sh <app> [slug] [ct-id]
# Env: CORES MEMORY_MB DISK_GB STORAGE BRIDGE MEDIA_ROOT SCRATCH_ROOT BACKUP_ROOT
#      PVE_NODE CONTROLARR_URL RESTORE=1 FORCE_PULL=1 GPU=nvidia|dri|all
set -euo pipefail

APP="${1:?usage: deploy-service.sh <app> [slug] [ct-id]}"
DEFAULT_SLUG="$APP"
DEF_TAR_URL=""
case "$APP" in
  sonarr)      DEFAULT_SLUG=sonarr;      IMAGE="lscr.io/linuxserver/sonarr:latest";      DEF_CORES=1; DEF_MEM=768;  DEF_DISK=4; WEB_PORT=8989; ENV_DEFAULTS="PUID=1000 PGID=1000 TZ=Europe/Warsaw" ;;
  radarr)      DEFAULT_SLUG=radarr;      IMAGE="lscr.io/linuxserver/radarr:latest";      DEF_CORES=1; DEF_MEM=768;  DEF_DISK=4; WEB_PORT=7878; ENV_DEFAULTS="PUID=1000 PGID=1000 TZ=Europe/Warsaw" ;;
  lidarr)      DEFAULT_SLUG=lidarr;      IMAGE="lscr.io/linuxserver/lidarr:latest";      DEF_CORES=1; DEF_MEM=1024; DEF_DISK=4; WEB_PORT=8686; ENV_DEFAULTS="PUID=1000 PGID=1000 TZ=Europe/Warsaw" ;;
  chaptarr)    DEFAULT_SLUG=chaptarr;    IMAGE="docker.io/chaptarr/chaptarr:latest";   DEF_CORES=1; DEF_MEM=1024; DEF_DISK=4; WEB_PORT=8789; ENV_DEFAULTS="PUID=1000 PGID=1000 TZ=Europe/Warsaw" ;;
  bazarr)      DEFAULT_SLUG=bazarr;      IMAGE="ghcr.io/linuxserver/bazarr:latest";   DEF_CORES=1; DEF_MEM=512;  DEF_DISK=4; WEB_PORT=6767; ENV_DEFAULTS="PUID=1000 PGID=1000 TZ=Europe/Warsaw" ;;
  neutarr)     DEFAULT_SLUG=neutarr;     IMAGE="docker.io/iampuid0/neutarr:latest";   DEF_CORES=1; DEF_MEM=1024; DEF_DISK=4; WEB_PORT=9705; ENV_DEFAULTS="PUID=1000 PGID=1000 TZ=Europe/Warsaw NEUTARR_CONFIG_DIR=/config" ;;
  prowlarr)    DEFAULT_SLUG=prowlarr;    IMAGE="lscr.io/linuxserver/prowlarr:latest";    DEF_CORES=1; DEF_MEM=512;  DEF_DISK=2; WEB_PORT=9696; ENV_DEFAULTS="PUID=1000 PGID=1000 TZ=Europe/Warsaw" ;;
  qbittorrent) DEFAULT_SLUG=qbittorrent; IMAGE="lscr.io/linuxserver/qbittorrent:latest"; DEF_CORES=1; DEF_MEM=2048; DEF_DISK=4; WEB_PORT=8080; ENV_DEFAULTS="PUID=1000 PGID=1000 TZ=Europe/Warsaw WEBUI_PORT=8080" ;;
  tdarr)       DEFAULT_SLUG=tdarr;       IMAGE="ghcr.io/haveagitgat/tdarr:latest";       DEF_CORES=1; DEF_MEM=2048; DEF_DISK=4; WEB_PORT=8265; ENV_DEFAULTS="TZ=Europe/Warsaw serverPort=8266 webUIPort=8265" ;;
  tdarr-node)  DEFAULT_SLUG=tdarr-node;  IMAGE="ghcr.io/haveagitgat/tdarr_node:latest";  DEF_CORES=1; DEF_MEM=2048; DEF_DISK=2; ENV_DEFAULTS="TZ=Europe/Warsaw serverURL=http://tdarr.lan:8266 nodeName=tdarr-node" ;;
  bitmagnet)   DEFAULT_SLUG=bitmagnet;   IMAGE="ghcr.io/mikec78660/bitmagnet:latest";   DEF_CORES=1; DEF_MEM=512;  DEF_DISK=2; WEB_PORT=3333; ENV_DEFAULTS="TZ=Europe/Warsaw"; DEF_TAR_URL="https://github.com/Mikec78660/bitmagnet/releases/download/rolling/bitmagnet_latest.tar" ;;
  bitmagnet-db) DEFAULT_SLUG=bitmagnet-db; IMAGE="postgres:16"; DEF_CORES=1; DEF_MEM=512; DEF_DISK=4; ENV_DEFAULTS="POSTGRES_DB=bitmagnet POSTGRES_USER=postgres POSTGRES_PASSWORD=postgres" ;;
  *) echo "unknown app: $APP" >&2; exit 2 ;;
esac

SLUG="${2:-$DEFAULT_SLUG}"
CT_ID="${3:-}"
CT_HOSTNAME="${CT_HOSTNAME:-${SLUG}.lan}"
CT_HOSTNAME="${CT_HOSTNAME%.lan}"
CORES="${CORES:-$DEF_CORES}"
MEMORY_MB="${MEMORY_MB:-$DEF_MEM}"
DISK_GB="${DISK_GB:-$DEF_DISK}"
STORAGE="${STORAGE:-local-lvm}"
BRIDGE="${BRIDGE:-vmbr0}"
MEDIA_ROOT="${MEDIA_ROOT:-/mnt/storage/dev-media}"
SCRATCH_ROOT="${SCRATCH_ROOT:-/mnt/storage/dev-scratch}"
BACKUP_ROOT="${BACKUP_ROOT:-/mnt/storage/controlarr-backups}"
CONTROLARR_URL="${CONTROLARR_URL:-http://controlarr-dev.lan:8080}"
PVE_NODE="${PVE_NODE:-$(hostname -s)}"
RESTORE="${RESTORE:-0}"
FORCE_PULL="${FORCE_PULL:-0}"
GPU="${GPU:-}"
TEMPLATE_DIR="${TEMPLATE_DIR:-/var/lib/vz/template/cache}"

if [ -z "$CT_ID" ]; then
  CT_ID="$(pvesh get /cluster/nextid)"
fi
TAR="$TEMPLATE_DIR/${SLUG}_oci.tar"
OCI_TAR_URL="${OCI_TAR_URL:-$DEF_TAR_URL}"

echo "== Deploying $APP as $SLUG (CT $CT_ID) from OCI image $IMAGE"
if [ ! -f "$TAR" ] || [ "$FORCE_PULL" = "1" ]; then
  if [ -n "$OCI_TAR_URL" ] && curl -4 -fsSL -o "$TAR.tmp" "$OCI_TAR_URL"; then
    mv "$TAR.tmp" "$TAR"
    echo "Downloaded OCI archive from $OCI_TAR_URL"
  else
    rm -f "$TAR.tmp"
    echo "Pulling OCI archive -> $TAR"
    skopeo copy "docker://$IMAGE" "oci-archive:$TAR"
  fi
fi

pct create "$CT_ID" "local:vztmpl/$(basename "$TAR")" \
  --hostname "$CT_HOSTNAME" \
  --cores "$CORES" --memory "$MEMORY_MB" --swap 512 \
  --rootfs "$STORAGE:$DISK_GB" \
  --net0 "name=eth0,bridge=$BRIDGE,ip=dhcp,host-managed=1" \
  --unprivileged 1 --onboot 1

# Standard mount schema mp0..mp5
[ -d "$MEDIA_ROOT/Movies" ] && pct set "$CT_ID" -mp0 "$MEDIA_ROOT/Movies,mp=/Media/Movies"
[ -d "$MEDIA_ROOT/TV" ] && pct set "$CT_ID" -mp1 "$MEDIA_ROOT/TV,mp=/Media/TV"
[ -d "$MEDIA_ROOT/Music" ] && pct set "$CT_ID" -mp2 "$MEDIA_ROOT/Music,mp=/Media/Music"
[ -d "$SCRATCH_ROOT" ] && pct set "$CT_ID" -mp3 "$SCRATCH_ROOT,mp=/Scratch"
[ -d "$BACKUP_ROOT" ] && pct set "$CT_ID" -mp4 "$BACKUP_ROOT,mp=/Backups"
[ -d "$MEDIA_ROOT/Books" ] && pct set "$CT_ID" -mp5 "$MEDIA_ROOT/Books,mp=/Media/Books"

# Runtime env: PVE's OCI env import is not reliably applied to PID 1, so write
# explicit lxc.environment.runtime lines (pmxcfs CT config).
CONF="/etc/pve/nodes/$PVE_NODE/lxc/$CT_ID.conf"
[ -f "$CONF" ] || CONF="/etc/pve/lxc/$CT_ID.conf"
for kv in $ENV_DEFAULTS; do
  echo "lxc.environment.runtime: $kv" >> "$CONF"
done

# GPU device passthrough (for tdarr-node etc.)
add_gpu() {
  if [ -d /dev/dri ]; then
    echo "lxc.cgroup2.devices.allow: c 226:* rwm" >> "$CONF"
    echo "lxc.mount.entry: /dev/dri dev/dri none bind,optional,create=dir" >> "$CONF"
  fi
  local devs=(/dev/nvidiactl /dev/nvidia-modeset /dev/nvidia-uvm /dev/nvidia-uvm-tools /dev/nvidia0 /dev/nvidia1 /dev/nvidia2 /dev/nvidia3)
  if [ -e "${devs[0]}" ]; then
    echo "lxc.cgroup2.devices.allow: c 195:* rwm" >> "$CONF"
    echo "lxc.cgroup2.devices.allow: c 235:* rwm" >> "$CONF"
    echo "lxc.cgroup2.devices.allow: c 237:* rwm" >> "$CONF"
    for d in "${devs[@]}"; do
      [ -e "$d" ] && echo "lxc.mount.entry: $d ${d#/} none bind,optional,create=file" >> "$CONF"
    done
  fi
}
if [ "$GPU" = "all" ] || [ "$GPU" = "dri" ] || [ "$GPU" = "nvidia" ] || [ "$APP" = "tdarr-node" ]; then
  add_gpu
fi

pct start "$CT_ID"
if [ -n "${WEB_PORT:-}" ]; then
  pct set "$CT_ID" --description "http://$CT_HOSTNAME.lan:$WEB_PORT" >/dev/null 2>&1 || true
fi
echo "Waiting for DHCP/DNS..."
IP=""
for i in $(seq 1 30); do
  IP="$(getent hosts "$CT_HOSTNAME.lan" 2>/dev/null | awk '{print $1}' | head -1 || true)"
  [ -n "$IP" ] && break
  sleep 2
done
echo "CT $CT_ID started (IP: ${IP:-unknown})"

# Register in controlarr
if [ "$CONTROLARR_URL" != "none" ]; then
  curl -fsS -m 5 -X POST "$CONTROLARR_URL/api/instances" -H 'content-type: application/json' \
    -d "{\"slug\":\"$SLUG\",\"app\":\"$APP\",\"hostname\":\"$CT_HOSTNAME.lan\",\"pve_node\":\"$PVE_NODE\",\"vmid\":$CT_ID,\"status\":\"running\",\"cores\":$CORES,\"memory_mb\":$MEMORY_MB,\"disk_gb\":$DISK_GB,\"restore_from_backup\":$([ "$RESTORE" = 1 ] && echo true || echo false)}" >/dev/null || echo "warning: controlarr registration failed"
fi
echo "Done. Open http://$CT_HOSTNAME.lan:${WEB_PORT:-<port>}"
