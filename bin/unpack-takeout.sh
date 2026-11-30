#!/usr/bin/env bash
# Unpack a Google Takeout zip into ./unpacked/ (that is where the converter looks by default).
#
#   bin/unpack-takeout.sh <takeout.zip> [dest-dir]
#
set -euo pipefail

zip="${1:?usage: unpack-takeout.sh <takeout.zip> [dest-dir]}"
dest="${2:-unpacked}"
[ -f "$zip" ] || { echo "not a file: $zip" >&2; exit 1; }

echo "== $zip"
unzip -l "$zip" | grep -E "My ?Activity|MyActivity" || true
mkdir -p "$dest"
unzip -o -q "$zip" -d "$dest"
echo "== unpacked into $dest/"
find "$dest" -name "MyActivity.html" -exec ls -la {} \;
echo
echo "AI Mode threads (default source): $dest/Takeout/My Activity/AI Mode/MyActivity.html"
echo "If that file is missing you exported the wrong Takeout product -- see README.md section 1."
