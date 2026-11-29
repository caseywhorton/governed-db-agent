"""
service/results.py: pull approval-request ids out of the agent's tool outputs.

The agent returns the raw text of each tool result. A delete request comes back as a JSON
object with "status": "pending_approval" and a "request_id". The API reports those ids so a
client can tell the user which request is waiting for a human.
"""

import json
import re

_ID = re.compile(r"""["']request_id["']\s*:\s*(\d+)""")


def pending_request_ids(tool_outputs) -> list:
    ids = []
    for text in tool_outputs or []:
        if not isinstance(text, str) or "pending_approval" not in text:
            continue
        found = None
        try:
            data = json.loads(text)
            if isinstance(data, dict) and data.get("status") == "pending_approval":
                value = data.get("request_id")
                if isinstance(value, int) and not isinstance(value, bool):
                    found = value
        except ValueError:
            match = _ID.search(text)  # a Python-style repr instead of JSON
            if match:
                found = int(match.group(1))
        if found is not None and found not in ids:
            ids.append(found)
    return ids
