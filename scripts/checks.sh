#!/usr/bin/env bash
# Every check this repo has, the same way locally and in CI (ADR-0008).
#
#   scripts/checks.sh               run everything
#   scripts/checks.sh ruff mypy     run some: ruff mypy pytest frontend secrets
#
# Written for bash 3.2 (macOS) as well as newer bash.

set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ALL="ruff mypy pytest frontend secrets"
SKIP=3 # exit status of a check that could not run and may be skipped

# The checks need no key and must never make a paid or traced call.
unset ANTHROPIC_API_KEY LANGSMITH_API_KEY LANGSMITH_TRACING LANGCHAIN_TRACING_V2

if [ -d "$ROOT/backend/venv/bin" ]; then
  PATH="$ROOT/backend/venv/bin:$PATH"
fi

check_ruff() { cd "$ROOT/backend" && ruff check .; }
check_mypy() { cd "$ROOT/backend" && mypy; }
# With the coverage gate: under 100% of lines and branches is a failure (ADR-0010).
check_pytest() {
  cd "$ROOT/backend" || return 1
  if ! python -c 'import pytest_cov' 2>/dev/null; then
    echo "pytest-cov is missing. Run: pip install -r backend/requirements-dev.txt"
    return 1
  fi
  COVERAGE_FILE="$logs/coverage/data" pytest -q --cov --cov-report=term-missing:skip-covered
}

check_frontend() {
  cd "$ROOT/frontend" || return 1
  if [ ! -d node_modules ]; then
    echo "frontend/node_modules is missing. Run: cd frontend && npm ci"
    return 1
  fi
  npm run build
}

check_secrets() {
  cd "$ROOT" || return 1
  if ! command -v gitleaks >/dev/null 2>&1; then
    echo "gitleaks is not installed. macOS: brew install gitleaks"
    echo "Others: https://github.com/gitleaks/gitleaks#installing"
    if [ "${CI:-}" = "true" ]; then return 1; fi
    return $SKIP
  fi

  local status=0
  echo "Git history:"
  if ! gitleaks git --redact --no-banner --report-format json --report-path "$logs/history.json" .; then
    status=1
    list_findings "$logs/history.json"
  fi

  # The working tree: tracked files and new files that git would accept. Ignored
  # files (backend/.env, venv, node_modules) are never copied or read.
  echo "Working tree:"
  local copy="$logs/tree" # inside the one temporary folder, so it is always removed
  mkdir "$copy" || return 1
  if git ls-files -z --cached --others --exclude-standard |
    while IFS= read -r -d '' file; do
      if [ -f "$file" ] && [ ! -L "$file" ]; then
        mkdir -p "$copy/$(dirname "$file")" && cp "$file" "$copy/$file" || exit 1
      fi
    done; then
    if ! gitleaks dir --redact --no-banner --report-format json --report-path "$logs/tree.json" "$copy"; then
      status=1
      list_findings "$logs/tree.json" "$copy/"
    fi
  else
    echo "could not copy the working tree"
    status=1
  fi
  return $status
}

# Where each finding in a gitleaks JSON report is. Never the secret or the text around it.
list_findings() { # report, prefix to drop from file names
  python3 -I - "$1" "${2:-}" <<'PY'
import json
import sys

try:
    with open(sys.argv[1]) as report:
        findings = json.load(report)
except (OSError, ValueError):
    findings = None
if not findings:  # gitleaks writes null when the scan itself went wrong
    sys.exit("gitleaks failed without listing a finding")
for found in findings:
    path = found.get("File", "")
    if sys.argv[2] and path.startswith(sys.argv[2]):
        path = path[len(sys.argv[2]) :]
    commit = found.get("Commit") or "(not committed)"
    print(f"  {found.get('RuleID')}  {path}:{found.get('StartLine')}  {commit}")
PY
}

# The defaults only when there are no arguments: an empty name is an error, not "nothing".
if [ $# -eq 0 ]; then
  names="$ALL"
else
  for name in "$@"; do
    case "$name" in
      ruff | mypy | pytest | frontend | secrets) ;;
      *)
        echo "unknown check: '$name' (choose from: $ALL)" >&2
        exit 2
        ;;
    esac
  done
  names="$*"
fi

logs="$(mktemp -d "${TMPDIR:-/tmp}/checks.XXXXXX")" || exit 1
logs="$(cd "$logs" && pwd -P)" # the real path, as tools report it
pids=""                        # one process group for each check

# Stop whatever is still running, wait for it, then remove the temporary folder.
cleanup() {
  trap '' INT TERM HUP # a second Ctrl-C must not cut this short
  local pid tries=0
  for pid in $pids; do kill -TERM -- "-$pid" 2>/dev/null; done
  for pid in $pids; do
    while kill -0 -- "-$pid" 2>/dev/null; do
      if [ $tries -ge 50 ]; then # still there after about 5 seconds
        kill -KILL -- "-$pid" 2>/dev/null
        break
      fi
      tries=$((tries + 1))
      sleep 0.1
    done
  done
  wait 2>/dev/null
  rm -rf "$logs"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

# Run all at once. Each writes to its own log, and writes its status when done.
# `set -m` puts each in its own process group, so its whole tree can be stopped.
set -m
for name in $names; do
  (
    set +m # what a check starts stays in its group
    ("check_$name") >"$logs/$name.log" 2>&1
    echo $? >"$logs/$name.tmp"
    mv "$logs/$name.tmp" "$logs/$name.status"
  ) </dev/null &
  pids="$pids $!"
  echo $! >"$logs/$name.pid"
done
set +m

# Print each log whole, as its check finishes.
pending="$names"
while [ -n "$pending" ]; do
  still=""
  for name in $pending; do
    # Whether it has ended is asked first: a status written in between is then still seen.
    ended=yes
    if kill -0 "$(cat "$logs/$name.pid")" 2>/dev/null; then ended=no; fi
    if [ -f "$logs/$name.status" ]; then
      printf '\n===== %s =====\n' "$name"
      cat "$logs/$name.log"
    elif [ $ended = yes ]; then # killed, or the disk is full: no status will come
      printf '\n===== %s =====\n' "$name"
      cat "$logs/$name.log"
      echo "$name stopped before it finished"
    else
      still="$still $name"
    fi
  done
  pending="${still# }"
  if [ -n "$pending" ]; then sleep 0.2; fi
done
wait

printf '\n===== summary =====\n'
failed=0
for name in $names; do
  case "$(cat "$logs/$name.status" 2>/dev/null)" in # no status counts as a failure
    0) result="pass" ;;
    "$SKIP") if [ "$name" = secrets ]; then result="skipped"; else result="FAIL"; failed=1; fi ;;
    *) result="FAIL"; failed=1 ;;
  esac
  printf '%-10s %s\n' "$name" "$result"
done
exit $failed
