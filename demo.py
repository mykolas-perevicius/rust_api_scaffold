"""Start the local Compose project and walk through its HTTP API."""

import http.client
import json
import secrets
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def exchange(method, path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    client = http.client.HTTPConnection("127.0.0.1", 8080, timeout=8)
    try:
        client.request(method, path, json.dumps(body) if body else None, headers)
        response = client.getresponse()
        raw = response.read()
        return response.status, json.loads(raw) if raw else None
    finally:
        client.close()


def show(data):
    if isinstance(data, dict):
        data = {
            k: "[redacted]" if k in ("token", "password") else v
            for k, v in data.items()
        }
    return json.dumps(data) if data is not None else ""


def request(method, path, expected, body=None, token=None):
    print(f"\n> {method} {path}", show(body))
    if token:
        print("> Authorization: Bearer [redacted]")
    status, answer = exchange(method, path, body, token)
    # A generated public workspace can also contain unrelated rows.
    visible = answer
    if token is None and isinstance(answer, list):
        visible = [{"username": "[redacted]"} for _ in answer]
    print(f"< {status}", show(visible))
    if status != expected:
        raise SystemExit(f"Expected HTTP {expected}. See docker compose logs api.")
    return answer


def main():
    subprocess.run(["docker", "compose", "up", "--build", "-d"], cwd=ROOT, check=True)
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            if exchange("GET", "/ready")[0] == 200:
                break
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.5)
    else:
        raise SystemExit("API did not become ready. See docker compose logs api db.")

    name = "demo_" + secrets.token_hex(6)
    token = None
    if (ROOT / "src/api/auth.rs").exists():
        credentials = {"login": name, "password": secrets.token_urlsafe(24)}
        request("POST", "/accounts", 201, credentials)
        token = request("POST", "/sessions", 200, credentials)["token"]
    try:
        created = request("POST", "/users", 201, {"username": name}, token)
        path = "/users"
        while True:
            page = request("GET", path, 200, token=token)
            if any(row["id"] == created["id"] for row in page):
                break
            if not page:
                raise SystemExit("The new row was missing from the list.")
            path = "/users?after=" + str(page[-1]["cursor"])
    finally:
        if token:
            request("DELETE", "/sessions", 204, token=token)
    print("\nAPI running at http://127.0.0.1:8080/docs. Stop with docker compose down.")


if __name__ == "__main__":
    main()
