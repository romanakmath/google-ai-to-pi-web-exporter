#!/usr/bin/env bash
# Convert ONE AI Mode thread and (after confirmation) import it into Pi -- use this first to verify
# the mapping on your own data before importing everything.
#
#   bin/export-pilot.sh '<regex that matches the thread>' [options]
#
# Example:
#   bin/export-pilot.sh 'a word from the thread' --takeout-dir ~/google-takeout --cwd ~/projects/foo
#
# Steps: dry run into <takeout-dir>/out-pilot  ->  math check  ->  confirm  ->  --install  ->  optional restart.
# Afterwards open pi-web (project = --cwd) or run `pi --resume` in that folder and compare the thread
# with the original in Google AI Mode.  Options are listed in bin/_common.sh.
set -euo pipefail

. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"
common_args "$@"
MATCH="${POSITIONAL# }"
[ -n "$MATCH" ] || { echo "usage: export-pilot.sh '<regex>' [--takeout-dir DIR] [--cwd DIR] [--tz ZONE] [--yes] [--restart] [--include-empty]" >&2; exit 1; }
check_source
converter_options

OUT="$TAKEOUT_DIR/out-pilot"
echo "== dry run: threads matching '$MATCH'  ->  $OUT"
rm -rf "$OUT"
python3 "$CONVERTER" "${CONV_OPTS[@]}" --match "$MATCH" --out "$OUT" | grep -vE "^\s+demoted"

echo
echo "== math check"
python3 "$HERE/check-math.py" "$OUT" | head -12

N=$(ls "$OUT"/*.jsonl 2>/dev/null | wc -l | tr -d ' ')
[ "$N" -gt 0 ] || { echo "nothing matched '$MATCH' -- try a shorter regex (it is matched against thread titles and text)"; exit 1; }
[ "$N" -eq 1 ] || echo "NOTE: $N threads matched; all of them would be imported."

if confirm "Import this/these thread(s) into Pi (project $CWD)?"; then
  echo
  python3 "$CONVERTER" "${CONV_OPTS[@]}" --match "$MATCH" --install --out "$OUT" | grep -vE "^\s+demoted"
  echo
  echo "Imported. Open pi-web (project: $CWD) or run:  pi --cwd '$CWD' --resume"
  if [ "$RESTART" = 1 ]; then restart_pi_web; fi
else
  echo "Dry run only -- nothing written to Pi. Inspect: $OUT"
fi
