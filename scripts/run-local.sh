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

find_python() {
  local c m
  for c in python3.12 python3.13 python3.11 \
           /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.11 \
           /usr/local/bin/python3.12 /usr/local/bin/python3.13 /usr/local/bin/python3.11 python3; do
    command -v "$c" >/dev/null 2>&1 || continue
    m=$(py_minor "$c")
    if [ -n "$m" ] && [ "$m" -ge $PY_OK_MIN ] && [ "$m" -le $PY_OK_MAX ]; then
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

# ── 1. A private Python environment in .venv ──────────────────────────────────
UV=$(find_uv || true)
if [ -x "$VENV/bin/python" ]; then
  m=$(py_minor "$VENV/bin/python")
  if [ -z "$m" ] || [ "$m" -lt $PY_OK_MIN ]; then
    say "The existing .venv uses an old Python. Making a new one..."
    rm -rf "$VENV"
  fi
fi

if [ ! -x "$VENV/bin/python" ]; then
  PY=$(find_python || true)
  if [ -z "$UV" ] && [ -z "$PY" ]; then
    explain_python
    if [ -t 0 ] && [ -t 1 ]; then
      printf '  Install uv now? [Y/n] '
      read -r answer || answer=n
      case "$answer" in
        ""|y|Y|yes|Yes)
          curl -LsSf https://astral.sh/uv/install.sh | sh
          UV=$(find_uv || true)
          ;;
      esac
    fi
    if [ -z "$UV" ]; then
      exit 1
    fi
  fi
  say "First run: setting up Python for M2Lab Studio in .venv (only this folder is changed)."
  if [ -n "$UV" ]; then
    # uv downloads Python 3.12 if this computer doesn't have a suitable one
    "$UV" venv --quiet --seed --python 3.12 "$VENV"
  else
    "$PY" -m venv "$VENV"
  fi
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
