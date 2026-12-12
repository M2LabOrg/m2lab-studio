#!/usr/bin/env bash
# Fail if the repository tracks (or a commit would add) data that belongs to whoever runs the app:
# search indexes, databases, chat sessions, uploads, inbox/outbox, logs, secrets, or large binaries.
#
#   scripts/check-no-personal-data.sh            check every tracked file (CI)
#   scripts/check-no-personal-data.sh --staged   check only files staged for commit (pre-commit hook)
#
# A file that really must be committed can be listed in .data-allowlist (one path per line).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

MAX_BYTES=${MAX_BYTES:-2000000}
PATTERN='(\.(db|sqlite|sqlite3|db-wal|db-shm)$)|(^|/)sessions\.json$|^client/(kb_data|logs|projects)/|^(inbox|outbox)/|(^|/)uploads/|(^|/)\.state/|(^|/)\.env$|(^|/)config\.json$|\.(pem|key|p12)$|pairing-code$|(^|/)lessons\.json$'

if [[ "${1:-}" == "--staged" ]]; then
  files=$(git diff --cached --name-only --diff-filter=ACMR)
else
  files=$(git ls-files)
fi
allow=$(cat .data-allowlist 2>/dev/null | sed '/^#/d;/^$/d' || true)

bad=()
while IFS= read -r f; do
  [[ -z "$f" ]] && continue
  if [[ -n "$allow" ]] && grep -qxF "$f" <<<"$allow"; then continue; fi
  if [[ "$f" =~ $PATTERN ]]; then
    bad+=("$f  (app data or secrets)")
    continue
  fi
  if [[ "${1:-}" == "--staged" ]]; then
    size=$(git cat-file -s ":$f" 2>/dev/null || echo 0)
  else
    size=$(git cat-file -s "HEAD:$f" 2>/dev/null || wc -c <"$f" 2>/dev/null || echo 0)
  fi
  if (( size > MAX_BYTES )); then
    bad+=("$f  (larger than $((MAX_BYTES / 1000000)) MB)")
  fi
done <<<"$files"

if (( ${#bad[@]} )); then
  echo "These files look like personal or runtime data and must not be committed:" >&2
  printf '  %s\n' "${bad[@]}" >&2
  echo "Unstage them (git rm --cached <file>) and add them to .gitignore." >&2
  echo "If one really belongs in the repo, add its path to .data-allowlist and say why in the PR." >&2
  exit 1
fi
echo "No personal or runtime data in $( [[ "${1:-}" == "--staged" ]] && echo "this commit" || echo "the repository" )."
