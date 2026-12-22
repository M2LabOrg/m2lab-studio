#!/usr/bin/env bash
# Run M2Lab Studio on this computer without Docker (macOS and Linux).
#
#   scripts/run-local.sh            set up (first time only) and open Studio
#   scripts/run-local.sh --demo     same, and put the sample files in the inbox
#   scripts/run-local.sh --port 5002 --no-browser
#
# The first run creates a private Python environment in .venv (nothing is installed system-wide)
# and installs Studio into it, which takes a few minutes. Later runs start in seconds.
# Works with macOS's own bash 3.2, so keep it simple: no associative arrays, no mapfile.
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT=$(pwd)
VENV="$ROOT/.venv"
PORT=${PORT:-5001}
DEMO=0
BROWSER=1

while [ $# -gt 0 ]; do
  case "$1" in
    --demo) DEMO=1 ;;
    --port) PORT="$2"; shift ;;
    --port=*) PORT="${1#--port=}" ;;
    --no-browser) BROWSER=0 ;;
    -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)"; exit 2 ;;
  esac
  shift
done

say() { printf '\n  %s\n' "$*"; }

# Python versions Studio is tested with. Newer ones may lack ready-made packages for some parts.
PY_OK_MIN=11
PY_OK_MAX=13

py_minor() {  # prints the minor version of a python 3 interpreter, or nothing
  "$1" -c 'import sys; print(sys.version_info[1] if sys.version_info[0] == 3 else "")' 2>/dev/null || true
}

# SQLite 3.51.0 and 3.51.1 can freeze programs that use a database from several threads at once,
# as Studio does (fixed in 3.51.2: https://sqlite.org/releaselog/3_51_2.html). Homebrew's Python
# uses Homebrew's SQLite, so it can have one of these. uv's own Python never shipped them.
sqlite_freezes() {  # succeeds if this Python uses one of those versions
  "$1" -c 'import sqlite3, sys; sys.exit(sqlite3.sqlite_version_info[:3] not in ((3, 51, 0), (3, 51, 1)))' 2>/dev/null
}

find_python() {
  local c m
  for c in python3.12 python3.13 python3.11 \
           /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.11 \
           /usr/local/bin/python3.12 /usr/local/bin/python3.13 /usr/local/bin/python3.11 python3; do
    command -v "$c" >/dev/null 2>&1 || continue
    m=$(py_minor "$c")
    if [ -n "$m" ] && [ "$m" -ge $PY_OK_MIN ] && [ "$m" -le $PY_OK_MAX ] &&
       { [ -n "${FREEZE_OK:-}" ] || ! sqlite_freezes "$c"; }; then
      command -v "$c"
      return 0
    fi
  done
  return 1
}

find_uv() {
  command -v uv 2>/dev/null && return 0
  for c in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" /opt/homebrew/bin/uv; do
    [ -x "$c" ] && { echo "$c"; return 0; }
  done
  return 1
}

explain_python() {
  cat <<EOF

  M2Lab Studio needs Python 3.$PY_OK_MIN to 3.$PY_OK_MAX, and this computer doesn't have it yet.
  (A Mac comes with an older Python 3.9, which is too old.)

  The easiest fix is "uv", a small free tool that downloads the right Python just for Studio.
  It needs no admin password and changes nothing else on your computer. To install it, run:

      curl -LsSf https://astral.sh/uv/install.sh | sh

  then run this command again. Other ways, if you prefer:
      - Homebrew (https://brew.sh):  brew install python@3.12
      - The installer from https://www.python.org/downloads/ (choose 3.12)

EOF
}

explain_sqlite() {
  cat <<EOF

  The Python on this computer uses a version of SQLite (3.51.0 or 3.51.1) with a fault that can
  make Studio freeze. Either of these fixes it:
      - Install "uv", a small free tool that gives Studio its own Python:
            curl -LsSf https://astral.sh/uv/install.sh | sh
      - If your Python came from Homebrew:  brew update && brew upgrade sqlite

  Then run this command again.

EOF
}

offer_uv() {  # asks first; does nothing when there is nobody to answer
  [ -t 0 ] && [ -t 1 ] || return 0
  local answer
  printf '  Install uv now? [Y/n] '
  read -r answer || answer=n
  case "$answer" in
    ""|y|Y|yes|Yes)
      curl -LsSf https://astral.sh/uv/install.sh | sh || true
      UV=$(find_uv || true)
      ;;
  esac
}

make_venv() {
  if [ -n "$UV" ]; then
    # Prefer uv's own Python 3.12, downloaded if needed: left to choose, uv may pick Homebrew's
    UV_PYTHON_PREFERENCE=only-managed "$UV" venv --quiet --seed --python 3.12 "$VENV" && return 0
    [ -n "$PY" ] || return 1
    say "Could not download Python, so using the one already on this computer."
    "$UV" venv --quiet --seed --python "$PY" "$VENV"
  else
    "$PY" -m venv "$VENV"
  fi
}

