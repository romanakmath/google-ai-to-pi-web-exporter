#!/usr/bin/env bash
# Shared helpers for export-pilot.sh / export-all.sh (sourced, not executed directly).
#
# Common options (both scripts):
#   --takeout-dir DIR   folder that contains unpacked/Takeout/...   (default: $TAKEOUT_DIR or ./google-takeout)
#   --cwd DIR           project folder the sessions belong to in pi-web  (default: current directory)
#   --tz ZONE           IANA time zone of the Takeout timestamps       (default: this machine's zone; only
#                       needed for the HTML export -- the JSON export has exact UTC timestamps)
#   --yes               no interactive confirmation
#   --restart           restart pi-web after installing (drops its in-memory copies of open threads)
#   --include-empty     also import "Searched for ..." items that have no saved answer
#
# If <takeout-dir>/manual/patches.json exists it is applied (manual repairs for tokens Google dropped,
# see patches.example.json in the repository).
#
# The Takeout export contains your complete conversation history and session tokens: never commit
# unpacked/ or out*/ anywhere (the repo's .gitignore already excludes them).

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONVERTER="$HERE/ai-mode-to-pi.py"
TAKEOUT_DIR="${TAKEOUT_DIR:-./google-takeout}"
CWD="$(pwd)"
TZ_OPT=""
ASSUME_YES=0
RESTART=0
INCLUDE_EMPTY=""
POSITIONAL=""

common_args() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --takeout-dir) TAKEOUT_DIR="$2"; shift 2 ;;
      --cwd) CWD="$2"; shift 2 ;;
      --tz) TZ_OPT="$2"; shift 2 ;;
      --yes|-y) ASSUME_YES=1; shift ;;
      --restart) RESTART=1; shift ;;
      --include-empty) INCLUDE_EMPTY="--include-empty"; shift ;;
      -h|--help) sed -n '2,20p' "${BASH_SOURCE[1]}"; exit 0 ;;
      *) POSITIONAL="$POSITIONAL $1"; shift ;;
    esac
  done
}

# bash array: the Takeout path contains spaces, so never word-split it.
# The JSON export is preferred (exact timestamps, nothing scraped); it holds the same rendered HTML as the .html file.
converter_options() {
  local base="$TAKEOUT_DIR/unpacked/Takeout/My Activity/AI Mode"
  local src="$base/MyActivity.html"
  if [ -f "$base/MyActivity.json" ]; then src="$base/MyActivity.json"; fi
  CONV_OPTS=(--src "$src" --cwd "$CWD")
  if [ -n "$TZ_OPT" ]; then CONV_OPTS+=(--tz "$TZ_OPT"); fi
  if [ -n "$INCLUDE_EMPTY" ]; then CONV_OPTS+=("$INCLUDE_EMPTY"); fi
  if [ -f "$TAKEOUT_DIR/manual/patches.json" ]; then CONV_OPTS+=(--patches "$TAKEOUT_DIR/manual/patches.json"); fi
  return 0
}

check_source() {
  local base="$TAKEOUT_DIR/unpacked/Takeout/My Activity/AI Mode"
  if [ ! -f "$base/MyActivity.json" ] && [ ! -f "$base/MyActivity.html" ]; then
    echo "Takeout file not found: $base/MyActivity.{json,html}" >&2
    echo "Run bin/unpack-takeout.sh <takeout.zip> first (or pass --takeout-dir DIR). See README.md section 1-2." >&2
    exit 1
  fi
  command -v node >/dev/null || echo "WARNING: node not found -- KaTeX validation will be skipped (run bin/setup.sh)" >&2
}

confirm() {
  if [ "$ASSUME_YES" = 1 ]; then return 0; fi
  local reply=""
  read -r -p "$* [y/N] " reply 2>/dev/null </dev/tty || { echo "(no terminal -- pass --yes to confirm)"; return 1; }
  [[ "$reply" =~ ^[Yy]$ ]]
}

restart_pi_web() {
  # pi-web keeps a thread that was opened in the browser in memory and keeps serving that copy even
  # after the file changed. A restart is the clean way to make re-imported threads show up.
  local label="gui/$(id -u)/com.agegr.pi-web"
  if launchctl print "$label" >/dev/null 2>&1; then
    launchctl kickstart -k "$label" && echo "pi-web restarted ($label)"
  else
    echo "Restart pi-web (the process serving the web UI) so it drops in-memory copies of open threads."
  fi
}
