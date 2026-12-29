"""End-to-end tests. Only the container started here is stopped or removed."""
import concurrent.futures
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import uuid


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def eventually(check):
    for _ in range(100):
        try:
            if check():
                return
        except (ConnectionError, http.client.RemoteDisconnected):
            pass
        time.sleep(0.1)
    raise AssertionError("Service did not become ready")


def call(method, path, body=None, mime="application/json"):
    client = http.client.HTTPConnection("127.0.0.1", api_port, timeout=8)
    if isinstance(body, dict):
        body = json.dumps(body)
    client.request(method, path, body, {"Content-Type": mime})
    response = client.getresponse()
    raw = response.read()
    client.close()
    request_id = response.getheader("X-Request-ID")
    assert uuid.UUID(request_id).version == 4
    request_ids.add(request_id)
    if path == "/docs":
        return response.status, raw
    data = json.loads(raw) if raw else None
    if response.status >= 400:
        assert data["error"]["code"] == response.status
        assert data["error"]["message"]
    return response.status, data


def exercise(container):
    eventually(lambda: call("GET", "/ready")[0] == 200)
    assert call("GET", "/users") == (200, [])
    assert b"/openapi.json" in call("GET", "/docs")[1]
    spec = call("GET", "/openapi.json")[1]
    assert set(spec["paths"]["/users/{id}"]) == {"get", "put", "delete"}
    for path in ["/users/bad", "/users?limit=101", "/users?limit=0",
                 "/users?offset=-1", "/users?unexpected=private_marker"]:
        assert call("GET", path)[0] == 400
    assert call("GET", "/private_marker")[0] == 404
    assert call("PATCH", "/users")[0] == 405
    for body in ["{", {}, {"username": " "}, {"username": "a", "x": 1}]:
        assert call("POST", "/users", body)[0] == 400
    assert call("POST", "/users", "{}", "text/plain")[0] == 415
    assert call("POST", "/users", "x" * 8193)[0] == 413

    barrier = threading.Barrier(2)

    def write(_):
        barrier.wait(timeout=5)
        return call("POST", "/users", {"username": "private_marker"})

    with concurrent.futures.ThreadPoolExecutor(2) as clients:
        results = sorted(clients.map(write, range(2)), key=lambda r: r[0])
    assert [r[0] for r in results] == [201, 409], results
    user = results[0][1]
    path = "/users/" + user["id"]
    assert call("GET", path) == (200, user)
    status, other = call("POST", "/users", {"username": "second"})
    assert status == 201
    ordered = sorted([user, other], key=lambda u: u["id"])
    for i in range(2):
        assert call("GET", f"/users?limit=1&offset={i}") == (200, [ordered[i]])
    assert call("PUT", path, {"username": "second"})[0] == 409
    user["username"] = "updated"
    assert call("PUT", path, {"username": "updated"}) == (200, user)

    docker("stop", "-t", "5", container)
    assert call("GET", "/health")[0] == 200
    assert call("GET", "/ready")[0] == 503
    assert call("GET", "/users")[0] == 503
    docker("start", container)
    eventually(lambda: call("GET", "/ready")[0] == 200)
    assert call("GET", path) == (200, user)
    assert call("DELETE", path) == (204, None)
    assert call("GET", path)[0] == call("DELETE", path)[0] == 404
    assert call("PUT", path, {"username": "missing"})[0] == 404

    # Send headers but withhold the body until the application deadline.
    client = http.client.HTTPConnection("127.0.0.1", api_port, timeout=8)
    client.request("POST", "/users", headers={"Content-Length": "42",
                                             "Content-Type": "application/json"})
    response = client.getresponse()
    assert response.status == json.load(response)["error"]["code"] == 504
    client.close()


def run():
    db_port = port()
    container = docker("run", "-d", "-p", f"127.0.0.1:{db_port}:5432",
                       "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "postgres:17-alpine")
    try:
        eventually(lambda: subprocess.run(
            ["docker", "exec", container, "pg_isready", "-h", "127.0.0.1"],
            stdout=subprocess.DEVNULL).returncode == 0)
        env = dict(os.environ, DATABASE_URL=f"postgres://postgres@127.0.0.1:{db_port}/postgres",
                   SERVER_PORT=str(api_port))
        with tempfile.TemporaryFile(mode="w+") as logs:
            server = subprocess.Popen([binary], env=env, stdout=logs)
            try:
                exercise(container)
            finally:
                server.terminate()
                server.wait(timeout=12)
            assert server.returncode == 0
            logs.seek(0)
            text = logs.read()
            assert all(s not in text for s in ["private_marker", "postgres://", "updated"])
            logged = {json.loads(line)["fields"]["request_id"] for line in text.splitlines()}
            assert request_ids <= logged

        # Recompile against the migrated database and compare with offline metadata.
        with tempfile.TemporaryDirectory() as cache:
            env.update(SQLX_OFFLINE="false", SQLX_OFFLINE_DIR=cache)
            subprocess.run(["cargo", "check", "--locked"], env=env, check=True)

            def metadata(folder):
                return {p.name: json.loads(p.read_text()) for p in Path(folder).glob("query-*.json")}

            assert metadata(cache) == metadata(".sqlx"), "Refresh .sqlx metadata"
    finally:
        docker("rm", "-fv", container)


if __name__ == "__main__":
    api_port = port()
    request_ids = set()
    subprocess.run(["cargo", "build", "--locked"], check=True, env=dict(os.environ, SQLX_OFFLINE="true"))
    target = json.loads(subprocess.check_output(
        ["cargo", "metadata", "--format-version=1", "--no-deps"]))["target_directory"]
    binary = Path(target, "debug", "rust_api_scaffold")
    for url, server_port, expected in [("invalid_private_marker", "8080", "DATABASE_URL"),
                                       ("postgres://localhost/db", "0", "SERVER_PORT")]:
        bad = subprocess.run([binary], env=dict(os.environ, DATABASE_URL=url, SERVER_PORT=server_port),
                             capture_output=True, text=True, timeout=4)
        assert bad.returncode and expected in bad.stderr and "private_marker" not in bad.stderr
    run()
    print("HTTP, recovery, shutdown and SQLx metadata checks passed")
