"""Post the snapshot to the private importer with a GitHub-signed identity token.

The token audience contains the payload hash, so it cannot be reused for other data.
Nothing is uploaded as a workflow artifact and no staff data is printed.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

AUDIENCE_PREFIX = "hr-attendance-import:"


def audience_for(payload: str) -> str:
    return AUDIENCE_PREFIX + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _identity_token(audience: str) -> str:
    request = Request(
        os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&audience=" + quote(audience, safe=""),
        headers={"Authorization": "bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]},
    )
    with urlopen(request, timeout=30) as response:
        return json.load(response)["value"]


def main() -> int:
    payload = Path("output/attendance_snapshot.json").read_text(encoding="utf-8")
    url = os.environ["HR_APPS_SCRIPT_URL"].strip()
    if not url.startswith("https://script.google.com/"):
        raise SystemExit("HR_APPS_SCRIPT_URL is not configured.")
    for attempt in range(4):
        if attempt:
            time.sleep(20)
        try:
            # Tokens are short lived, so request a new one for every attempt.
            body = json.dumps({"action": "importSignedSnapshot", "token": _identity_token(audience_for(payload)),
                               "payload": payload}).encode("utf-8")
            request = Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urlopen(request, timeout=390) as response:
                result = json.loads(response.read(10_000).decode("utf-8"))
        except Exception as exc:
            print(f"Attempt {attempt + 1} was not confirmed: {type(exc).__name__}.")
            continue
        if result.get("ok"):
            print("Attendance was saved to the private HR Sheet.")
            return 0
        if not result.get("retry"):
            raise SystemExit("Importer: " + str(result.get("error") or "rejected")[:120])
    raise SystemExit("The importer did not confirm the snapshot.")


if __name__ == "__main__":
    raise SystemExit(main())
