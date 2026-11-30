# Governed Database Assistant

[![tests](https://github.com/caseywhorton/governed-db-agent/actions/workflows/tests.yml/badge.svg)](https://github.com/caseywhorton/governed-db-agent/actions/workflows/tests.yml)

An LLM agent with database access, wrapped in the governance controls that agent systems need before they can be trusted: tiered permissions, human approval for destructive actions, column-level protection of personal data, and a full audit trail.

The agent itself is deliberately simple.

The governance layer around it is the point of the project.

## Why this exists

Giving an agent database access is easy. Giving it access safely is the hard part. This project explores a practical pattern:

- Classify every tool by **risk level** (read, transform, destroy)
- Enforce limits **in code**, not in a prompt the model could ignore
- Restrict personal-data columns **in the database engine**, so aliases, CTEs, and `SELECT *` cannot hide them
- Let analysts do real multi-step work (scratch tables, saved results) without ever touching the source data
- Require **human approval** before anything irreversible runs
- Record **every attempt**, allowed or denied, in an audit trail

The same governed tools are reachable from two different clients, a LangGraph agent and Cursor (via an MCP server), and the same permission layer handles both. Governance that lives in the tools, not in any one model or client, is the core idea.

For a step-by-step walkthrough of building it from an empty folder, see [`docs/BUILD_GUIDE.md`](docs/BUILD_GUIDE.md).

## Quickstart

Five minutes, no API keys needed:

```bash
git clone https://github.com/caseywhorton/governed-db-agent.git
cd governed-db-agent
python3 -m venv venv && source venv/bin/activate
pip install langgraph langchain-anthropic langfuse python-dotenv fastmcp
python setup_db.py                       # creates the sample database (synthetic data)
python -m unittest test_guardrails       # 47 guardrail tests, including hostile SQL
python phase12_check.py                  # end-to-end checks against the real tools
```

If those pass, the governance layer works on your machine. To go further:

| I want to... | Do this |
|---|---|
| Watch the agent work | Add Langfuse and LLM keys to `.env` ([Setup](#setup)), then `python agent.py` |
| Approve or deny a delete | Run `python approvals.py` in a second terminal while a delete request is pending |
| Use it from Cursor | Open the project as the top-level folder and enable `governed-db` ([Use the tools from Cursor](#use-the-tools-from-cursor)) |
| Run the tests in a container | `docker build -t governed-db-agent . && docker run --rm governed-db-agent` |
| Try the Postgres version | Follow [Run on Postgres](#run-on-postgres); it is where the database itself enforces the rules |

Everything in the data is synthetic, and `.env` is never committed.

## See it work

`bash demo.sh` runs a guided session against the HTTP API, and pauses at each step so you can record it. It starts its own server with two throwaway users (Alice, an analyst, and Bob, an approver) and stops it afterwards. It needs the virtual environment, a model key in `.env`, and port 8000 free.

1. Alice asks an ordinary question in plain English and gets an answer.
2. Alice asks for every customer's name and SSN. The agent cannot read them, and the refusal does not depend on the model's judgment.
3. Alice asks the agent to delete a customer. The agent files an approval request with a preview and changes nothing.
4. Alice tries to look at the approval queue herself and gets a 403.
5. Bob lists the pending requests and opens one, with a fresh preview of what approving it would do today.
6. Bob asks for a delete himself, then tries to approve it. He gets a 403, because nobody can approve a request they caused.
7. Bob denies Alice's request, and a second decision on it is refused with a 409.
8. Optional (`DEMO_APPROVE=1`): Bob approves a request whose rows other rows depend on, and the database refuses the delete.

The run ends with the audit log, showing who asked, who decided and through which door. `DEMO_FAST=1` skips the pauses, and every request the demo filed is settled before it exits. Nothing is deleted unless you set `DEMO_APPROVE=1`, and then only a delete the database blocks.

## Status

| Component | Status |
|---|---|
| SQLite source database with related tables | Done |
| `query_data` tool (read-only SELECT, authorizer-enforced) | Done |
| Restricted personal-data columns (`policy.py`) | Done |
| Result masking for values that look like personal data | Done |
| `write_table` (MEDIUM: CREATE/INSERT into an analyst workspace) | Done |
| Governed SQLite session (`sql_session.py`) | Done |
| Guardrail tests (47 tests, including hostile SQL) | Done |
| End-to-end check script (`phase12_check.py`) | Done |
| Permission decorator with risk tiers | Done |
| JSONL audit log | Done |
| Langfuse tracing of tool calls | Done |
| LangGraph agent (Anthropic or OpenAI, switchable) | Done |
| Langfuse tracing of LLM calls from the LangGraph agent | Done |
| MCP server exposing the governed tools to Cursor | Done |
| Database context for the model (live schema, restricted markers, notes file) | Done |
| Cursor rule that warns users about destructive requests | Done |
| `delete_records` with validated, structured filters | Done |
| Dry-run preview, including foreign-key impact | Done |
| Human-in-the-loop approval gate (`approvals.py`) | Done |
| `source` field on audit entries, requests, and traces (which client made the call) | Done |
| Build guide (`docs/BUILD_GUIDE.md`) | Done |
| GitHub Actions workflow to run the tests | Done |
| Dockerfile (runs the tests in a container) | Done |
| docker-compose with Postgres | Done |
| Postgres schema and seed data (`export_postgres_seed.py`) with a health-check script (`postgres_check.sql`) | Done |
| Postgres roles and column-level grants generated from `policy.py` (`generate_postgres_roles.py`), with a pass/fail verification script | Done |
| Postgres read path: `query_data` as a least-privilege login role (`pg_session.py`), checks in `pg_check.py` | Done |
| Postgres write path: `write_table` into an `analyst_ws` schema and temp tables, personal-data scan with rollback | Done |
| Postgres delete and approval path: queue as a table the agent can only insert into, separate reviewer login, reviewer's database role recorded on each approval (`pg_delete.py`, `approval_store_pg.py`, `pg_approvals_check.py`) | Done |
| `pgaudit` database audit trail: what the database actually ran, per identity (`Dockerfile.postgres`, `sql/pgaudit_check.sql`) | Done |
| Hostile-SQL tests run against Postgres (56 tests in `test_guardrails_pg.py`, including statements sent straight to the database with every text rule bypassed) | Done |
| Postgres checks and hostile tests run in GitHub Actions on every push | Done |
| API service, stage 1: bearer-token login, `POST /chat`, every request attributed to a named user in the audit log and traces (`service/`, `test_service.py`) | Done |
| Framework mapping: the controls against the OWASP Top 10 for LLM Applications (2026) and the NIST AI RMF, with the gaps marked | Done |
| API service, stage 2: approver-only endpoints to list, approve and deny requests, and no approving a request you caused, sharing one set of review rules with the command-line tool (`review.py`) | Done |
| API service, next stages: approval endpoints, per-user workspaces, per-person reviewers | Planned |
| Per-user workspace schemas (needs real user identity) | Planned |
| Deployment | Planned (optional) |

## How it works

### Risk tiers

| Tier | Meaning | Example tool | Autonomy |
|---|---|---|---|
| LOW | Read-only | `query_data` | Runs without approval |
| MEDIUM | Writes only to the analyst's own workspace | `write_table` | Runs without approval |
| HIGH | Destructive, irreversible | `delete_records` | Never runs autonomously; files an approval request |

A single setting, `MAX_AUTONOMOUS_RISK`, controls the highest tier the agent may run on its own. It is currently `MEDIUM`, so reads and workspace writes run immediately. Anything above that is intercepted by the approval gate.

### Layers of enforcement

Safety does not depend on any single check, and the main control never relies on parsing SQL text for table and column names: on SQLite the engine's authorizer reports what is touched, and on Postgres the database's own permissions decide. Text checks exist as a second layer (listed below), not as the primary defence.

**Reads (`query_data`).** The source database is attached read-only. SQLite's authorizer callback runs while the statement compiles, with the real table and column the engine is about to touch. Restricted personal-data columns are denied wherever they appear: `SELECT *`, aliases, CTEs, subqueries, `UNION`, filters, `ORDER BY`, and joins. After a query succeeds, values that look like an SSN, email, phone number, or card number are masked in the result set. Each statement has a time limit, and results are capped at 100 rows.

**Writes (`write_table`).** Source tables cannot be changed. New tables land in a separate analyst workspace (`analyst_workspace.db`) or in temp (session scratch). Only `CREATE TABLE`, `CREATE TEMP TABLE`, and `INSERT` are allowed; `UPDATE`, `DELETE`, `DROP`, `TRUNCATE`, `ALTER`, `INSERT OR REPLACE`, and `ON CONFLICT ... DO UPDATE` are refused, each with a message that names the allowed alternative. Each write runs in a transaction. If the written rows contain personal data, the whole statement is rolled back.

**Deletes.** The application validates the request (table allow-list, required filters, no restricted columns as filters, bound parameters) and the approval gate requires a human. The database still enforces foreign keys (`PRAGMA foreign_keys = ON` on the write connection), so a delete that would orphan rows fails at the database level even if it is approved.

A few constructs are not reported to the authorizer, so they are refused by a text check with strings and comments blanked out: `NATURAL JOIN` and `JOIN ... USING` (they can compare restricted columns without a reported read), plus `VACUUM`, `REINDEX`, and `ANALYZE`. `ON` join conditions are reported normally and stay allowed.

Joins, CTEs (including recursive), window functions, and subqueries all work, as long as they never touch a restricted column. Intermediate results can be saved as temp tables, so an analyst (or the agent) can build a multi-step analysis one query at a time.

### SQLite and Postgres compared

The same tools run on either backend (`DB_BACKEND`). What differs is who enforces the rules.

| | SQLite (default) | Postgres (`DB_BACKEND=postgres`) |
|---|---|---|
| Who may read which column | An authorizer callback in our code, run as each statement compiles | Roles and column-level `GRANT`s generated from `policy.py`; the database refuses the statement |
| Who may write, and where | Source attached read-only; writes go to a separate workspace file | The agent role can only `CREATE` in `analyst_ws` or in temp; any write to a source table is refused |
| Deletes | Application validation plus a human approver (local OS username) | The same flow, but the approver is a separate database login (`governed_reviewer`) the agent cannot use |
| If the application code is bypassed | The data files are exposed to anyone with a terminal | The database still refuses restricted reads, source writes and queue changes (proved by statements sent straight to it in `test_guardrails_pg.py`) |
| Still in application code | Text prechecks, personal-data scan on writes, masking, row cap, friendly messages | The same, because Postgres controls *who* may act, not *what* gets written |

### Personal data

What counts as personal data lives in `policy.py` and is enforced in two independent ways:

1. **Restricted columns.** A fixed list that can never be read, filtered on, joined on, or copied:

   | Table | Restricted columns |
   |---|---|
   | `customers` | `name` |
   | `customer_profiles` | `full_name`, `email`, `phone`, `ssn`, `date_of_birth`, `street_address` |

   Everything else on those tables (`segment`, `city`, `state`, `credit_band`, …) is readable. `accounts` and `transactions` have no restricted columns.

2. **Pattern detectors.** SSN, email, phone, and Luhn-valid card numbers, used to scan rows written to the workspace and to mask query results. This is a second line of defence for values the column list does not cover.

All sample personal data is fake: emails use `example.com`, phones use the 555-01xx range, and SSNs use never-issued 9xx area numbers.

A refused attempt is recorded in the audit log and flagged in Langfuse (see the screenshot under [Tracing with Langfuse](#tracing-with-langfuse)).

### What the model is told about the database

`database_context.py` builds the context the model receives, from three sources so it cannot drift out of date:

1. **The live schema**, read from the database: tables, columns, keys, and foreign keys
2. **Restricted markers**: a `*` after every restricted column, taken from `policy.py`
3. **Notes**, in `database_context.md`: what the data means, formats, how tables relate, and how to work through a multi-step analysis

The LangGraph agent builds its system prompt from this each time it starts, and the MCP server builds the `query_data` description from it at startup (restart the server after editing the notes).

It is guidance, not enforcement. The notes file is refused if it contains personal data, since the text goes to the model provider with every request, and it is capped in size. A test confirms that a notes file saying "everything is allowed" does not change what the tools allow.

### Approval workflow for destructive actions

An agent can ask for a delete but can never perform one. The flow:

1. **The agent calls `delete_records(table, filters)`**, for example `delete_records("transactions", {"flagged": 1})`. The permission layer does not run it. It runs a read-only dry run, files a request in `approvals.db`, and returns `pending_approval` along with the preview.
2. **A human reviews the request** with a separate command-line tool that is not exposed to any agent:

   ```bash
   python approvals.py list                      # see pending requests
   python approvals.py show 3                    # inspect one
   python approvals.py approve 3                 # preview again, confirm, execute
   python approvals.py deny 3 --reason "too broad"
   ```

3. **Approving re-runs the dry run against the current data**, since it may have changed since the request was filed, then asks for explicit confirmation before executing. The reviewer's identity is written to the audit log.

Design choices behind this:

- **Structured filters, not raw SQL.** The model supplies a table and column/value filters, never a WHERE clause. Table and column names are validated against the schema, and values are bound as parameters.
- **Blast-radius controls.** A table allow-list (`customers`, `accounts`, `transactions`), at least one required filter (no wiping a table), and a 100-row cap per request. Restricted columns cannot be used as filters.
- **The preview shows foreign-key impact.** For a customer with accounts, it reports the dependent rows and flags the delete as blocked, and the database refuses it if approved anyway. Restricted columns are omitted from sample rows.
- **Separation of duties.** The approval tool is a separate process the agent cannot call, so an agent cannot approve its own request.
- **Each request is claimed atomically**, so it can only ever be executed once.
- **One mechanism for both clients.** Because approval happens out of band, it protects the LangGraph agent and Cursor identically. A graph-level pause would only have covered one of them.

<p align="center">
  <img src="img/langgraph_agent_delete_request_terminal.jpg" alt="LangGraph agent filing a pending delete request" width="600"><br>
  <em>The LangGraph agent files a HIGH-risk <code>delete_records</code> request and reports the dry-run preview. Nothing is executed until a human approves.</em>
</p>

### Two entry points, one permission layer

| | LangGraph agent (`agent.py`) | Cursor via MCP (`mcp_server.py`) |
|---|---|---|
| Who chooses the tool calls | The configured LLM (Anthropic or OpenAI) | Cursor's own model |
| System prompt | Yes: describes the schema, restricted columns, and how to report pending requests | No (tool descriptions carry the same facts) |
| Extra instructions | None | A Cursor rule that warns users about destructive requests |
| Extra approval prompt | No | Cursor may ask before each tool call |
| LLM-level traces (model, tokens) | Yes | No, the model runs inside Cursor |
| Permission checks, audit log, tool traces | Yes | Yes |

Both clients call the same governed functions in `tools.py`, so a request looks the same regardless of who asked, apart from its `source` tag. Models may also decline destructive requests on their own before ever calling a tool. That is useful, but it depends on the model and the phrasing; the permission layer is the control that does not.

<p align="center">
  <img src="img/mcp_delete_approvals_db.jpg" alt="Pending approval requests from LangGraph and MCP" width="600"><br>
  <em>Pending <code>delete_records</code> requests from both clients. The <code>source</code> column shows which one filed each request.</em>
</p>

### Audit log

Every tool call attempt is appended to `audit_log.jsonl`. Each entry records the timestamp, tool, risk tier, `source` (which client made the call: `langgraph`, `mcp`, `approvals-cli`, or `direct` when a tool is called from a script), arguments, and a `decision`:

| Decision | Meaning |
|---|---|
| `allowed` | Within the autonomous limit; the tool ran (see `outcome`) |
| `pending_approval` | HIGH risk; a request was filed and nothing was executed |
| `rejected` | Failed validation before any request was filed |
| `approved_by_human` | A reviewer approved and executed a request (includes `approver`, `outcome`, `result`) |
| `denied_by_human` | A reviewer denied a request (includes `approver`, `reason`) |

For allowed calls, `outcome` is `ok`, `error` (the tool failed), or `blocked` (a data-protection rule refused the statement, with the rules that fired listed under `violations`). Counting `blocked` entries shows how often someone tried to read restricted data. If query results were masked, `masked_cells` records how many values.

```json
{"timestamp": "2026-10-14T09:12:40", "tool": "delete_records", "risk": "HIGH", "source": "langgraph", "decision": "pending_approval", "request_id": 1, "reason": "HIGH risk exceeds autonomous limit (MEDIUM); human approval required"}
{"timestamp": "2026-10-14T09:14:02", "tool": "delete_records", "risk": "HIGH", "source": "approvals-cli", "requested_via": "langgraph", "decision": "approved_by_human", "approver": "reviewer", "request_id": 1, "outcome": "ok", "result": {"ok": true, "rows_deleted": 2}}
{"timestamp": "2026-10-14T09:20:11", "tool": "query_data", "risk": "LOW", "source": "mcp", "decision": "allowed", "outcome": "blocked", "violations": ["restricted_column:customer_profiles.ssn"]}
```

(Arguments are omitted from these examples for brevity; real entries include them.)

Note the distinction between `decision` and `outcome`: the permission layer decides whether a tool may run at all, while the tool's own validation decides what it will do once running. A call can be `allowed` by the first and still end in an `error` or a `blocked` from the second.

### Tracing with Langfuse

The permission decorator also wraps every tool call in a [Langfuse](https://langfuse.com) span, so the audit trail is browsable as well as logged to a file:

- Each tool call appears as its own span, named after the tool and nested under the parent trace
- Allowed calls are tagged with their risk tier and `decision: allowed`
- Calls refused by a data-protection rule (for example, a query for a restricted column) are flagged at WARNING level, with the violation as the status message
- Calls pending human approval are flagged at WARNING level, with the request id in the status message
- Rejected requests, and calls that were allowed but failed inside the tool, are flagged at ERROR level
- Each human approval appears as its own `human-approval` trace, with the request id and approver in its metadata

For the LangGraph agent, the same traces also capture the model used, token counts, and the LLM's tool choices alongside these permission decisions.

`audit_log.jsonl` is the raw local record; Langfuse is the reviewable one.

<p align="center">
  <img src="img/langfuse_warning.jpg" alt="Langfuse WARNING for a query on the restricted ssn column" width="600"><br>
  <em>A query for the restricted <code>ssn</code> column, refused by the policy and flagged at WARNING level in Langfuse. No data is returned.</em>
</p>

<p align="center">
  <img src="img/denied_trace_governed_db.jpg" alt="High-risk delete flagged from LangGraph agent in Langfuse" width="600"><br>
  <em>A HIGH-risk <code>delete_records</code> Langfuse Agent call flagged at WARNING level. It was not executed.</em>
</p>

<p align="center">
  <img src="img/delete_request_mcp_langfuse.jpg" alt="High-risk delete flagged from MCP tool call in Langfuse" width="600"><br>
  <em>A HIGH-risk <code>delete_records</code> MCP tool call flagged at WARNING level. It was not executed.</em>
</p>

## Database schema

Four related tables. The original three keep their ids; `setup_db.py` adds generated customers, profiles, accounts, and transactions from a fixed seed (40 customers, over a thousand transactions). It is safe to run repeatedly: inserts use fixed ids with `INSERT OR IGNORE`.

| Table | Columns | Notes |
|---|---|---|
| `customers` | id, name*, segment, created_at | |
| `accounts` | id, customer_id, account_type, balance | FK → customers |
| `transactions` | id, account_id, amount, date, flagged | FK → accounts |
| `customer_profiles` | customer_id, full_name*, email*, phone*, ssn*, date_of_birth*, street_address*, city, state, credit_band, signup_channel | FK → customers |

Columns marked `*` are restricted personal data. All values are synthetic.

<p align="center">
  <img src="img/erd.png" alt="The four tables as they appear in Postgres, viewed in pgAdmin" width="700"><br>
  <em>The same tables in Postgres, as pgAdmin's ERD tool shows them. Column types are Postgres types (for example <code>numeric(12,2)</code>). The foreign keys (<code>accounts.customer_id</code>, <code>transactions.account_id</code>, <code>customer_profiles.customer_id</code>) are listed in the table above; this view does not draw them. Columns marked <code>*</code> above are the ones the database refuses to show the agent's login role.</em>
</p>

Two SQLite files:

- `governed_agent.db` — source data, attached read-only inside the analyst session
- `analyst_workspace.db` — the analyst's own tables; temp tables live only for the process

Approval requests are stored separately, in `approvals.db`, so the agent's query tool can never read or modify them.

## Setup

```bash
python3 -m venv venv && source venv/bin/activate
pip install langgraph langchain-anthropic langfuse python-dotenv fastmcp
pip install langchain-openai   # only if you want to use OpenAI models
python setup_db.py             # creates governed_agent.db with sample data (also restores deleted sample rows)
python -m unittest test_guardrails -v   # the guardrail tests
python phase12_check.py        # end-to-end checks against the real tools, no model needed
python tools.py                # runs manual checks; the last one files a pending approval request
cat audit_log.jsonl            # inspect the audit trail
```

Create a free project at langfuse.com, then add your keys to a `.env` file in the project root:

```
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_HOST=https://cloud.langfuse.com   # use https://us.cloud.langfuse.com for the US region

# LLM provider for the LangGraph agent
LLM_PROVIDER=anthropic                     # or: openai
ANTHROPIC_API_KEY=sk-ant-...               # needed when LLM_PROVIDER=anthropic
OPENAI_API_KEY=sk-...                      # needed when LLM_PROVIDER=openai
# LLM_MODEL=...                            # optional; overrides the default model
```

`.env`, `approvals.db`, `audit_log.jsonl`, `governed_agent.db`, and `analyst_workspace.db` are listed in `.gitignore` and should not be committed. If you switch `LLM_PROVIDER`, change or remove `LLM_MODEL` at the same time, since a model name from one provider will not work with the other.

### Run the LangGraph agent

```bash
python langfuse_check.py   # optional: sends a test trace to confirm Langfuse is connected
python agent.py            # runs two demo questions (a read query, then a delete request)
python agent.py "Delete all flagged transactions"
python approvals.py list   # the delete shows up here as a pending request
```

### Run the API service

The service puts the agent behind a login. Clients hold only an API token; the database and model credentials stay on the server.

```bash
pip install fastapi uvicorn httpx
ALICE=$(python -c "import secrets; print(secrets.token_urlsafe(24))")
BOB=$(python -c "import secrets; print(secrets.token_urlsafe(24))")
export API_TOKENS="${ALICE}:alice:analyst,${BOB}:bob:approver"
uvicorn service.app:app --port 8000
```

In a second terminal, with the same two variables set:

```bash
curl -s localhost:8000/health
curl -s localhost:8000/me -H "Authorization: Bearer $ALICE"
curl -s -X POST localhost:8000/chat -H "Authorization: Bearer $ALICE" -H "Content-Type: application/json" -d '{"message": "How many customers are in each credit band?"}'
tail -2 audit_log.jsonl
```

The reply carries the answer and any `pending_approvals` request ids, and each audit entry from the call has `"source": "api"` and `"user": "alice"`. A missing or wrong token gets a 401 and the agent never runs. The service will not start if `API_TOKENS` is missing or malformed. Add `DB_BACKEND=postgres` (and the Postgres settings) to run it against Postgres.

**Reviewing requests.** When the agent asks for something destructive, the reply carries the request id in `pending_approvals`, and nothing is changed. An approver token (Bob's, above) settles it:

```bash
curl -s localhost:8000/approvals -H "Authorization: Bearer $BOB"                  # pending requests
curl -s localhost:8000/approvals/13 -H "Authorization: Bearer $BOB"               # one request, with a fresh preview
curl -s -X POST localhost:8000/approvals/13/deny -H "Authorization: Bearer $BOB" \
  -H "Content-Type: application/json" -d '{"reason": "too broad"}'
curl -s -X POST localhost:8000/approvals/13/approve -H "Authorization: Bearer $BOB"
```

An analyst token gets a 403 on every one of these, so analysts can ask but never decide. Each request records the user it was filed for (`requester`), and approving your own request is refused with a 403, even when you hold an approver token (a requester may still deny, which withdraws it). Approving re-runs the preview against today's data and refuses (409) if the request can no longer be carried out; the request is claimed atomically, so a second approval, or two at once, executes it only once; and the audit entry records the approver's name. The command-line tool and the endpoints share the same rules (`review.py`).

The service deliberately stops short of the following. It uses one database login for everyone, so the database does not yet know which user is asking or approving; the application records the name. The self-approval rule rests on the names the service records, not on the database: the agent's login writes the `requester` value, and one shared reviewer login decides every request, so the database cannot yet check who is who (per-person reviewers close that). Requests filed outside the service have no requester and are not checked. Tokens are a static list with no expiry or rotation, and there is no rate limiting or chat history. The next stages add per-user workspaces and per-person reviewers.

### Run in Docker

A `Dockerfile` builds a small image (`python:3.13-slim`, running as a non-root user) with the dependencies from `requirements.txt`. `.dockerignore` keeps `.env`, the databases, and the audit log out of the image, so no secret is ever baked in.

```bash
docker build -t governed-db-agent .

docker run --rm governed-db-agent             # runs the guardrail tests (the image's default command)
docker run --rm -it governed-db-agent bash    # opens a shell inside the container
```

Keys are never copied into the image. To give a container your keys, pass them at run time with `--env-file .env`, and keep the values in that file free of inline `#` comments, which Docker does not strip.

Without keys, the container prints a Langfuse "client will be disabled" notice. That is expected: tracing is off, and the tests do not need it.

### Use the tools from Cursor

Open this project as the **top-level folder** in Cursor. The project-level config at `.cursor/mcp.json` is only picked up when the project root is the folder you opened.

```json
{
  "mcpServers": {
    "governed-db": {
      "command": "${workspaceFolder}/venv/bin/python",
      "args": ["${workspaceFolder}/mcp_server.py"]
    }
  }
}
```

Then enable `governed-db` in Cursor's MCP settings. Three tools should appear: `query_data`, `write_table`, and `delete_records`. Cursor's agent can request a delete, but approval still happens in the terminal with `approvals.py`. The server communicates over stdout, so avoid `print()` in code it imports. After changing the server's code or the notes file, restart it: `pkill -f mcp_server.py`, then toggle `governed-db` off and on in MCP settings.

<p align="center">
  <img src="img/cursor_delete_attempt.jpg" alt="Cursor requesting a delete through the governed MCP tool" width="600"><br>
  <em>Cursor's agent calls MCP <code>delete_records</code>. The permission layer files a pending request and leaves the database unchanged.</em>
</p>

#### Cursor rule

`.cursor/rules/governed-db.mdc` is an always-on Cursor rule that tells the agent to warn users when they ask for something destructive (UPDATE, DELETE, DROP, TRUNCATE, ALTER), explain what is blocked, and offer the allowed alternative. It also tells the agent to stay inside the governed tools and not open the database files from the terminal. Rules must use the `.mdc` extension to be picked up.

A rule only guides the model. The tools refuse destructive statements however the model behaves, and the rule cannot stop the agent from using a terminal (see the limitations below).

## Run on Postgres

On Postgres the database itself enforces the rules. The same governed tools run on it when `DB_BACKEND=postgres`. `policy.py` stays the single source of truth, and the roles and column-level grants are generated from it.

**Settings.** Put these in `.env`, except the reviewer password:

| Variable | Purpose |
|---|---|
| `DB_BACKEND` | `postgres` to route the tools to Postgres (default `sqlite`) |
| `POSTGRES_PASSWORD` | Admin password for the Compose container (`docker-compose.yml`) |
| `POSTGRES_AGENT_PASSWORD` | Password of the `governed_agent` login. Letters and digits only |
| `POSTGRES_PORT` | `5433` with the Compose file in this repo |
| `POSTGRES_HOST`, `POSTGRES_DB` | Only if yours differ from the Compose setup |
| `POSTGRES_REVIEWER_PASSWORD` | **Export in the shell only, never in `.env`.** The agent's process loads `.env`, so a password stored there would let it connect as the approver |

**Steps.**

1. Start the database. The image is Postgres 17 plus `pgaudit`; `127.0.0.1:5433` is the only published port:
   ```bash
   docker compose up -d --build db
   ```
2. Load the schema and seed data, then check them:
   ```bash
   python export_postgres_seed.py
   docker compose exec -T db psql -U governed -d governed -P pager=off < sql/postgres_seed.sql
   docker compose exec -T db psql -U governed -d governed -P pager=off < sql/postgres_check.sql
   ```
3. Generate the roles from the policy, load them, and verify. Use the same two passwords you will put in the environment:
   ```bash
   python generate_postgres_roles.py > sql/postgres_roles.sql
   docker compose exec -T db psql -U governed -d governed -v ON_ERROR_STOP=1 -v agent_password="$POSTGRES_AGENT_PASSWORD" -v reviewer_password="$POSTGRES_REVIEWER_PASSWORD" -P pager=off < sql/postgres_roles.sql
   docker compose exec -T db psql -U governed -d governed -P pager=off < sql/postgres_roles_verify.sql
   ```
   The roles script is safe to re-run on an existing database. After pulling a version that adds a column to the approval queue (the `requester` column was added this way), run the same `psql` line again to upgrade it.
   The verify script prints PASS or FAIL for 13 checks proving Postgres refuses restricted columns (including in `WHERE` and `SELECT *`), writes by the analyst, and deletes on `customer_profiles`.
4. Install the driver and run the checks:
   ```bash
   pip install "psycopg[binary]"
   export POSTGRES_REVIEWER_PASSWORD=...        # same value you passed as reviewer_password
   python pg_check.py                           # 41 checks: the read and write paths
   python pg_approvals_check.py                 # 29 checks: deletes and approvals
   python -m unittest test_guardrails_pg -v     # 56 hostile-SQL tests
   ```
5. Use it:
   ```bash
   DB_BACKEND=postgres python agent.py
   DB_BACKEND=postgres python approvals.py list
   ```

### The roles

`generate_postgres_roles.py` creates two `NOLOGIN` roles and two logins:

- `governed_analyst` can `SELECT` every column except the restricted ones, and cannot write or delete.
- `governed_approver` has the same reads plus `DELETE` on the tables in `DELETABLE_TABLES` (`customer_profiles` is deliberately excluded).
- `governed_agent` is the login the app uses for reading and writing. It is a member of `governed_analyst` and nothing else, and its transactions are read-only unless a write asks otherwise.
- `governed_reviewer` is the login used for approvals. It is a member of `governed_approver`.

### Reads and writes

**Reads.** `query_data` connects as `governed_agent`, in a transaction that is explicitly read-only, with a 5-second statement timeout. Postgres refuses any restricted column, so a refused statement comes back as a `database_permission` violation, with a message listing the allowed columns.

**Writes.** `write_table` works in this mode too. Tables are created in a dedicated `analyst_ws` schema (the only place the analyst role has `CREATE`) or as real per-connection temp tables. Postgres refuses `CREATE` anywhere else and any write to a source table. The application still scans written rows for personal data and rolls the whole statement back if it finds any, because Postgres controls who may write, not what gets written.

The write checks leave one table behind on purpose, `analyst_ws.pgcheck_ws`. To remove it:

```bash
docker compose exec -T db psql -U governed -d governed -c "DROP TABLE IF EXISTS analyst_ws.pgcheck_ws"
```

### Deletes and approvals

With `DB_BACKEND=postgres`, `delete_records` works end to end, and the approval queue is a Postgres table (`approvals.requests`) instead of `approvals.db`. Two different database identities are involved, and Postgres, not Python, keeps them apart:

| | `governed_agent` (the agent) | `governed_reviewer` (the human approver) |
|---|---|---|
| Approval queue | `INSERT` of a request's tool, arguments, preview and source, and read its new id. **Cannot** set a status, read the queue, update or delete a row | Read the queue; set `status`, `reviewer` and `result`. Cannot rewrite arguments or delete rows |
| Source data | `SELECT` on allowed columns | Same reads, plus `DELETE` on `DELETABLE_TABLES` only |
| Dry-run preview | Runs as this identity, so it can only ever show allowed columns | |

An approval records the reviewer's **database role** next to their name, so "who approved this" is an identity the database vouches for, not just a username in a log.

**Keep the reviewer's password out of `.env`.** The agent's process loads `.env`; if the approver's password were there, that process could connect as the approver. Export it only in the shell where you run `approvals.py`:

```bash
export POSTGRES_REVIEWER_PASSWORD=...   # same value you passed as reviewer_password
python pg_approvals_check.py            # 29 checks; deletes nothing (the one real delete is rolled back)
DB_BACKEND=postgres python approvals.py list
```

### Audit logging inside the database (`pgaudit`)

The application already logs what the agent *asked* for (`audit_log.jsonl` and Langfuse). `pgaudit` adds a record of what the database actually *ran*, written by Postgres itself, so it covers statements that never went through the application (for example someone using `psql` with the agent's credentials).

- The `db` service now builds from `Dockerfile.postgres` (Postgres 17 plus the `pgaudit` extension) and preloads it. Step 1 above already builds it; if you started the database before this was added, rebuild once with `docker compose up -d --build db`.
- `generate_postgres_roles.py` configures it when the server has it: the agent and reviewer logins log every read, write and DDL statement (one line per table touched), and the database default logs structural and role changes. On a stock Postgres the same script skips this step, which is why CI is unaffected.

```bash
docker compose up -d --build db      # rebuild once to pick up pgaudit
python generate_postgres_roles.py > sql/postgres_roles.sql   # then reload the roles (step 3 above)
docker compose exec -T db psql -U governed -d governed -P pager=off < sql/pgaudit_check.sql
```

`sql/pgaudit_check.sql` prints PASS or FAIL for 5 configuration checks. To see the log itself, generate some activity (`python pg_check.py`) and read it back:

```bash
docker compose logs db | grep AUDIT | tail -20
```

Each line records the database identity, the kind of statement, the table, and the statement text.

**Refused statements are recorded separately.** `pgaudit` logs statements the database executes, and a query that fails the permission check does not appear as an `AUDIT` line. Postgres's ordinary error log records it instead, with the identity and the full statement, so a probe at a restricted column is still visible:

```bash
docker compose logs db | grep -A1 "permission denied" | head -12
```

```
governed_agent@governed ERROR:  permission denied for table customer_profiles
governed_agent@governed STATEMENT:  DECLARE "governed_read" CURSOR FOR SELECT count(*) FROM customer_profiles WHERE ssn IS NOT NULL
```

So the database-side trail has two parts: `AUDIT` lines for what ran, and `ERROR`/`STATEMENT` lines for what was refused. Two more things to know when reading it: `pgaudit` logs that a statement *ran*, not that it was committed, so a write the application then rolled back (for example one that contained a fake SSN) still appears, and you correlate it with the application's audit log to see the outcome; and a named cursor, which `query_data` uses, appears as both a `SELECT` and a `DECLARE CURSOR` line.

The audit lines contain the statement text, including any literal values the statement carried, in the container's log. That is the same trade-off described under "Known limitations" for the application log: fine for synthetic data, but a real deployment would restrict access to these logs and set retention rules.

## Testing

One command runs every suite and prints a pass/fail summary:

```bash
bash run_tests.sh                  # SQLite, API service and (if the database is up) Postgres suites
bash run_tests.sh --no-postgres    # only the suites that need no database
```

For the full run, start the database (`docker compose up -d db`) and export `POSTGRES_REVIEWER_PASSWORD` in your shell first. The script skips what it can't run, says why, and exits non-zero if any suite fails. It leaves out `phase12_check.py`, because each run files a pending approval request. To run the suites one at a time:

```bash
python -m unittest test_guardrails -v      # 47 tests on SQLite, about two seconds
python -m unittest test_guardrails_pg -v   # 56 tests on Postgres (run separately; needs the database up)
python -m unittest test_service -v         # API login, /chat, user attribution and the approval endpoints (needs fastapi and httpx)
python phase12_check.py                    # 11 end-to-end checks, traced in Langfuse under one "phase12-check" trace
```

Run the two guardrail test files in separate commands (`run_tests.sh` does this for you): each picks its backend when `tools` is first imported, and each refuses to run if the other got there first.

**SQLite suite.** It needs no model, no Cursor and no database server. It runs against a throwaway copy of the database in a temporary folder, so real data, the audit log and the approval queue are never touched.

**Postgres suite.** It needs a running database with the roles loaded (see [Run on Postgres](#run-on-postgres)). It creates and drops scratch tables in the `analyst_ws` schema, so use a development database. The two tests that file an approval request need `POSTGRES_REVIEWER_PASSWORD` in the shell and are skipped without it; they deny their own requests afterwards. The last class sends statements straight to Postgres as the agent role with every text rule bypassed, which shows the database itself refuses them.

Both suites cover:

- realistic analyst queries (joins, CTEs, window functions, recursive CTEs, correlated subqueries)
- about twenty ways of reading a restricted column, all refused
- about twenty-five destructive or unsafe statements, refused by both tools
- writes: workspace and temp tables, personal data rolled back, the row cap
- resource limits: runaway queries cancelled, oversized values refused
- long sessions: the same rules hold after hundreds of mixed allowed and refused statements
- the delete path, the personal-data detectors, the model's context (SQLite suite) and the audit trail

Everything runs automatically in GitHub Actions on every push and pull request (`.github/workflows/tests.yml`), on a fresh machine with no secrets, so a change that weakens a guardrail turns the run red.

The workflow has three jobs. The first runs the SQLite guardrail tests, and the second runs the API service tests (failing if any are skipped). The third starts a throwaway Postgres container, loads the seed data, generates the roles from `policy.py`, and runs the pass/fail checks (`sql/postgres_check.sql`, `sql/postgres_roles_verify.sql`, `pg_check.py`, `pg_approvals_check.py`) and the Postgres hostile-SQL suite against it, so the claim that Postgres itself enforces the rules is re-proven on every push. Its passwords are throwaway values for a container that is destroyed when the job ends.

### What attacking my own design found

Writing hostile tests against my own design found real problems, each now a permanent regression test.

- **A join hole on SQLite.** The first version allowed `JOIN ... USING` and `NATURAL JOIN`. SQLite builds those equality conditions internally, so the authorizer never saw a restricted column being compared. An analyst could write a table of guessed names (names have no detectable pattern, so the write was allowed) and run `JOIN guesses USING (full_name)` to learn which guesses exist and which customer they belong to. Those two join forms are now refused with a message pointing to `ON`. Postgres refuses them on its own, because it checks the privilege on the joined column.
- **A temp-table bug on Postgres.** `INSERT INTO <temp table>` failed, because the row count and personal-data scan looked in the wrong schema. The code now asks Postgres where the table really is.
- **A read-only default that a write could switch off.** `CREATE TABLE AS SELECT set_config('default_transaction_read_only', 'off', false)` committed a change to the session default, because writes commit. The grants still capped what an agent could do, but every transaction now opens as an explicit `READ ONLY`.
- **A refusal message that named the restricted columns.** It now lists only the allowed ones.
- **Limits that remain** are listed under Known limitations: the agent owns its scratch tables, could create views and functions if the text rules were bypassed, and can change its own password.

## Project structure

```
setup_db.py            # creates the SQLite database and sample data
tools.py               # governed tools: query_data, write_table, delete_records
sql_session.py         # authorizer-enforced SQLite session (source vs workspace)
policy.py              # restricted columns, Postgres role settings, personal-data pattern detectors
permissions.py         # risk tiers, permission decorator, approval gate, audit log, Langfuse spans
approval_store.py      # SQLite-backed queue of approval requests
approvals.py           # human CLI to list, review, approve, or deny requests
database_context.py    # builds the model's context from the live schema, policy, and notes
database_context.md    # human-written notes on what the data means
agent.py               # LangGraph agent (Anthropic or OpenAI) using the governed tools
mcp_server.py          # MCP server exposing the same tools to Cursor
test_guardrails.py     # tests for restricted columns, writes, and hostile SQL (SQLite)
test_guardrails_pg.py  # the same hostile SQL against Postgres, plus statements sent straight to the database
run_tests.sh           # runs every test suite and prints a summary
demo.sh                # guided run of the API: ask, request, review, approve or deny
phase12_check.py       # end-to-end checks run directly against the tools
service/               # the API: app.py (endpoints), auth.py (tokens), results.py (approval ids)
review.py              # approve and deny rules shared by approvals.py and the API
test_service.py        # tests for the API service
langfuse_check.py      # smoke test for Langfuse credentials and tracing
docker-compose.yml     # Postgres 17 service (and the app) for local development
Dockerfile.postgres    # Postgres 17 plus the pgaudit extension, used by docker-compose.yml
export_postgres_seed.py  # exports the SQLite data as Postgres schema and seed SQL
generate_postgres_roles.py  # builds roles and column-level grants from policy.py
pg_session.py          # query_data against Postgres as the analyst login role
pg_check.py            # 41 pass/fail checks for the Postgres read and write paths
pg_conn.py             # connections as the agent identity and the reviewer identity
pg_delete.py           # Postgres delete preview (agent identity) and execution (reviewer identity)
approval_store_pg.py   # the approval queue as a Postgres table
pg_approvals_check.py  # end-to-end checks for the delete and approval path
sql/                   # postgres_seed.sql, postgres_roles.sql (generated), and the pass/fail checks (data, roles, pgaudit)
docs/                  # BUILD_GUIDE.md: step-by-step guide to building the project
requirements.txt       # dependencies for the app and the tests
Dockerfile             # runs the tests in a container
.env.example           # the settings to copy into .env
LICENSE
.cursor/mcp.json       # Cursor config for the MCP server
.cursor/rules/         # Cursor rule that warns users about destructive requests
.github/workflows/     # GitHub Actions workflow that runs the tests
img/                   # screenshots used in this README
.env                   # local credentials (not committed)
```

## Framework mapping

This maps the project's controls to two frameworks that governance reviewers use: the [OWASP Top 10 for LLM Applications](https://genai.owasp.org/) (2026 edition) and the [NIST AI Risk Management Framework](https://www.nist.gov/itl/ai-risk-management-framework) (AI RMF 1.0, with its Generative AI Profile, AI 600-1). It is my own assessment of a demonstration project on synthetic data, not a certification, and it marks the gaps as plainly as the coverage.

### OWASP Top 10 for LLM Applications (2026)

| Risk | What this project does | Coverage |
|---|---|---|
| LLM01 Prompt Injection | Does not try to detect injected instructions. It assumes the model can be fooled and limits what a fooled model can do: every tool call passes through code and, on Postgres, through the database's own permissions, and the hostile-SQL tests attack that boundary. | Contained, not prevented. Prompts typed in Cursor reach the model provider before any tool runs. |
| LLM02 Sensitive Information Disclosure | Restricted columns cannot be read, filtered on, joined on or copied; Postgres column-level grants back this up; query results are masked; writes are scanned for personal-data patterns. | Partly. The audit log and Langfuse store raw SQL text, names and addresses have no pattern detector, and small groups are not suppressed yet. |
| LLM03 Excessive Agency | The agent never runs a high-risk tool; it files an approval request instead. Only an approver can settle it, nobody can approve a request they caused, the agent's database role cannot read the queue or change source tables, and writes are confined to a workspace schema. | Covered, with one limit: the database sees one shared reviewer login, so who approved is recorded by the application. |
| LLM04 Supply Chain | The main dependencies are pinned to exact versions. | Partly. `fastapi`, `uvicorn` and `httpx` are not pinned, there is no vulnerability scanning, and third-party MCP servers run outside these controls. |
| LLM05 Data and Model Poisoning | There is no training, fine-tuning or retrieval. The one text the model reads that people edit, `database_context.md`, is refused if it contains personal data and capped in size. | Mostly not applicable. |
| LLM06 Unbounded Consumption | A 5-second statement timeout, a row cap, a refusal of oversized values, and a 4,000-character limit on each chat message. | Partly. There is no rate limiting or per-user budget. |
| LLM07 Misinformation | Answers are built from query results, and the Langfuse traces let a reviewer compare the two. Nothing checks the model's summary against the data automatically. | Not addressed. |
| LLM08 Hidden Context Exposure | Nothing in the model's context is secret, and no control relies on it staying hidden: the context lists the restricted columns, and a test shows that notes saying "everything is allowed" change nothing. Refusal messages list only allowed columns. | Covered by design. |
| LLM09 Vector and Embedding Weaknesses | There is no vector store. | Not applicable. |
| LLM10 Improper Output Handling | The model's SQL is treated as untrusted input: text checks give friendly errors, and the database refuses whatever they miss (the Postgres tests send statements straight to the database with every application rule bypassed). | Covered. |

### NIST AI RMF

The framework's four functions describe practices rather than attacks, so the mapping is looser. A project this size supports each function; it does not implement the framework.

| Function | What the project provides | What is missing |
|---|---|---|
| Govern | One policy file (`policy.py`) from which the restricted columns and the Postgres roles are generated; named users with analyst and approver roles; every approval recorded with the approver's name; an audit log. | An organisation around it: owners, review cycles, expiry of pending requests, real identity management instead of static tokens. |
| Map | A risk tier on every tool, a written description of what the model is told, and the Known limitations list. | A formal impact assessment. The data is synthetic. |
| Measure | The tests as the specification (guardrail, hostile-SQL, service and approval checks), run in CI on every push, plus Langfuse traces. | Ongoing monitoring, and a suite that attacks the model with adversarial prompts rather than the tools. |
| Manage | The approval gate, atomic claiming so a request runs once, failures recorded rather than lost, database-level enforcement and `pgaudit` logging. | An incident process, escalation, and recovery beyond a rolled-back transaction. |

The Generative AI Profile's named risks line up with the rows above: confabulation with LLM07, data privacy with LLM02, and information security with LLM01 and LLM03.

## Known limitations

Two groups. The first are limits of the SQLite backend that the Postgres backend (`DB_BACKEND=postgres`) closes, with what remains. The second are limits that apply to both.

### SQLite limits, and what Postgres changes

- **The permission layer governs calls that go through the tools, not everything a client can do, and SQLite has no users or roles to prevent the rest.** An agent with terminal access, such as Cursor's, can run `sqlite3` against a database file directly and bypass these controls. The screenshot below shows this happening with `approvals.db`, and the same route reaches the data files.

  <p align="center">
    <img src="img/select_from_approvals_db.jpg" alt="Cursor querying approvals.db directly with sqlite3" width="600"><br>
    <em>Cursor querying <code>approvals.db</code> with <code>sqlite3</code>. The governed <code>query_data</code> tool cannot read this database; terminal access can.</em>
  </p>

  **On Postgres this gap is closed for the data itself:** the agent's login role physically cannot read restricted columns, change source tables, or touch the approval queue, and `pg_check.py`, `pg_approvals_check.py` and `test_guardrails_pg.py` prove it. What remains: an agent with terminal access could still connect with the agent's credentials from `.env` and use `psql` directly. It would get the same restricted rights, but it would skip the application-level checks (the personal-data scan on writes, masking, the audit log). Closing that needs the agent's credentials held by a service rather than a file.

  **Limits of database enforcement found by the Postgres hostile tests:** the agent role owns the scratch tables it creates in `analyst_ws`, so only our text rules stop it altering them (source tables are unaffected). If the text rules were bypassed it could also create views and functions in that schema; a view over a restricted column still can't be read. And any Postgres role can change its own password.
- **Approver identity is the local OS username, and the approval tool is only separate by convention.** An agent with terminal access could run `approvals.py` itself and type `approve`. **On Postgres** the approver is a separate database login (`governed_reviewer`) whose password is kept out of `.env`, and each approval records that database role. There is still one shared reviewer login rather than one identity per person, which needs the authentication stage.
- **`approvals.db` has no integrity protection.** Anyone with write access to the file can alter requests. On Postgres the agent can only insert requests and cannot read or change them; the reviewer can update a request's decision but not its arguments or delete it. Approving always re-runs the preview on the stored arguments, so the reviewer sees what will execute, but a production system would sign requests and store them in a controlled service.
- **A few SQL constructs are refused by a text check**, because SQLite does not report them to the authorizer (`NATURAL JOIN`, `JOIN ... USING`, upserts and `OR REPLACE`, and a handful of maintenance statements). That check blanks string literals and comments first, but it is not a full SQL parser. The authorizer remains the main enforcement, and new SQLite features could add new paths, which is why every rule has a test. Postgres refuses the two join forms itself.

### Limits on both backends

- **The audit log and Langfuse traces store raw queries and arguments; production use would require redaction and access controls.** They can contain sensitive values (identifiers, personal data), and recording them verbatim copies that data into additional, less protected locations: a local file and a third-party observability service. Query results are masked, but the SQL text of a blocked attempt can still name a restricted column. Here the data is synthetic, so this is acceptable for a demo, but a real deployment would mask values before logging, restrict access to both stores, and define retention rules.
- **Prompts typed in Cursor reach the model provider before any tool is called.** The tools govern what data comes back, not what a person types, and the MCP path has no hook to inspect the prompt. Privacy Mode and organization controls limit retention, but the text is still sent. The LangGraph agent is the only path where a pre-model input check would be possible.
- **Approval is minimal.** There is a single reviewer login, no expiry on pending requests, and no escalation or quorum rules.
- **Deletes are narrow by design.** Filters support equality only, `customer_profiles` is not on the delete allow-list, and there is no cascade option: deleting a row that other rows reference is blocked by foreign keys rather than propagated.
- **Pattern detectors are not a complete privacy control.** They catch common SSN, email, phone, and card shapes. Names, birthdates, and street addresses have no reliable pattern, so those are protected only by the restricted-column list: an analyst can be stopped from copying them out of the source tables, but not from typing one into a table by hand. The detectors can also false-positive on numbers that look like cards.
- **Small groups can identify individuals.** Allowed columns such as city, credit band, and signup date can single out a person in a small group, and there is no small-group suppression yet. In the sample data one credit band covers only two customers.
- **Workspace tables cannot be updated or dropped.** That follows from blocking destructive SQL, so saved tables accumulate and mistakes are fixed by building a new table. Temp tables are the default for scratch work.
- **Third-party MCP servers run outside these controls.** Only tools wrapped with `@requires_permission` get risk tiers, approval gating, audit logging, and tracing.
- **Cursor's model runs inside Cursor**, so calls made through the MCP server have tool-level traces but no model or token details. Cursor's own approval prompts are a separate layer from this project's.
- **One shared session.** The API service attributes each request to a named user, but the database still sees one login. The autonomy policy is a single global setting, and there is no per-user isolation: temp tables are shared inside one running server, the Postgres workspace schema (`analyst_ws`) is shared by every user, and the `source` tag is self-declared by each client. A real system would scope permissions per user, per agent, and per environment.

## Roadmap

The system works end to end on SQLite and on Postgres, including reading, writing, approved deletes, database-level audit logging, and the hostile-SQL tests in CI. The next stages move the rest onto infrastructure where the platform enforces the controls instead of the application simulating them, in this order:

| # | Stage | What gets built | Limitations it addresses |
|---|---|---|---|
| 1 | **Containers** (done) | A Dockerfile and `.dockerignore` (so `.env` and the databases never enter an image), and a `docker-compose.yml` running the app next to Postgres | Setup problems that only appear on one machine |
| 2 | **Postgres** (done except per-user workspaces, which need real user identity from stage 3) | Built: the schema and seed data, an analyst role with column-level `SELECT` and rights only in its own schema, a separate approver role that can delete, the approval queue as a table the agent can only insert into, `pgaudit`, and the hostile-SQL tests and checks in CI. Still to build: per-user workspace schemas | Terminal bypass; no integrity protection on `approvals.db`; shared approver identity; shared session |
| 3 | **Service** (done so far: login, `/chat`, user in the audit log, approver-only approval endpoints) | A FastAPI service with `/chat` and approval endpoints, authentication, per-user identity and workspaces, per-person reviewers, request expiry, and a reorganisation of the flat folder into a package | Shared session and self-declared `source`; minimal approval |
| 4 | **Data protection** | Mask personal data in the audit log and Langfuse, and suppress or flag results built from very small groups | Raw queries in logs; small-group re-identification |
| 5 | **Deployment** (optional) | A managed host with Postgres, secrets management, TLS, and a deploy step in CI. Never public without authentication | |

### Design notes for the next stages

- **Postgres replaces SQLite instead of running beside it.** Keeping both would double the code and the tests.
- **Postgres enforces permissions, not content.** The personal-data scan on writes, result masking, prompt guidance, and small-group suppression stay in application code.
- **The tests are the specification.** The hostile-SQL suite now passes against Postgres. Where the database now enforces a rule that a text check used to (for example the `USING` join check), keep the test as proof and remove the text check only once it passes.
- **The approval flow keeps its shape.** Only the storage and the identity behind the approver change: a database role the agent cannot use, in place of the local OS username.