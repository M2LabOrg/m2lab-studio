#!/usr/bin/env bash
# Is the published release, and so the ready-made Docker image, behind main?
#
#   scripts/check-release.sh            exit 0: up to date, or the changes are recent. exit 10: time for a release
#   MAX_DAYS=30 scripts/check-release.sh
#
# It counts only changes to files that people run. The oldest one may wait MAX_DAYS (default 14).
# The Release reminder workflow runs this every Monday. It needs the full history and the tags.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

MAX_DAYS=${MAX_DAYS:-14}
SHIPPED=(client studio/m2lab studio/pyproject.toml servers docker Dockerfile docker-compose.yml)

tag=$(git tag --list 'v[0-9]*.[0-9]*.[0-9]*' --sort=-version:refname --merged HEAD | grep -v -- - | head -1 || true)
if [[ -z "$tag" ]]; then
  echo "No release tag found. Fetch the tags first: git fetch --tags" >&2
  exit 2
fi

times=$(git log --first-parent --format=%ct "$tag..HEAD" -- "${SHIPPED[@]}")
if [[ -z "$times" ]]; then
  echo "The latest release, $tag, has everything that is on main."
  exit 0
fi
changes=$(wc -l <<<"$times" | tr -d ' ')
oldest=$(sort -n <<<"$times" | head -1)
days=$(( ($(date +%s) - oldest) / 86400 ))
echo "Changes on main since $tag: $changes. The oldest has waited $days day(s)."
if (( days >= MAX_DAYS )); then
  echo "People who run the ready-made Docker image do not have them yet, so it is time for a new release."
  exit 10
fi
echo "That is recent enough: a reminder comes after $MAX_DAYS days."
