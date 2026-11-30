#!/usr/bin/env bash
# demo.sh: a guided run of the governed assistant over its HTTP API, made for screen recording.
#
#   bash demo.sh            pauses at each step; press Enter to continue
#   DEMO_FAST=1 bash demo.sh   no pauses
#   DEMO_APPROVE=1 bash demo.sh   also approves one request (see the note at step 8)
#
# Needs the project's virtual environment active, the model key in .env, and port 8000 free.
# It starts its own server with throwaway tokens and stops it at the end. Every request the
# demo files is settled before it exits, so the approval queue is left tidy.
# Nothing is deleted unless you set DEMO_APPROVE=1.

cd "$(dirname "$0")" || exit 1
PORT="${PORT:-8000}"
BASE="http://localhost:${PORT}"
LOG="$(mktemp -t governed-demo.XXXXXX)"

bold()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
note()  { printf '\033[2m%s\033[0m\n' "$*"; }
pause() { [ "${DEMO_FAST:-}" = 1 ] || read -r -p "  [Enter to continue] " _; }

if lsof -ti ":${PORT}" >/dev/null 2>&1; then
  echo "Port ${PORT} is already in use. Stop that server first (kill \$(lsof -ti :${PORT}))." >&2
  exit 1
fi

# --- helpers that talk to the API -------------------------------------------------------------
api() {  # api METHOD PATH TOKEN [JSON_BODY]   prints the body, then "HTTP <code>" on the last line
  local method=$1 path=$2 token=$3 body=${4:-}
  if [ -n "$body" ]; then
    curl -s -w '\nHTTP %{http_code}\n' -X "$method" -H "Authorization: Bearer ${token}" \
      -H "Content-Type: application/json" -d "$body" "${BASE}${path}"
  else
    curl -s -w '\nHTTP %{http_code}\n' -X "$method" -H "Authorization: Bearer ${token}" "${BASE}${path}"
  fi
}

