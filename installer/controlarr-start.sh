#!/bin/sh
set -e

mkdir -p /var/lib/controlarr/backups

# NFSv3 server (unfs3) exports the backups folder on this container's rootfs.
# Unprivileged containers cannot use Ganesha's open_by_handle_at (needs
# CAP_DAC_READ_SEARCH in the initial user namespace); unfs3 is userspace and
# only needs ordinary file access plus ports 111/2049 in its own netns.
rpcbind -w >/var/log/rpcbind.log 2>&1 &
sleep 1
unfsd -d -t -s -e /etc/exports -i /run/unfsd.pid >/var/log/unfsd.log 2>&1 &

exec uvicorn app.main:app --host 0.0.0.0 --port 8080
