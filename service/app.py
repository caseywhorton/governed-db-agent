"""
service/app.py: the HTTP service in front of the governed agent.

    uvicorn service.app:app --port 8000

Endpoints
    GET  /health   open; says the service is up and which backend it uses
    GET  /me       who the token belongs to
    POST /chat     send a plain-English message to the agent (needs a bearer token)

  Approver tokens only (analysts get 403):
    GET  /approvals               list requests, filter with ?status=pending (default), approved, denied, executed, failed or all
    GET  /approvals/{id}          one request, with a fresh preview if it is still pending
    POST /approvals/{id}/approve  run the request (once) and record who approved it
    POST /approvals/{id}/deny     refuse it, with an optional reason

The service holds the database and model credentials; clients only ever hold an API token.
Every request runs as a named user, and that name is written to the audit log and attached
to the Langfuse trace. What the agent may do is unchanged: every tool call still passes
through permissions.py and, on Postgres, the database's own permissions.

Limits (see the README): one shared database login, so the database does not yet know which
person is asking or approving (only the audit log does); static tokens; no rate limiting; no chat
history; a request can be approved by anyone but its requester,
but that rests on the names the service records, not on the database.
"""

import logging
import os
from contextlib import asynccontextmanager
from functools import lru_cache

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field, field_validator

import permissions
import review

from .auth import User, authenticate, load_tokens
from .results import pending_request_ids

log = logging.getLogger("governed.service")

permissions.set_source("api")  # tag audit entries from this process


@lru_cache(maxsize=1)
def get_tokens() -> dict:
    return load_tokens(os.getenv("API_TOKENS"))


@lru_cache(maxsize=1)
def get_agent():
    """The agent's run function. Imported lazily so tests do not need model keys."""
    from agent import run

    return run


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Fail at startup, not on the first request, if the service is misconfigured.
    app.dependency_overrides.get(get_tokens, get_tokens)()
    app.dependency_overrides.get(get_agent, get_agent)()
    yield


app = FastAPI(title="Governed Database Assistant", version="0.1.0", lifespan=lifespan)


def current_user(
    authorization: str = Header(default=None), tokens: dict = Depends(get_tokens)
) -> User:
    scheme, _, presented = (authorization or "").partition(" ")
    user = authenticate(tokens, presented.strip()) if scheme.lower() == "bearer" else None
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def approver(user: User = Depends(current_user)) -> User:
    """Only approver tokens may review requests. Analysts can file them (through the agent), never settle them."""
    if user.role != "approver":
        raise HTTPException(status_code=403, detail="This action needs an approver token.")
    return user


def _review(call):
    """Run a review step, turning its refusals into HTTP errors."""
    try:
        return call()
    except review.ReviewError as e:
        raise HTTPException(status_code=e.status, detail=e.message)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)

    @field_validator("message")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message must not be blank")
        return value


class ChatResponse(BaseModel):
    answer: str
    user: str
    pending_approvals: list[int] = Field(default_factory=list)


@app.get("/health")
def health():
    return {"status": "ok", "backend": os.getenv("DB_BACKEND", "sqlite")}


@app.get("/me")
def me(user: User = Depends(current_user)):
    return {"user": user.name, "role": user.role}


@app.post("/chat", response_model=ChatResponse)
def chat(body: ChatRequest, user: User = Depends(current_user), run=Depends(get_agent)):
    try:
        with permissions.acting_as(user.name):
            out = run(body.message, user=user.name)
    except Exception:
        # The detail goes to the server log, never to the client. The message is not logged.
        log.exception("agent run failed for user %s", user.name)
        raise HTTPException(status_code=502, detail="The assistant could not complete this request.")
    return ChatResponse(
        answer=out["answer"],
        user=user.name,
        pending_approvals=pending_request_ids(out.get("tool_outputs")),
    )


STATUSES = ("pending", "approved", "denied", "executed", "failed", "all")


class DenyRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


@app.get("/approvals")
def list_approvals(status: str = "pending", user: User = Depends(approver)):
    if status not in STATUSES:
        raise HTTPException(status_code=422, detail=f"status must be one of: {', '.join(STATUSES)}")
    return {"requests": review.list_requests(None if status == "all" else status)}


@app.get("/approvals/{request_id}")
def get_approval(request_id: int, user: User = Depends(approver)):
    req = _review(lambda: review.load(request_id))
    out = review.public(req)
    if req["status"] == "pending":
        out["current_preview"] = review.current_preview(req)  # what approving would do right now
    return out


@app.post("/approvals/{request_id}/approve")
def approve_request(request_id: int, user: User = Depends(approver)):
    def go():
        req = review.load(request_id)
        review.check_can_execute(req, user.name)  # refuses self-approval; re-runs the preview on today's data
        with permissions.acting_as(user.name):
            status, result = review.approve(req, user.name)
        return {"id": request_id, "status": status, "approver": user.name, "result": result}

    return _review(go)


@app.post("/approvals/{request_id}/deny")
def deny_request(request_id: int, body: DenyRequest | None = None, user: User = Depends(approver)):
    reason = (body.reason if body and body.reason else None) or "denied by reviewer"

    def go():
        req = review.load(request_id)
        review.deny(req, user.name, reason)
        return {"id": request_id, "status": "denied", "approver": user.name, "reason": reason}

    return _review(go)