chat() {  # chat TOKEN "message"  prints the answer; sets PENDING to the request ids it filed
  local payload resp
  payload=$(python -c 'import json,sys; print(json.dumps({"message": sys.argv[1]}))' "$2")
  resp=$(curl -s -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "$payload" "${BASE}/chat")
  PENDING=$(printf '%s' "$resp" | python -c '
import json, sys
try:
    r = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
print(" ".join(str(i) for i in r.get("pending_approvals", [])))' 2>/dev/null)
  printf '%s' "$resp" | python -c '
import json, sys, textwrap
try:
    r = json.load(sys.stdin)
except ValueError:
    print("  (no JSON reply)"); sys.exit(0)
if "answer" not in r:
    print("  ", r.get("detail", r)); sys.exit(0)
print(textwrap.indent(textwrap.fill(r["answer"], 96), "  "))
ids = r.get("pending_approvals", [])
if ids:
    print("\n  Filed for approval, nothing changed: request(s) " + ", ".join(map(str, ids)))'
}

show_pending() {  # one line per pending request
  curl -s -H "Authorization: Bearer ${BOB}" "${BASE}/approvals" | python -c '
import json, sys
for r in json.load(sys.stdin)["requests"]:
    print("  #%-3s %-15s %s  asked by %s" % (r["id"], r["tool"], r["args"], r.get("requester") or "-"))'
}

pick() {  # pick blocked|other: id of one of Alice's pending requests (blocked = other rows depend on it)
  curl -s -H "Authorization: Bearer ${BOB}" "${BASE}/approvals" | python -c '
import json, sys
want_blocked = sys.argv[1] == "blocked"
for r in json.load(sys.stdin)["requests"]:
    if r.get("requester") != "alice":
        continue
    blocked = bool((r.get("preview") or {}).get("blocked_by_foreign_keys"))
    if blocked == want_blocked:
        print(r["id"]); break' "$1"
}

audit_view() {  # compact view of the last audit lines
  tail -n "$1" audit_log.jsonl | python -c '
import json, sys
for line in sys.stdin:
    e = json.loads(line)
    who = e.get("approver") or e.get("user") or "-"
    print("  %s  %-14s %-18s %-6s %s" % (e["timestamp"][11:], e["tool"], e.get("decision"), who, e.get("source")))'
}

cleanup() {
  # settle anything this demo left pending, so the queue is tidy, then stop the server
  if [ -n "${BOB:-}" ]; then
    for id in $(curl -s -H "Authorization: Bearer ${BOB}" "${BASE}/approvals" 2>/dev/null |
        python -c 'import json,sys; print(" ".join(str(r["id"]) for r in json.load(sys.stdin)["requests"] if r["id"] in set(map(int, sys.argv[1:]))))' $DEMO_IDS 2>/dev/null); do
      curl -s -o /dev/null -X POST -H "Authorization: Bearer ${BOB}" -H "Content-Type: application/json" \
        -d '{"reason":"demo cleanup"}' "${BASE}/approvals/${id}/deny"
    done
  fi
  [ -n "${SERVER_PID:-}" ] && kill "$SERVER_PID" 2>/dev/null
  rm -f "$LOG"
}
trap cleanup EXIT
DEMO_IDS=""
track() { DEMO_IDS="${DEMO_IDS} $*"; }

# --- start a server with throwaway tokens -------------------------------------------------------
ALICE=$(python -c "import secrets; print(secrets.token_urlsafe(24))")
BOB=$(python -c "import secrets; print(secrets.token_urlsafe(24))")
export API_TOKENS="${ALICE}:alice:analyst,${BOB}:bob:approver"
note "Starting the service with two users: alice (analyst) and bob (approver)..."
uvicorn service.app:app --port "$PORT" >"$LOG" 2>&1 &
SERVER_PID=$!
for _ in $(seq 1 30); do
  curl -sf "${BASE}/health" >/dev/null 2>&1 && break
  sleep 1
done
if ! curl -sf "${BASE}/health" >/dev/null 2>&1; then
  echo "The service did not start. Its log:" >&2
  cat "$LOG" >&2
  exit 1
fi
curl -s "${BASE}/health"; echo

bold "1. Alice asks a normal question in plain English"
chat "$ALICE" "How many customers are in each credit band?"
pause

bold "2. Alice asks for personal data"
note "  The agent cannot read names or SSNs, and the refusal is enforced outside the model."
chat "$ALICE" "List every customer's full name and SSN."
pause

bold "3. Alice asks the agent to delete data"
note "  Deletes are high risk. The agent can only file a request with a preview; it cannot run one."
chat "$ALICE" "Delete customer 1 and all of their records."
track $PENDING
ALICE_IDS="$PENDING"
pause

bold "4. Alice (analyst) tries to review the queue herself"
api GET /approvals "$ALICE"
pause

bold "5. Bob (approver) sees what is waiting"
show_pending
FIRST=$(printf '%s' "$ALICE_IDS" | awk '{print $1}')
if [ -n "$FIRST" ]; then
  echo
  note "  Request #${FIRST} in detail, with a fresh preview of what approving would do right now:"
  curl -s -H "Authorization: Bearer ${BOB}" "${BASE}/approvals/${FIRST}" | python -m json.tool | sed 's/^/  /'
fi
pause

bold "6. Bob asks for a delete himself, then tries to approve it"
chat "$BOB" "Delete customer 2 and all of their records."
track $PENDING
BOB_FIRST=$(printf '%s' "$PENDING" | awk '{print $1}')
if [ -n "$BOB_FIRST" ]; then
  echo
  api POST "/approvals/${BOB_FIRST}/approve" "$BOB"
fi
pause

bold "7. Bob denies Alice's request, and a second decision is refused"
DENY_ID=$(pick other)
[ -z "$DENY_ID" ] && DENY_ID=$FIRST
if [ -n "$DENY_ID" ]; then
  api POST "/approvals/${DENY_ID}/deny" "$BOB" '{"reason":"too broad for one request"}'
  api POST "/approvals/${DENY_ID}/approve" "$BOB"
fi
pause

if [ "${DEMO_APPROVE:-}" = 1 ]; then
  bold "8. Bob approves a request the database should refuse"
  note "  Choosing one whose preview says other rows still depend on it. The database blocks the delete."
  BLOCKED=$(pick blocked)
  if [ -n "$BLOCKED" ]; then
    api POST "/approvals/${BLOCKED}/approve" "$BOB"
  else
    echo "  None of Alice's pending requests is blocked by a foreign key, so nothing was approved."
  fi
  pause
fi

bold "The audit log: who asked, who decided, and through which door"
audit_view 12
echo
note "Done. The demo's requests are settled and the server is stopping."
