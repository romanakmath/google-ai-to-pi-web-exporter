#!/usr/bin/env bash
# Import ALL AI Mode threads from the Takeout export into Pi.
#
#   bin/export-all.sh [options]
#
# Run export-pilot.sh first and check one thread in pi-web before using this.
#
# Steps: dry run of everything into <takeout-dir>/out  ->  summary + math check  ->  confirm  ->  --install
#        ->  optional pi-web restart.  Re-running is safe: identical exports produce identical files.
# Threads are written into ~/.pi/agent/sessions/--<cwd>--/ and show up in pi-web under project <cwd>.
# Options are listed in bin/_common.sh.
set -euo pipefail

. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"
common_args "$@"
check_source
converter_options

OUT="$TAKEOUT_DIR/out"
echo "== dry run: all threads  ->  $OUT"
rm -rf "$OUT"
mkdir -p "$OUT"
if ! python3 "$CONVERTER" "${CONV_OPTS[@]}" --out "$OUT" > "$OUT/run.log" 2>&1; then tail -20 "$OUT/run.log"; exit 1; fi
grep -E "^(entries|validation|KaTeX validation)" "$OUT/run.log"
echo "threads with KaTeX-demoted (Google-mangled) equations: $(grep -c 'demoted (KaTeX' "$OUT/run.log" || true)"

echo
echo "== manifest summary ($OUT/manifest.csv)"
python3 - "$OUT/manifest.csv" <<'PY'
import csv, sys
rows = list(csv.DictReader(open(sys.argv[1], encoding="utf-8")))
capped = [r for r in rows if r["capped_possibly_truncated"] == "True"]
print(f"  threads: {len(rows)}   user turns: {sum(int(r['user_turns']) for r in rows)}   "
      f"assistant turns: {sum(int(r['assistant_turns']) for r in rows)}   "
      f"math spans: {sum(int(r['math_spans']) for r in rows)}")
print(f"  possibly truncated by Google's 100-pairs cap (CAPPED@100 in manifest): {len(capped)}")
print(f"  merged from several snapshots: {sum(1 for r in rows if int(r['snapshots']) > 1)}   "
      f"branches kept as separate threads: {sum(1 for r in rows if r['branch'] == 'True')}")
print(f"  problems: {sum(1 for r in rows if r['problems'])}")
PY

echo
echo "== math check"
python3 "$HERE/check-math.py" "$OUT" | grep -E "^files|total:"

echo
if confirm "Import ALL threads into Pi (project $CWD)?"; then
  echo
  if ! python3 "$CONVERTER" "${CONV_OPTS[@]}" --install --out "$OUT" > "$OUT/install.log" 2>&1; then tail -20 "$OUT/install.log"; exit 1; fi
  grep -E "^(output|validation|KaTeX validation)" "$OUT/install.log"
  echo "Imported $(grep -c '\.jsonl' "$OUT/install.log" || true) sessions."
  echo "Open pi-web (project: $CWD) or run:  pi --cwd '$CWD' --resume"
  if [ "$RESTART" = 1 ]; then restart_pi_web; else
    echo "Tip: if a thread you had open in pi-web still shows old content, restart pi-web (or pass --restart)."
  fi
else
  echo "Dry run only -- nothing written to Pi. Inspect: $OUT"
fi
