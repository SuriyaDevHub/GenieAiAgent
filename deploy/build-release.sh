#!/usr/bin/env bash
# Build an offline release zip for the Windows Server (UAT/PROD) from a machine with npm + PyPI access.
#   deploy/build-release.sh 0.1.0      ->  dist/genie-ai-0.1.0.zip
# Contents: src/, config/ (defaults), static/ (built UI), requirements-windows.lock, wheelhouse/ (win_amd64, cp313),
#           deploy/windows/ templates, VERSION, SHA256SUMS. No .env, no secrets, no data.
set -euo pipefail
VER="${1:?usage: build-release.sh <version>}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/dist/genie-ai-$VER"
rm -rf "$OUT" "$OUT.zip"; mkdir -p "$OUT"

echo "== tests";      (cd "$ROOT/backend" && .venv/bin/python -m pytest -q)
echo "== web UI";     (cd "$ROOT/frontend" && npm ci --silent && npm run build --silent)
echo "== copy";       cp -r "$ROOT/backend/src" "$ROOT/backend/config" "$ROOT/backend/static" "$OUT/"
cp "$ROOT/backend/requirements-windows.lock" "$OUT/"; mkdir -p "$OUT/deploy"; cp -r "$ROOT/deploy/windows" "$OUT/deploy/"
find "$OUT/src" -name "__pycache__" -type d -prune -exec rm -rf {} +
echo "$VER $(git -C "$ROOT" rev-parse --short HEAD)" > "$OUT/VERSION"
echo "== wheelhouse"; python3 -m pip download -q --no-deps -r "$OUT/requirements-windows.lock" -d "$OUT/wheelhouse" \
                        --platform win_amd64 --python-version 3.13 --only-binary=:all:
(cd "$OUT" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS)
(cd "$ROOT/dist" && zip -qr "genie-ai-$VER.zip" "genie-ai-$VER")
echo "== done: dist/genie-ai-$VER.zip ($(du -h "$OUT.zip" | cut -f1))"
