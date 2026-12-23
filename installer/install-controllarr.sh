#!/usr/bin/env bash
# Provision the controlarr LXC on a Proxmox node directly from the controlarr OCI image.
# No Docker inside the LXC: PVE 9 pct create imports the OCI archive and runs the
# image entrypoint as PID 1; config is Proxmox LXC Options -> Environment.
# Usage (on the Proxmox node): bash installer/install-controllarr.sh
set -euo pipefail

CT_ID="${CT_ID:-$(pvesh get /cluster/nextid 2>/dev/null || echo 150)}"
CT_HOSTNAME="${CT_HOSTNAME:-controlarr-dev}"
BRIDGE="${BRIDGE:-vmbr0}"
STORAGE="${STORAGE:-local-lvm}"
DISK_GB="${DISK_GB:-4}"
CORES="${CORES:-1}"
MEMORY_MB="${MEMORY_MB:-1024}"
IMAGE="${IMAGE:-ghcr.io/mikec78660/controlarr:latest}"
IMAGE_TAR="${IMAGE_TAR:-}"
TEMPLATE_DIR="${TEMPLATE_DIR:-/var/lib/vz/template/cache}"
MEDIA_ROOT="${MEDIA_ROOT:-/mnt/storage/dev-media}"
SCRATCH_ROOT="${SCRATCH_ROOT:-/mnt/storage/dev-scratch}"
BACKUP_ROOT="${BACKUP_ROOT:-/mnt/storage/dev-backups}"
PVE_NODE="${PVE_NODE:-$(hostname -s)}"
TAR="$TEMPLATE_DIR/controlarr_latest.tar"

if [ ! -f "$TAR" ] || { [ -n "$IMAGE_TAR" ] && [ "$IMAGE_TAR" != "$TAR" ]; }; then
  if [ -n "$IMAGE_TAR" ]; then
    cp "$IMAGE_TAR" "$TAR"
  else
    echo "Pulling controlarr OCI image: $IMAGE"
    skopeo copy "docker://$IMAGE" "oci-archive:$TAR"
  fi
fi

if pct status "$CT_ID" >/dev/null 2>&1; then
  echo "CT $CT_ID already exists; starting it"
  pct start "$CT_ID" || true
else
  pct create "$CT_ID" "local:vztmpl/$(basename "$TAR")" \
    --hostname "$CT_HOSTNAME" \
    --cores "$CORES" --memory "$MEMORY_MB" --swap 512 \
    --rootfs "$STORAGE:$DISK_GB" \
    --net0 "name=eth0,bridge=$BRIDGE,ip=dhcp,host-managed=1" \
    --unprivileged 1 --onboot 1
fi

[ -d "$MEDIA_ROOT/Movies" ] && pct set "$CT_ID" -mp0 "$MEDIA_ROOT/Movies,mp=/Media/Movies" >/dev/null 2>&1 || true
[ -d "$MEDIA_ROOT/TV" ] && pct set "$CT_ID" -mp1 "$MEDIA_ROOT/TV,mp=/Media/TV" >/dev/null 2>&1 || true
[ -d "$MEDIA_ROOT/Music" ] && pct set "$CT_ID" -mp2 "$MEDIA_ROOT/Music,mp=/Media/Music" >/dev/null 2>&1 || true
[ -d "$SCRATCH_ROOT" ] && pct set "$CT_ID" -mp3 "$SCRATCH_ROOT,mp=/Scratch" >/dev/null 2>&1 || true
[ -d "$BACKUP_ROOT" ] && pct set "$CT_ID" -mp4 "$BACKUP_ROOT,mp=/Backups" >/dev/null 2>&1 || true

CONF="/etc/pve/nodes/$PVE_NODE/lxc/$CT_ID.conf"
[ -f "$CONF" ] || CONF="/etc/pve/lxc/$CT_ID.conf"
if ! grep -q 'CONTROLARR_BACKUP_ROOT' "$CONF"; then
  cat >> "$CONF" <<EOF
lxc.environment.runtime: CONTROLARR_BACKUP_ROOT=/Backups
lxc.environment.runtime: CONTROLARR_DB=/data/controlarr.db
lxc.environment.runtime: CONTROLARR_AUTOGROW_INTERVAL=300
lxc.environment.runtime: WEB_DIR=/app/web
lxc.environment.runtime: TZ=Europe/Warsaw
EOF
fi

pct start "$CT_ID" || true
echo "controlarr deployed in CT $CT_ID ($CT_HOSTNAME). Open http://$CT_HOSTNAME.lan:8080"
