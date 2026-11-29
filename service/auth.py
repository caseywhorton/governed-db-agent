"""
service/auth.py: bearer-token authentication for the API.

Tokens come from one setting, API_TOKENS, a comma-separated list of token:user:role entries:

    API_TOKENS=<long-random-token>:alice:analyst,<another-token>:bob:approver

Generate a token with:  python -c "import secrets; print(secrets.token_urlsafe(24))"

This is the first, simplest stage of identity: a static list held by the server. Tokens are
compared in constant time, the service refuses to start without any, and a token that is too
short is rejected. It has no expiry, no rotation and no hashing at rest; those belong to the
real identity provider that replaces this in a later stage.

This module has no web-framework imports, so it can be tested on its own.
"""

import hmac
import re
from dataclasses import dataclass

ROLES = ("analyst", "approver")
MIN_TOKEN_LENGTH = 16
_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


@dataclass(frozen=True)
class User:
    name: str
    role: str


def load_tokens(spec) -> dict:
    """Parse API_TOKENS into {token: User}. Raises ValueError on anything malformed."""
    if not spec or not spec.strip():
        raise ValueError(
            "API_TOKENS is not set. Set it to comma-separated token:user:role entries, "
            "for example API_TOKENS=<token>:alice:analyst"
        )
    tokens = {}
    for number, entry in enumerate(spec.split(","), start=1):
        entry = entry.strip()
        if not entry:
            continue
        parts = entry.split(":")
        if len(parts) != 3:
            # Say which entry and how many parts, never the entry itself: it holds a secret.
            raise ValueError(
                f"API_TOKENS entry {number} has {len(parts)} part(s) separated by ':'. "
                "Each entry must look like token:user:role (exactly three parts)."
            )
        token, name, role = (p.strip() for p in parts)
        if len(token) < MIN_TOKEN_LENGTH:
            raise ValueError(
                f"The token for '{name}' is shorter than {MIN_TOKEN_LENGTH} characters."
            )
        if not _NAME.match(name):
            raise ValueError(f"Invalid user name '{name}': use letters, digits, '_', '.', '-'.")
        if role not in ROLES:
            raise ValueError(f"Unknown role '{role}' for '{name}'. Use one of {ROLES}.")
        if token in tokens:
            raise ValueError("Two API_TOKENS entries share the same token.")
        tokens[token] = User(name=name, role=role)
    if not tokens:
        raise ValueError("API_TOKENS contains no entries.")
    return tokens


def authenticate(tokens: dict, presented: str):
    """Return the User for a presented token, or None. Checks every token, in constant time."""
    found = None
    presented_bytes = presented.encode()
    for token, user in tokens.items():
        if hmac.compare_digest(token.encode(), presented_bytes):
            found = user
    return found
