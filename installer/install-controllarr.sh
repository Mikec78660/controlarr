#!/usr/bin/env bash
# Install controlarr as a Proxmox LXC directly from its OCI image on GHCR.
# Run on the Proxmox host where controlarr should live:
#   curl -fsSL https://raw.githubusercontent.com/Mikec78660/controlarr/main/installer/install-controllarr.sh | bash
# Overrides: CT_ID CT_HOSTNAME (default controlarr) IMAGE CT_HOSTNAME STORAGE DISK_GB
#            CORES MEMORY_MB BRIDGE MEDIA_ROOT SCRATCH_ROOT BACKUP_ROOT FORCE_PULL=1
#            PVE_API_URL PVE_API_TOKEN_ID PVE_API_TOKEN_SECRET (pre-seed PVE API settings)
# No Docker inside the LXC: PVE 9 imports the OCI archive and runs the image entrypoint as PID 1.
set -euo pipefail

command -v pct >/dev/null 2>&1 || { echo "Run this script on a Proxmox VE host (pct not found)" >&2; exit 1; }

CT_ID="${CT_ID:-$(pvesh get /cluster/nextid 2>/dev/null || echo 150)}"
CT_HOSTNAME="${CT_HOSTNAME:-controlarr}"
BRIDGE="${BRIDGE:-vmbr0}"
STORAGE="${STORAGE:-local-lvm}"
DISK_GB="${DISK_GB:-4}"
CORES="${CORES:-1}"
MEMORY_MB="${MEMORY_MB:-1024}"
IMAGE="${IMAGE:-ghcr.io/mikec78660/controlarr:latest}"
IMAGE_TAR="${IMAGE_TAR:-}"
IMAGE_TAR_URL="${IMAGE_TAR_URL:-https://github.com/Mikec78660/controlarr/releases/download/rolling/controlarr_latest.tar}"
FORCE_PULL="${FORCE_PULL:-0}"
TEMPLATE_DIR="${TEMPLATE_DIR:-/var/lib/vz/template/cache}"
MEDIA_ROOT="${MEDIA_ROOT:-/mnt/storage/dev-media}"
SCRATCH_ROOT="${SCRATCH_ROOT:-/mnt/storage/dev-scratch}"
BACKUP_ROOT="${BACKUP_ROOT:-/mnt/storage/dev-backups}"
PVE_NODE="${PVE_NODE:-$(hostname -s)}"
TAR="$TEMPLATE_DIR/controlarr_latest.tar"

if [ -n "$IMAGE_TAR" ] && [ "$IMAGE_TAR" != "$TAR" ]; then
  cp "$IMAGE_TAR" "$TAR"
elif [ ! -f "$TAR" ] || [ "$FORCE_PULL" = "1" ]; then
  mkdir -p "$TEMPLATE_DIR"
  if [ -n "$IMAGE_TAR_URL" ] && curl -4 -fsSL -o "$TAR.tmp" "$IMAGE_TAR_URL"; then
    mv "$TAR.tmp" "$TAR"
    echo "Downloaded OCI archive from $IMAGE_TAR_URL"
  else
    rm -f "$TAR.tmp"
    if ! command -v skopeo >/dev/null 2>&1; then
      echo "Installing skopeo..."
      apt-get update -qq && apt-get install -y -qq skopeo >/dev/null
    fi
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

mkdir -p "$BACKUP_ROOT"
[ -d "$MEDIA_ROOT/Movies" ] && pct set "$CT_ID" -mp0 "$MEDIA_ROOT/Movies,mp=/Media/Movies" >/dev/null 2>&1 || true
[ -d "$MEDIA_ROOT/TV" ] && pct set "$CT_ID" -mp1 "$MEDIA_ROOT/TV,mp=/Media/TV" >/dev/null 2>&1 || true
[ -d "$MEDIA_ROOT/Music" ] && pct set "$CT_ID" -mp2 "$MEDIA_ROOT/Music,mp=/Media/Music" >/dev/null 2>&1 || true
[ -d "$SCRATCH_ROOT" ] && pct set "$CT_ID" -mp3 "$SCRATCH_ROOT,mp=/Scratch" >/dev/null 2>&1 || true
pct set "$CT_ID" -mp4 "$BACKUP_ROOT,mp=/Backups" >/dev/null 2>&1 || true

CONF="/etc/pve/nodes/$PVE_NODE/lxc/$CT_ID.conf"
[ -f "$CONF" ] || CONF="/etc/pve/lxc/$CT_ID.conf"
if ! grep -q 'CONTROLARR_BACKUP_ROOT' "$CONF"; then
  cat >> "$CONF" <<EOF
lxc.environment.runtime: CONTROLARR_BACKUP_ROOT=/Backups
lxc.environment.runtime: CONTROLARR_DB=/data/controlarr.db
lxc.environment.runtime: CONTROLARR_AUTOGROW_INTERVAL=300
lxc.environment.runtime: WEB_DIR=/app/web
lxc.environment.runtime: CONTROLARR_PVE_NODE=$PVE_NODE
lxc.environment.runtime: TZ=Europe/Warsaw
EOF
fi
if [ -n "${PVE_API_URL:-}" ] && ! grep -q 'CONTROLARR_PVE_URL' "$CONF"; then
  echo "lxc.environment.runtime: CONTROLARR_PVE_URL=$PVE_API_URL" >> "$CONF"
  [ -n "${PVE_API_TOKEN_ID:-}" ] && echo "lxc.environment.runtime: CONTROLARR_PVE_TOKEN_ID=$PVE_API_TOKEN_ID" >> "$CONF"
  [ -n "${PVE_API_TOKEN_SECRET:-}" ] && echo "lxc.environment.runtime: CONTROLARR_PVE_TOKEN_SECRET=$PVE_API_TOKEN_SECRET" >> "$CONF"
fi

pct start "$CT_ID" || true
echo "controlarr deployed in CT $CT_ID ($CT_HOSTNAME). Open http://$CT_HOSTNAME.lan:8080"
