#!/usr/bin/env bash
# Provision the controlarr LXC on a Proxmox node and start the control app.
# Usage (on Proxmox host): bash installer/install-controllarr.sh
set -euo pipefail

CT_ID="${CT_ID:-$(pvesh get /cluster/nextid 2>/dev/null || echo 150)}"
HOSTNAME="${HOSTNAME:-controlarr-dev}"
BRIDGE="${BRIDGE:-vmbr0}"
STORAGE="${STORAGE:-local-lvm}"
TEMPLATE="${TEMPLATE:-local:vztmpl/debian-13-standard_13.1-2_amd64.tar.zst}"
DISK_GB="${DISK_GB:-8}"
CORES="${CORES:-1}"
MEMORY_MB="${MEMORY_MB:-1024}"
REPO_URL="${REPO_URL:-https://github.com/Mikec78660/controlarr.git}"
BRANCH="${BRANCH:-main}"
APP_DIR="/opt/controlarr"
MEDIA_ROOT="${MEDIA_ROOT:-/mnt/storage/dev-media}"
SCRATCH_ROOT="${SCRATCH_ROOT:-/mnt/storage/dev-scratch}"
BACKUP_ROOT="${BACKUP_ROOT:-/mnt/storage/dev-backups}"

if pct status "$CT_ID" >/dev/null 2>&1; then
  echo "CT $CT_ID already exists; starting it"
  pct start "$CT_ID" || true
else
  TPL_STORAGE="${TEMPLATE%%:*}"
  if ! pveam list "$TPL_STORAGE" 2>/dev/null | grep -q "$(basename "$TEMPLATE")"; then
    echo "Template $TEMPLATE not found; check pveam available and download it first" >&2
    exit 1
  fi
  pct create "$CT_ID" "$TEMPLATE" \
    --hostname "$HOSTNAME" \
    --cores "$CORES" --memory "$MEMORY_MB" --swap 512 \
    --rootfs "$STORAGE:$DISK_GB" \
    --net0 "name=eth0,bridge=$BRIDGE,ip=dhcp,type=veth" \
    --features nesting=1,keyctl=1 \
    --unprivileged 1 \
    --onboot 1 \
    --ostype debian
  pct start "$CT_ID"
fi

# Standard mount schema mp0..mp3 (host-managed binds; NFS mounts live on the Proxmox host)
if [ -d "$MEDIA_ROOT/Movies" ]; then
  pct set "$CT_ID" -mp0 "$MEDIA_ROOT/Movies,mp=/Media/Movies" >/dev/null 2>&1 || true
  pct set "$CT_ID" -mp1 "$MEDIA_ROOT/TV,mp=/Media/TV" >/dev/null 2>&1 || true
  pct set "$CT_ID" -mp2 "$MEDIA_ROOT/Music,mp=/Media/Music" >/dev/null 2>&1 || true
fi
if [ -d "$SCRATCH_ROOT" ]; then
  pct set "$CT_ID" -mp3 "$SCRATCH_ROOT,mp=/Scratch" >/dev/null 2>&1 || true
fi
if [ -d "$BACKUP_ROOT" ]; then
  pct set "$CT_ID" -mp4 "$BACKUP_ROOT,mp=/Backups" >/dev/null 2>&1 || true
fi

echo "Waiting for DHCP lease..."
for i in $(seq 1 30); do
  IP=$(pct exec "$CT_ID" -- hostname -I 2>/dev/null | cut -d' ' -f1 || true)
  [ -n "$IP" ] && break
  sleep 2
done
echo "CT $CT_ID IP: ${IP:-unknown}"

pct exec "$CT_ID" -- sh -c '
  set -e
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq ca-certificates curl git docker.io docker-compose >/dev/null
  systemctl enable --now docker
'

CLONE_URL="$REPO_URL"
if [ -n "${GITHUB_TOKEN:-}" ]; then
  CLONE_URL="https://x-access-token:${GITHUB_TOKEN}@github.com/Mikec78660/controlarr.git"
fi
pct exec "$CT_ID" -- sh -c "
  set -e
  rm -rf $APP_DIR
  git clone -q --branch $BRANCH '$CLONE_URL' $APP_DIR
  cd $APP_DIR
  git remote set-url origin '$REPO_URL'
  mkdir -p data backups
  docker compose up -d --build
"
echo "controlarr deployed in CT $CT_ID ($HOSTNAME). Open http://$HOSTNAME.lan:8080"
