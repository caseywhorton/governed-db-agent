"""
review.py: what happens when a person reviews a pending high-risk request.

Both human entry points use this module: the command-line tool (approvals.py) and the API
endpoints (service/app.py). Keeping one copy means the two cannot drift apart on the rules
that matter: a request is executed at most once, the preview is re-run against the current
data first, and every outcome is written to the audit log with the reviewer's name.

This module never decides WHO may review. The CLI relies on the person being at the terminal,
and the API requires an approver token. The agent has no way to reach either.

No web-framework imports here, so it can be tested on its own.
"""

import json

import permissions
import approval_store as store
from langfuse import get_client, observe


class ReviewError(Exception):
    """A review step that cannot go ahead. `status` follows HTTP: 404 unknown request,
    409 the request is not in a state where this is possible."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _loads(value):
    """Stored arguments are JSON text. Anything else (None, already parsed) passes through."""
    if isinstance(value, (str, bytes)):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def public(req: dict) -> dict:
    """A request as a client should see it: arguments and preview parsed, nothing internal."""
    return {
        "id": req["id"],
        "status": req["status"],
        "created_at": req["created_at"],
        "tool": req["tool"],
        "risk": req["risk"],
        "args": _loads(req["args"]),
        "kwargs": _loads(req["kwargs"]),
        "preview": _loads(req["preview"]),
        "requested_via": req["source"] or "unknown",
        "requester": req.get("requester"),
        "reviewer": req["reviewer"],
        "reviewed_at": req["reviewed_at"],
        "result": _loads(req["result"]),
    }


def list_requests(status=None) -> list:
    return [public(r) for r in store.list_requests(status)]


def load(request_id: int) -> dict:
    req = store.get_request(request_id)
    if req is None:
        raise ReviewError(404, f"No request with id {request_id}.")
    return req


def current_preview(req: dict):
    """Re-run the tool's dry run against the data as it is NOW. None if the tool has none."""
    preview_fn = permissions.PREVIEWS.get(req["tool"])
    if preview_fn is None:
        return None
    try:
        return preview_fn(*_loads(req["args"]), **_loads(req["kwargs"]))
    except Exception as e:  # a broken preview must not take the reviewer's page down
        return {"ok": False, "error": f"Preview failed: {type(e).__name__}"}


def refuse_self_approval(req: dict, reviewer: str) -> None:
    """The person who caused a request may not approve it (they may still deny it, which withdraws it).

    Only as strong as the names are: the requester is the user the service recorded when the
    agent filed the request, and the reviewer is the token owner or the terminal user. Requests
    with no named requester (older rows, or filed outside the service) are not checked."""
    requester = req.get("requester")
    if requester and reviewer and requester.casefold() == reviewer.casefold():
        raise ReviewError(403, "You cannot approve a request you caused. Another approver must review it.")


def check_can_execute(req: dict, reviewer: str | None = None):
    """Raise ReviewError unless this request can be approved right now. Returns the fresh preview."""
    if reviewer is not None:
        refuse_self_approval(req, reviewer)
    if req["status"] != "pending":
        raise ReviewError(409, f"Request #{req['id']} is already {req['status']}; nothing to do.")
    if req["tool"] not in permissions.REGISTRY:
        raise ReviewError(409, f"Unknown tool '{req['tool']}'; cannot execute.")
    fresh = current_preview(req)
    if fresh is not None and not fresh.get("ok"):
        raise ReviewError(
            409,
            f"This request can no longer be executed: {fresh.get('error')} "
            "It stays pending; deny it if it is no longer wanted.",
        )
    return fresh


@observe(name="human-approval")
def _execute(req: dict, reviewer: str) -> dict:
    get_client().update_current_span(
        metadata={
            "request_id": req["id"],
            "tool": req["tool"],
            "approver": reviewer,
            "requested_via": req["source"] or "unknown",
        }
    )
    fn = permissions.REGISTRY[req["tool"]]
    return fn(*_loads(req["args"]), **_loads(req["kwargs"]))


def approve(req: dict, reviewer: str):
    """Claim, execute and record a request. Returns (status, result).

    The claim is atomic, so two reviewers (or two clicks) can never run the same request
    twice: the loser gets a 409 and nothing is executed. If the tool raises, the request is
    recorded as failed rather than left half-handled.
    """
    refuse_self_approval(req, reviewer)  # enforced here too, so no caller can skip it
    if not store.claim_request(req["id"], reviewer):
        raise ReviewError(409, "Someone else handled this request first; nothing was executed.")
    try:
        result = _execute(req, reviewer)
    except Exception as e:
        result = {"ok": False, "error": f"Execution raised {type(e).__name__}: {e}"}
    status = "executed" if isinstance(result, dict) and result.get("ok") else "failed"
    store.finish_request(req["id"], status, result)
    permissions.log_event(
        {
            "timestamp": store._now(),
            "tool": req["tool"],
            "risk": req["risk"],
            "decision": "approved_by_human",
            "source": permissions.get_source(),
            "requested_via": req["source"] or "unknown",
            "approver": reviewer,
            "request_id": req["id"],
            "outcome": "ok" if status == "executed" else "error",
            "result": result,
        }
    )
    return status, result


def deny(req: dict, reviewer: str, reason: str) -> None:
    if not store.deny_request(req["id"], reviewer, reason):
        raise ReviewError(409, f"Request #{req['id']} is already {_current_status(req['id'])}; nothing to do.")
    permissions.log_event(
        {
            "timestamp": store._now(),
            "tool": req["tool"],
            "risk": req["risk"],
            "decision": "denied_by_human",
            "source": permissions.get_source(),
            "requested_via": req["source"] or "unknown",
            "approver": reviewer,
            "request_id": req["id"],
            "reason": reason,
        }
    )


def _current_status(request_id: int) -> str:
    latest = store.get_request(request_id)
    return latest["status"] if latest else "unknown"
