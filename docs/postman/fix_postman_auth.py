"""Tidy the Postman collections exported from the OpenAPI contracts (B06 - Kiran).

Postman's OpenAPI importer puts every API-key style header into ONE variable, {{apiKey}}.
Our API uses different headers, so this script gives each its own variable and adds the
widget headers:

  Authorization: Bearer  -> {{bearerToken}}        (unchanged)
  X-API-Key              -> {{secretApiKey}}
  X-Publishable-Key      -> {{publishableKey}}     (+ X-Conversation-Token and Origin headers)
  X-Conversation-Token   -> {{conversationToken}}
  X-Service-Token        -> {{serviceToken}}

Run after every re-export (Docker Desktop running, from the repo root):
  docker run --rm -v "${PWD}/docs/postman:/postman" -w /postman python:3.12-slim python fix_postman_auth.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

HEADER_VARIABLES = {
    "x-api-key": "{{secretApiKey}}",
    "x-publishable-key": "{{publishableKey}}",
    "x-conversation-token": "{{conversationToken}}",
    "x-service-token": "{{serviceToken}}",
}

# Widget calls that do NOT need a conversation token
NO_CONVERSATION_TOKEN = {
    ("POST", "/v1/chat/conversations"),
    ("GET", "/v1/widget/config"),
}


def request_path(request: dict) -> str:
    url = request.get("url") or {}
    raw = url if isinstance(url, str) else url.get("raw", "")
    return raw.replace("{{baseUrl}}", "").split("?")[0].strip()


def set_header(headers: list, name: str, value: str) -> bool:
    """Add the header if it is missing. Returns True if it was added."""
    if any(h.get("key", "").lower() == name.lower() for h in headers):
        return False
    headers.append({"key": name, "value": value, "type": "text"})
    return True


def fix_request(request: dict) -> int:
    changes = 0
    headers = request.setdefault("header", [])

    # 1. Auth set up by the importer as "API Key"
    auth = request.get("auth") or {}
    auth_header = None
    if auth.get("type") == "apikey":
        entries = {e.get("key"): e for e in auth.get("apikey") or []}
        auth_header = (entries.get("key") or {}).get("value", "")
        variable = HEADER_VARIABLES.get(auth_header.lower())
        if variable and "value" in entries and entries["value"].get("value") != variable:
            entries["value"]["value"] = variable
            changes += 1

    # 2. Key-style headers the importer may have added directly
    for header in headers:
        variable = HEADER_VARIABLES.get(header.get("key", "").lower())
        if variable and header.get("value") != variable:
            header["value"] = variable
            changes += 1

    # 3. Widget requests: conversation token + Origin
    uses_publishable_key = (auth_header or "").lower() == "x-publishable-key" or any(
        h.get("key", "").lower() == "x-publishable-key" for h in headers
    )
    if uses_publishable_key:
        method = request.get("method", "").upper()
        if (method, request_path(request)) not in NO_CONVERSATION_TOKEN:
            changes += set_header(headers, "X-Conversation-Token", "{{conversationToken}}")
        changes += set_header(headers, "Origin", "{{origin}}")

    return changes


def walk(items: list, counts: dict) -> None:
    for item in items:
        if "item" in item:
            walk(item["item"], counts)
        if "request" in item:
            counts["requests"] += 1
            if fix_request(item["request"]):
                counts["changed"] += 1


def main() -> int:
    files = sorted(HERE.glob("*.postman_collection.json"))
    if not files:
        print("No *.postman_collection.json files found next to this script.")
        return 1

    leftover = 0
    for path in files:
        collection = json.loads(path.read_text(encoding="utf-8"))
        counts = {"requests": 0, "changed": 0}
        walk(collection.get("item", []), counts)
        # The generic {{apiKey}} variable is no longer used
        collection["variable"] = [
            v for v in collection.get("variable", []) if v.get("key") != "apiKey"
        ]
        text = json.dumps(collection, indent=2, ensure_ascii=False) + "\n"
        path.write_text(text, encoding="utf-8", newline="\n")
        remaining = text.count("{{apiKey}}")
        leftover += remaining
        print(f"{path.name}: {counts['requests']} requests, {counts['changed']} updated, "
              f"{remaining} leftover {{{{apiKey}}}}")

    if leftover:
        print("\nWARNING: some {{apiKey}} remain (only in example responses is fine).")
    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
