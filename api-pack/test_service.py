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

os.environ.setdefault("LANGFUSE_TRACING_ENABLED", "false")  # don't send test traces
os.environ.setdefault("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
os.environ.setdefault("LANGFUSE_SECRET_KEY", "sk-lf-test")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import permissions  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
