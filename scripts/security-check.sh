#!/usr/bin/env bash
# Local security checks for M2Lab Studio: `make security`.
# Runs on your computer, no GitHub Actions needed. Needs uv (https://docs.astral.sh/uv/).
# Exits non-zero if any check finds something.
set -u
cd "$(git rev-parse --show-toplevel)"
fail=0
step() { printf '\n== %s\n' "$1"; }

step "App data, secrets and large files in tracked files"
scripts/check-no-personal-data.sh || fail=1

step "Secrets in the git history"
if command -v gitleaks >/dev/null 2>&1; then
  gitleaks git --no-banner --redact . || fail=1
else
  echo "gitleaks is not installed, so this step was skipped (macOS: brew install gitleaks)."
fi

step "Python code (bandit, medium and high severity)"
if uvx -q bandit -r studio/m2lab client -ll -q 2>/dev/null; then echo "No issues."; else fail=1; fi

step "Known vulnerabilities in locked dependencies (pip-audit)"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for lock in $(git ls-files '*uv.lock'); do
  dir=$(dirname "$lock")
  (cd "$dir" && uv export --frozen --no-hashes --no-emit-project --all-extras -q) > "$tmp/req.txt" 2>/dev/null || {
    echo "$dir: could not read uv.lock"; fail=1; continue; }
  if out=$(uvx -q pip-audit -r "$tmp/req.txt" --no-deps --disable-pip --progress-spinner off 2>/dev/null); then
    echo "$dir: no known vulnerabilities"
  else
    echo "$dir:"; echo "$out"; fail=1
  fi
done
if [ -s client/requirements.txt ]; then
  if uvx -q pip-audit -r client/requirements.txt --progress-spinner off >/dev/null 2>&1; then
    echo "client: no known vulnerabilities"; else echo "client: run 'uvx pip-audit -r client/requirements.txt' for details"; fail=1; fi
fi

echo
if [ "$fail" = 0 ]; then echo "All security checks passed."; else echo "Some security checks failed (see above)."; fi
exit "$fail"
