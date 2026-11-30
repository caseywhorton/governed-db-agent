#!/usr/bin/env bash
# Runs every test suite and prints a summary.
#
#   bash run_tests.sh                 everything (Postgres parts are skipped if the database is not up)
#   bash run_tests.sh --no-postgres   only the suites that need no database
#
# For the full run, start the database first (docker compose up -d db) and export the reviewer
# password in this shell: export POSTGRES_REVIEWER_PASSWORD=...
# The Postgres tests create and drop scratch tables in the analyst_ws schema, so use a
# development database. phase12_check.py is not included, because each run files a pending
# approval request.

cd "$(dirname "$0")" || exit 1

results=()
failed=0

run() {
  label="$1"; shift
  echo
  echo "=== $label"
  if "$@"; then
    results+=("PASS     $label")
  else
    results+=("FAIL     $label")
    failed=1
  fi
}

skip() {
  echo
  echo "=== $1: skipped ($2)"
  results+=("SKIPPED  $1 ($2)")
}

run "SQLite guardrail tests" python -m unittest test_guardrails
run "API service tests" python -m unittest test_service

if [ "${1:-}" = "--no-postgres" ]; then
  skip "Postgres checks and tests" "--no-postgres"
elif ! docker compose ps --status running --services 2>/dev/null | grep -qx db; then
  skip "Postgres checks and tests" "database is not running: docker compose up -d db"
else
  run "Postgres read and write checks" env DB_BACKEND=postgres python pg_check.py
  if [ -z "${POSTGRES_REVIEWER_PASSWORD:-}" ]; then
    skip "Postgres delete and approval checks" "POSTGRES_REVIEWER_PASSWORD is not exported in this shell"
  else
    run "Postgres delete and approval checks" env DB_BACKEND=postgres python pg_approvals_check.py
  fi
  run "Postgres hostile-SQL tests" python -m unittest test_guardrails_pg
  if [ -z "${POSTGRES_REVIEWER_PASSWORD:-}" ]; then
    echo "Note: the two approval-queue tests in the hostile suite were skipped (no reviewer password)."
  fi
fi

echo
echo "=============== Summary"
printf '%s\n' "${results[@]}"
if [ "$failed" -eq 0 ]; then
  echo "All suites that ran passed."
else
  echo "At least one suite FAILED. Scroll up for the first failing line."
fi
exit "$failed"
