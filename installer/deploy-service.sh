#!/usr/bin/env bash
# Provisions a service LXC from the controlarr catalog (skeleton; extended as apps are wired).
# Usage: deploy-service.sh <app> [slug] [ct-id]
set -euo pipefail
APP="${1:?usage: deploy-service.sh <app> [slug] [ct-id]}"
SLUG="${2:-$APP}"
CT_ID="${3:-}"

echo "deploy-service: app=$APP slug=$SLUG ct=${CT_ID:-auto}"
echo "This skeleton will create the LXC with standard mp0-mp4, install Docker, and register the instance with controlarr."
echo "Catalog entry:"
python3 - "$APP" <<'PY'
import json,sys
sys.path.insert(0, "/opt/controlarr")
PY
