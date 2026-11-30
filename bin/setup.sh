#!/usr/bin/env bash
# One-time setup for the exporter: check Python + Node and install KaTeX (the version pi-web bundles)
# into a local cache so the converter can validate every reconstructed math span.
#
#   bin/setup.sh
#
# KATEX_DIR (default ~/.cache/ai-mode-to-pi) is where node_modules/katex is installed.
set -euo pipefail

KATEX_DIR="${KATEX_DIR:-$HOME/.cache/ai-mode-to-pi}"

echo "== python3"
python3 - <<'PY'
import sys
assert sys.version_info >= (3, 9), "Python 3.9 or newer is required (zoneinfo)"
print("python", sys.version.split()[0])
PY

echo "== node"
command -v node >/dev/null || { echo "node is required (https://nodejs.org)"; exit 1; }
node -v

echo "== katex -> $KATEX_DIR/node_modules/katex"
if [ ! -d "$KATEX_DIR/node_modules/katex" ]; then
  mkdir -p "$KATEX_DIR"
  (cd "$KATEX_DIR" && [ -f package.json ] || npm init -y >/dev/null && npm install --no-audit --no-fund katex@0.16.47)
fi
KATEX_DIR="$KATEX_DIR" node -e "console.log('katex', require(process.env.KATEX_DIR + '/node_modules/katex').version)"

echo "== pi (optional, only needed to import into the pi coding agent)"
if command -v pi >/dev/null; then
  echo "pi $(pi --version 2>/dev/null | head -1)"
else
  echo "pi not found on PATH -- the dry run still works, --install needs ~/.pi/agent/sessions/"
fi
echo
echo "Done. Next: bin/unpack-takeout.sh <takeout.zip>, then bin/export-pilot.sh '<thread regex>'"
