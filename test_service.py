"""
test_service.py: tests for the API service (authentication, /chat, user attribution).

    python -m unittest test_service -v

No model, no database and no API keys are needed: the agent is replaced by a stand-in that
calls one governed tool, so the permission layer and audit log are the real ones.
The HTTP tests need `pip install fastapi httpx`.
"""

import json
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ["DB_BACKEND"] = "sqlite"  # these tests use a throwaway SQLite approval queue
os.environ.setdefault("LANGFUSE_TRACING_ENABLED", "false")  # don't send test traces
os.environ.setdefault("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
os.environ.setdefault("LANGFUSE_SECRET_KEY", "sk-lf-test")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import approval_store  # noqa: E402
import permissions  # noqa: E402
import review  # noqa: E402
from permissions import Risk, requires_permission  # noqa: E402
from service.auth import User, authenticate, load_tokens  # noqa: E402
from service.results import pending_request_ids  # noqa: E402

try:
    from fastapi.testclient import TestClient

    from service.app import app, get_agent, get_tokens
except ImportError:  # the HTTP tests are skipped, and CI installs fastapi so they run there
    TestClient = None

ALICE = "alice-token-0123456789abcdef"
BOB = "bob-token-0123456789abcdefgh"
SPEC = f"{ALICE}:alice:analyst,{BOB}:bob:approver"


@requires_permission(Risk.LOW)
def ping_tool():
    return {"ok": True}


# A stand-in for a destructive tool: real permission layer, real approval queue, fake effect.
EXECUTED = []
PREVIEW = {"ok": True, "would_delete": 1}


def _preview(item):
    return dict(PREVIEW)


@requires_permission(Risk.HIGH, preview=_preview)
def dummy_delete(item):
    EXECUTED.append(item)
    return {"ok": True, "deleted": 1}


@requires_permission(Risk.HIGH, preview=_preview)
def dummy_explode(item):
    raise RuntimeError("boom")


class ApprovalCase(unittest.TestCase):
    """Throwaway audit log and approval queue, and a clean slate for the stand-in tools."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_log = permissions.AUDIT_LOG
        self._orig_db = approval_store.DB_PATH
        permissions.AUDIT_LOG = Path(self._tmp.name) / "audit_log.jsonl"
        approval_store.DB_PATH = Path(self._tmp.name) / "approvals.db"
        EXECUTED.clear()
        PREVIEW.clear()
        PREVIEW.update({"ok": True, "would_delete": 1})

    def tearDown(self):
        permissions.AUDIT_LOG = self._orig_log
        approval_store.DB_PATH = self._orig_db
        self._tmp.cleanup()

    def file_request(self, tool=dummy_delete, item="row-1"):
        """The agent asks for a destructive action; returns the pending request id."""
        out = tool(item)
        self.assertEqual(out["status"], "pending_approval")
        return out["request_id"]

    def audit(self):
        return [json.loads(line) for line in permissions.AUDIT_LOG.read_text().splitlines()]


class TestReview(ApprovalCase):
    def test_filing_a_request_executes_nothing(self):
        self.file_request()
        self.assertEqual(EXECUTED, [])

    def test_approve_runs_the_tool_once_and_records_the_reviewer(self):
        rid = self.file_request()
        req = review.load(rid)
        review.check_can_execute(req)
        status, result = review.approve(req, "bob")
        self.assertEqual((status, result["deleted"]), ("executed", 1))
        self.assertEqual(EXECUTED, ["row-1"])
        saved = review.load(rid)
        self.assertEqual((saved["status"], saved["reviewer"]), ("executed", "bob"))
        entry = self.audit()[-1]
        self.assertEqual((entry["decision"], entry["approver"], entry["request_id"]),
                         ("approved_by_human", "bob", rid))

    def test_a_second_approval_is_refused_and_nothing_runs_twice(self):
        rid = self.file_request()
        review.approve(review.load(rid), "bob")
        with self.assertRaises(review.ReviewError) as caught:
            review.check_can_execute(review.load(rid))
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(review.ReviewError):
            review.approve(review.load(rid), "carol")
        self.assertEqual(EXECUTED, ["row-1"])

    def test_simultaneous_approvals_execute_exactly_once(self):
        rid = self.file_request()
        req = review.load(rid)

        def attempt(name):
            try:
                return review.approve(req, name)[0]
            except review.ReviewError:
                return "refused"

        with ThreadPoolExecutor(8) as pool:
            outcomes = list(pool.map(attempt, [f"r{i}" for i in range(8)]))
        self.assertEqual(outcomes.count("executed"), 1)
        self.assertEqual(outcomes.count("refused"), 7)
        self.assertEqual(EXECUTED, ["row-1"])

    def test_a_request_that_no_longer_validates_stays_pending(self):
        rid = self.file_request()
        PREVIEW.update({"ok": False, "error": "The rows are gone."})
        with self.assertRaises(review.ReviewError) as caught:
            review.check_can_execute(review.load(rid))
        self.assertEqual(caught.exception.status, 409)
        self.assertIn("The rows are gone.", caught.exception.message)
        self.assertEqual(review.load(rid)["status"], "pending")
        self.assertEqual(EXECUTED, [])

    def test_deny_records_the_reason_and_blocks_approval(self):
        rid = self.file_request()
        review.deny(review.load(rid), "bob", "too broad")
        saved = review.load(rid)
        self.assertEqual((saved["status"], saved["reviewer"], saved["result"]),
                         ("denied", "bob", "too broad"))
        self.assertEqual(self.audit()[-1]["decision"], "denied_by_human")
        with self.assertRaises(review.ReviewError):
            review.deny(review.load(rid), "bob", "again")
        with self.assertRaises(review.ReviewError):
            review.check_can_execute(review.load(rid))
        self.assertEqual(EXECUTED, [])

    def test_a_tool_that_raises_is_recorded_as_failed(self):
        rid = self.file_request(dummy_explode)
        status, result = review.approve(review.load(rid), "bob")
        self.assertEqual(status, "failed")
        self.assertFalse(result["ok"])
        self.assertEqual(review.load(rid)["status"], "failed")

    def test_the_requester_is_recorded_from_the_acting_user(self):
        with permissions.acting_as("alice"):
            rid = self.file_request()
        self.assertEqual(review.load(rid)["requester"], "alice")
        self.assertEqual(review.public(review.load(rid))["requester"], "alice")
        self.assertIsNone(review.load(self.file_request())["requester"])  # no named user

    def test_nobody_can_approve_a_request_they_caused(self):
        with permissions.acting_as("carol"):
            rid = self.file_request()
        for reviewer in ("carol", "Carol", "CAROL"):
            with self.subTest(reviewer):
                with self.assertRaises(review.ReviewError) as caught:
                    review.approve(review.load(rid), reviewer)
                self.assertEqual(caught.exception.status, 403)
                with self.assertRaises(review.ReviewError):
                    review.check_can_execute(review.load(rid), reviewer)
        self.assertEqual((review.load(rid)["status"], EXECUTED), ("pending", []))

    def test_someone_else_can_approve_it(self):
        with permissions.acting_as("carol"):
            rid = self.file_request()
        req = review.load(rid)
        review.check_can_execute(req, "bob")
        self.assertEqual(review.approve(req, "bob")[0], "executed")

    def test_the_requester_may_withdraw_their_own_request(self):
        with permissions.acting_as("carol"):
            rid = self.file_request()
        review.deny(review.load(rid), "carol", "changed my mind")
        self.assertEqual(review.load(rid)["status"], "denied")

    def test_a_queue_from_before_the_requester_column_is_upgraded(self):
        import sqlite3
        old = sqlite3.connect(approval_store.DB_PATH)
        old.execute("CREATE TABLE approval_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL,"
                    " tool TEXT NOT NULL, risk TEXT NOT NULL, args TEXT NOT NULL, kwargs TEXT NOT NULL, preview TEXT,"
                    " status TEXT NOT NULL DEFAULT 'pending', reviewer TEXT, reviewed_at TEXT, result TEXT, source TEXT)")
        old.execute("INSERT INTO approval_requests (created_at, tool, risk, args, kwargs, status) "
                    "VALUES ('2026-01-01T00:00:00', 'dummy_delete', 'HIGH', '[\"old\"]', '{}', 'pending')")
        old.commit()
        old.close()
        req = review.load(1)  # opening the queue adds the column
        self.assertIsNone(req["requester"])
        review.check_can_execute(req, "bob")  # old rows have no requester, so nothing to refuse

    def test_unknown_request_is_a_404(self):
        with self.assertRaises(review.ReviewError) as caught:
            review.load(9999)
        self.assertEqual(caught.exception.status, 404)

    def test_the_client_view_is_parsed_and_has_no_internals(self):
        view = review.public(review.load(self.file_request(item="row-7")))
        self.assertEqual((view["args"], view["status"], view["tool"]), (["row-7"], "pending", "dummy_delete"))
        self.assertEqual(view["preview"]["would_delete"], 1)
        self.assertEqual(view["requested_via"], "direct")


class TestLoadTokens(unittest.TestCase):
    def test_parses_users_and_roles(self):
        tokens = load_tokens(SPEC)
        self.assertEqual(tokens[ALICE], User("alice", "analyst"))
        self.assertEqual(tokens[BOB], User("bob", "approver"))

    def test_refuses_to_start_without_tokens(self):
        for spec in (None, "", "   ", " , "):
            with self.subTest(spec):
                with self.assertRaises(ValueError):
                    load_tokens(spec)

    def test_rejects_malformed_entries(self):
        bad = {
            "wrong shape": f"{ALICE}:alice",
            "too many parts": f"{ALICE}:alice:analyst:extra",
            "short token": "short:alice:analyst",
            "unknown role": f"{ALICE}:alice:admin",
            "bad name": f"{ALICE}:al ice:analyst",
            "empty name": f"{ALICE}::analyst",
            "duplicate token": f"{ALICE}:alice:analyst,{ALICE}:bob:approver",
        }
        for label, spec in bad.items():
            with self.subTest(label):
                with self.assertRaises(ValueError):
                    load_tokens(spec)


class TestAuthenticate(unittest.TestCase):
    def setUp(self):
        self.tokens = load_tokens(SPEC)

    def test_right_token_finds_its_user(self):
        self.assertEqual(authenticate(self.tokens, BOB).name, "bob")

    def test_wrong_empty_and_near_miss_tokens_find_nobody(self):
        for presented in ("", "nope", ALICE[:-1], ALICE + "x", ALICE.upper()):
            with self.subTest(presented):
                self.assertIsNone(authenticate(self.tokens, presented))

    def test_non_ascii_token_does_not_crash(self):
        self.assertIsNone(authenticate(self.tokens, "tökén-0123456789abcdef"))


class TestPendingRequestIds(unittest.TestCase):
    def test_reads_ids_from_json_results(self):
        outputs = [
            json.dumps({"ok": True, "rows": []}),
            json.dumps({"ok": False, "status": "pending_approval", "request_id": 7}),
        ]
        self.assertEqual(pending_request_ids(outputs), [7])

    def test_reads_ids_from_python_repr_and_ignores_duplicates(self):
        text = "{'ok': False, 'status': 'pending_approval', 'request_id': 12}"
        self.assertEqual(pending_request_ids([text, text]), [12])

    def test_ignores_everything_else(self):
        outputs = [
            None,
            "",
            "plain text mentioning pending_approval but no id",
            json.dumps({"status": "pending_approval", "request_id": "7"}),
            json.dumps({"status": "pending_approval", "request_id": True}),
            json.dumps({"status": "rejected", "request_id": 3}),
            json.dumps([1, 2, 3]),
        ]
        self.assertEqual(pending_request_ids(outputs), [])
        self.assertEqual(pending_request_ids(None), [])


class TestActingAs(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_log = permissions.AUDIT_LOG
        permissions.AUDIT_LOG = Path(self._tmp.name) / "audit_log.jsonl"

    def tearDown(self):
        permissions.AUDIT_LOG = self._orig_log
        self._tmp.cleanup()

    def entries(self):
        path = permissions.AUDIT_LOG
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_calls_inside_the_block_carry_the_user(self):
        with permissions.acting_as("alice"):
            ping_tool()
        self.assertEqual(self.entries()[-1]["user"], "alice")

    def test_calls_outside_the_block_carry_no_user(self):
        ping_tool()
        self.assertNotIn("user", self.entries()[-1])

    def test_user_is_cleared_afterwards_even_after_an_error(self):
        with self.assertRaises(RuntimeError):
            with permissions.acting_as("alice"):
                raise RuntimeError("boom")
        self.assertIsNone(permissions.get_user())

    def test_concurrent_users_never_see_each_other(self):
        barrier = threading.Barrier(8)

        def work(name):
            with permissions.acting_as(name):
                barrier.wait()  # all eight are inside their blocks at the same moment
                ping_tool()
                return permissions.get_user()

        names = [f"user{i}" for i in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            returned = list(pool.map(work, names))
        self.assertEqual(returned, names)
        logged = sorted(e["user"] for e in self.entries())
        self.assertEqual(logged, sorted(names))


@unittest.skipIf(TestClient is None, "needs fastapi and httpx: pip install fastapi httpx")
class TestHttp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_log = permissions.AUDIT_LOG
        permissions.AUDIT_LOG = Path(self._tmp.name) / "audit_log.jsonl"
        self.calls = []

        def fake_run(message, user=None):
            self.calls.append((message, user))
            if message == "explode":
                raise RuntimeError("secret internal detail")
            ping_tool()  # a real governed tool call, inside the user's block
            outputs = []
            if "delete" in message:
                outputs.append(
                    json.dumps({"ok": False, "status": "pending_approval", "request_id": 41})
                )
            return {"answer": f"echo: {message}", "tool_outputs": outputs}

        app.dependency_overrides[get_tokens] = lambda: load_tokens(SPEC)
        app.dependency_overrides[get_agent] = lambda: fake_run
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        permissions.AUDIT_LOG = self._orig_log
        self._tmp.cleanup()

    def auth(self, token):
        return {"Authorization": f"Bearer {token}"}

    def chat(self, message, token=ALICE):
        return self.client.post("/chat", json={"message": message}, headers=self.auth(token))

    def audit(self):
        return [json.loads(line) for line in permissions.AUDIT_LOG.read_text().splitlines()]

    def test_health_is_open(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_chat_without_a_token_is_refused_and_the_agent_never_runs(self):
        response = self.client.post("/chat", json={"message": "hello"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["www-authenticate"], "Bearer")
        self.assertEqual(self.calls, [])

    def test_bad_tokens_and_bad_schemes_are_refused(self):
        for header in ("Bearer wrong-token-0123456789", "Bearer ", "Bearer", "Basic " + ALICE,
                       ALICE, ""):
            with self.subTest(header):
                response = self.client.post(
                    "/chat", json={"message": "hello"}, headers={"Authorization": header}
                )
                self.assertEqual(response.status_code, 401)
        self.assertEqual(self.calls, [])

    def test_me_reports_the_token_owner(self):
        response = self.client.get("/me", headers=self.auth(BOB))
        self.assertEqual(response.json(), {"user": "bob", "role": "approver"})
        self.assertEqual(self.client.get("/me").status_code, 401)

    def test_chat_runs_the_agent_as_the_user(self):
        response = self.chat("how many customers?")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["answer"], "echo: how many customers?")
        self.assertEqual(body["user"], "alice")
        self.assertEqual(body["pending_approvals"], [])
        self.assertEqual(self.calls, [("how many customers?", "alice")])

    def test_the_audit_log_records_who_asked(self):
        self.chat("one", ALICE)
        self.chat("two", BOB)
        self.assertEqual([e["user"] for e in self.audit()], ["alice", "bob"])
        self.assertTrue(all(e["source"] == "api" for e in self.audit()))

    def test_pending_approval_ids_are_returned(self):
        body = self.chat("please delete customer 1").json()
        self.assertEqual(body["pending_approvals"], [41])

    def test_invalid_messages_are_refused_before_the_agent_runs(self):
        for payload in ({}, {"message": ""}, {"message": "   "}, {"message": "x" * 4001},
                        {"message": 5}, {"msg": "hi"}):
            with self.subTest(payload):
                response = self.client.post("/chat", json=payload, headers=self.auth(ALICE))
                self.assertEqual(response.status_code, 422)
        self.assertEqual(self.calls, [])

    def test_agent_failures_do_not_leak_details(self):
        response = self.chat("explode")
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("secret internal detail", response.text)

    def test_the_user_does_not_stick_to_later_requests(self):
        self.chat("one", ALICE)
        self.assertIsNone(permissions.get_user())


@unittest.skipIf(TestClient is None, "fastapi and httpx are not installed")
class TestApprovalEndpoints(ApprovalCase):
    def setUp(self):
        super().setUp()
        app.dependency_overrides[get_tokens] = lambda: load_tokens(SPEC)
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        super().tearDown()

    def call(self, method, path, token=BOB, **kwargs):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.client.request(method, path, headers=headers, **kwargs)

    def test_analysts_and_anonymous_callers_cannot_review_anything(self):
        rid = self.file_request()
        routes = [("get", "/approvals"), ("get", f"/approvals/{rid}"),
                  ("post", f"/approvals/{rid}/approve"), ("post", f"/approvals/{rid}/deny")]
        for method, path in routes:
            with self.subTest(path, role="analyst"):
                self.assertEqual(self.call(method, path, ALICE).status_code, 403)
            with self.subTest(path, role="anonymous"):
                self.assertEqual(self.call(method, path, None).status_code, 401)
        self.assertEqual(review.load(rid)["status"], "pending")
        self.assertEqual(EXECUTED, [])

    def test_the_list_shows_pending_requests_by_default(self):
        first = self.file_request(item="a")
        second = self.file_request(item="b")
        review.deny(review.load(second), "bob", "no")
        body = self.call("get", "/approvals").json()
        self.assertEqual([r["id"] for r in body["requests"]], [first])
        everything = self.call("get", "/approvals?status=all").json()
        self.assertEqual([r["id"] for r in everything["requests"]], [first, second])
        self.assertEqual(self.call("get", "/approvals?status=bogus").status_code, 422)

    def test_the_detail_includes_a_fresh_preview(self):
        rid = self.file_request()
        PREVIEW["would_delete"] = 5
        body = self.call("get", f"/approvals/{rid}").json()
        self.assertEqual(body["current_preview"]["would_delete"], 5)
        self.assertEqual(self.call("get", "/approvals/9999").status_code, 404)

    def test_an_approver_can_approve_once(self):
        rid = self.file_request()
        response = self.call("post", f"/approvals/{rid}/approve")
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["status"], response.json()["approver"]), ("executed", "bob"))
        self.assertEqual(EXECUTED, ["row-1"])
        entry = self.audit()[-1]
        self.assertEqual((entry["decision"], entry["approver"], entry["source"]),
                         ("approved_by_human", "bob", "api"))
        self.assertEqual(self.call("post", f"/approvals/{rid}/approve").status_code, 409)
        self.assertEqual(EXECUTED, ["row-1"])

    def test_approving_refuses_when_the_preview_no_longer_passes(self):
        rid = self.file_request()
        PREVIEW.update({"ok": False, "error": "The rows are gone."})
        response = self.call("post", f"/approvals/{rid}/approve")
        self.assertEqual(response.status_code, 409)
        self.assertIn("The rows are gone.", response.json()["detail"])
        self.assertEqual((review.load(rid)["status"], EXECUTED), ("pending", []))

    def test_an_approver_cannot_approve_their_own_request(self):
        with permissions.acting_as("bob"):  # Bob is an approver, and here he is also the one asking
            rid = self.file_request()
        response = self.call("post", f"/approvals/{rid}/approve")
        self.assertEqual(response.status_code, 403)
        self.assertEqual((review.load(rid)["status"], EXECUTED), ("pending", []))
        self.assertEqual(self.call("get", f"/approvals/{rid}").json()["requester"], "bob")

    def test_an_approver_can_approve_a_request_someone_else_caused(self):
        with permissions.acting_as("alice"):
            rid = self.file_request()
        response = self.call("post", f"/approvals/{rid}/approve")
        self.assertEqual((response.status_code, response.json()["status"]), (200, "executed"))

    def test_an_approver_can_deny_with_or_without_a_reason(self):
        one, two = self.file_request(item="a"), self.file_request(item="b")
        r = self.call("post", f"/approvals/{one}/deny", json={"reason": "too broad"})
        self.assertEqual((r.status_code, r.json()["reason"]), (200, "too broad"))
        r = self.call("post", f"/approvals/{two}/deny")
        self.assertEqual((r.status_code, r.json()["reason"]), (200, "denied by reviewer"))
        self.assertEqual(self.call("post", f"/approvals/{one}/deny").status_code, 409)
        self.assertEqual(self.call("post", f"/approvals/{one}/approve").status_code, 409)
        self.assertEqual(self.call("post", "/approvals/9999/deny").status_code, 404)
        self.assertEqual(EXECUTED, [])

    def test_a_reason_that_is_too_long_is_refused(self):
        rid = self.file_request()
        r = self.call("post", f"/approvals/{rid}/deny", json={"reason": "x" * 501})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(review.load(rid)["status"], "pending")


if __name__ == "__main__":
    unittest.main()