# While .venv is being replaced, the old one waits here and comes back if anything goes wrong.
OLD_VENV="$ROOT/.venv-replaced"
restore_venv() {
  if [ -d "$OLD_VENV" ]; then
    rm -rf "$VENV"
    mv "$OLD_VENV" "$VENV"
    say "The new Python could not be set up, so the previous one was put back. Studio may still freeze."
    say "Check your internet connection and run this command again."
  fi
}

# ── 1. A private Python environment in .venv ──────────────────────────────────
UV=$(find_uv || true)
if [ -x "$VENV/bin/python" ]; then
  m=$(py_minor "$VENV/bin/python")
  if [ -z "$m" ] || [ "$m" -lt $PY_OK_MIN ]; then
    say "The existing .venv uses an old Python. Making a new one..."
    rm -rf "$VENV"
  fi
fi

PY=$(find_python || true)

if [ -x "$VENV/bin/python" ] && sqlite_freezes "$VENV/bin/python"; then
  if [ -z "$UV" ] && [ -z "$PY" ]; then
    explain_sqlite
    offer_uv
  fi
  if [ -n "$UV" ] || [ -n "$PY" ]; then
    say "Studio's Python has a fault that can make Studio freeze. Replacing it (your files and jobs are not touched)."
    say "If you added your own packages to .venv, install them again afterwards."
    rm -rf "$OLD_VENV"
    trap restore_venv EXIT
    trap 'exit 130' INT TERM
    mv "$VENV" "$OLD_VENV"
  else
    say "Starting anyway. If Studio stops responding, press Ctrl+C and follow the steps above."
  fi
fi

if [ ! -x "$VENV/bin/python" ]; then
  if [ -z "$UV" ] && [ -z "$PY" ]; then
    if FREEZE_OK=1 find_python >/dev/null; then
      explain_sqlite
    else
      explain_python
    fi
    offer_uv
    if [ -z "$UV" ]; then
      exit 1
    fi
  fi
  [ -d "$OLD_VENV" ] || say "First run: setting up Python for M2Lab Studio in .venv (only this folder is changed)."
  make_venv
fi

# ── 2. Install or update Studio (skipped when nothing changed) ──────────────────
STAMP="$VENV/.m2lab-installed"
want=$(cat client/requirements.txt studio/pyproject.toml | cksum | cut -d' ' -f1)
have=$(cat "$STAMP" 2>/dev/null || true)
if [ "$want" != "$have" ] || ! [ -x "$VENV/bin/m2lab" ]; then
  say "Installing M2Lab Studio and its parts. This takes a few minutes the first time..."
  if [ -n "$UV" ]; then
    "$UV" pip install --quiet --python "$VENV/bin/python" -r client/requirements.txt -e "./studio[demo,preview,scan,swarm]"
  else
    "$VENV/bin/python" -m pip install --quiet --upgrade pip
    "$VENV/bin/python" -m pip install --quiet -r client/requirements.txt -e "./studio[demo,preview,scan,swarm]"
  fi
  echo "$want" > "$STAMP"
  say "Installed."
fi
if [ -d "$OLD_VENV" ]; then  # the replacement works, so the old one can go
  rm -rf "$OLD_VENV"
fi
trap - EXIT INT TERM

# ── 3. Folders, samples, and a free port ───────────────────────────────────────
mkdir -p inbox outbox
export M2LAB_INBOX="$ROOT/inbox" M2LAB_OUTBOX="$ROOT/outbox"
export M2LAB_INBOX_LABEL="the inbox folder in $(basename "$ROOT")"

if [ "$DEMO" = 1 ]; then
  "$VENV/bin/m2lab" samples "$ROOT/inbox" >/dev/null
  say "Sample files added to the inbox folder."
fi

if ! "$VENV/bin/python" - "$PORT" <<'EOF'
import socket, sys
s = socket.socket()
try:
    s.bind(("127.0.0.1", int(sys.argv[1])))
except OSError:
    sys.exit(1)
EOF
then
  say "Port $PORT is already in use. Is Studio already running (maybe in Docker: make stop)?"
  say "Or use another port:  scripts/run-local.sh --port 5002"
  exit 1
fi

say "M2Lab Studio is starting at http://localhost:$PORT/studio"
say "Drop files in the 'inbox' folder or drag them onto the page. Press Ctrl+C here to stop."
echo ""
args=(studio --port "$PORT")
[ "$BROWSER" = 1 ] || args+=(--no-browser)
exec "$VENV/bin/m2lab" "${args[@]}"
