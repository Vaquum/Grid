#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
root=$(mktemp -d "$PWD/dist/scheduler.XXXXXX")
export GRID_ARROW_DIR="$root/bars"
mkdir "$GRID_ARROW_DIR" "$root/output"
chmod 777 "$GRID_ARROW_DIR" "$root/output"
touch "$GRID_ARROW_DIR/probe"
cat > "$root/override.yml" <<EOF
services:
  scheduler:
    image: grid-backlog-smoke
    volumes:
      - $root/output:/opt/conduit
EOF
compose() {
    docker compose -p "grid-proof-$$" -f docker-compose.yml \
        -f "$root/override.yml" --profile serving "$@"
}
cleanup_scheduler() {
    compose down -v
}
trap cleanup_scheduler EXIT
compose up -d --no-deps --no-build --wait --wait-timeout 90 scheduler
compose exec -T scheduler sh -ec '
    test -f /opt/arrow/probe
    if touch /opt/arrow/write-test; then exit 1; fi
    test -s /opt/conduit/serving_manifest.json
'
test -s "$root/output/serving_manifest.json"
docker run --rm --network none --read-only --user 65534:65534 \
    -v "$root/output:/opt/conduit:ro" --entrypoint python \
    grid-backlog-smoke -m grid.serving_health /opt/conduit/serving_manifest.json
docker run --rm --network none --read-only --user 65534:65534 \
    -v "$root/output:/opt/conduit:ro" --entrypoint python -i \
    grid-backlog-smoke - <<'PY'
import os
import time
from pathlib import Path

path = Path('/opt/conduit/serving_manifest.json')
with path.open() as held:
    original = os.fstat(held.fileno())
    assert os.path.samestat(original, path.stat())
    deadline = time.monotonic() + 90
    while os.path.samestat(original, path.stat()):
        assert time.monotonic() < deadline, 'manifest did not advance'
        time.sleep(1)
PY
