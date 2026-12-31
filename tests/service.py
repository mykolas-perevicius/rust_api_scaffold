"""End-to-end tests. Only the container started here is stopped or removed."""

import concurrent.futures
import http.client
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path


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


token = ""
auth = Path("src/api/auth.rs").exists()
jobs = Path("src/jobs.rs").exists()


def call(
    method,
    path,
    body=None,
    mime="application/json",
    *,
    bearer=None,
    key=None,
    address=None,
):
    client = http.client.HTTPConnection("127.0.0.1", address or api_port, timeout=8)
    if isinstance(body, dict):
        body = json.dumps(body)
    headers = {"Content-Type": mime}
    session = token if bearer is None else bearer
    if session:
        headers["Authorization"] = "Bearer " + session
    if key:
        headers["Idempotency-Key"] = key
    client.request(method, path, body, headers)
    response = client.getresponse()
    raw = response.read()
    client.close()
    request_id = response.getheader("X-Request-ID")
    assert uuid.UUID(request_id).version == 4
    request_ids.add(request_id)
    if path in ("/docs", "/metrics"):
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
    for path in [
        "/users/bad",
        "/users?limit=101",
        "/users?limit=0",
        "/users?offset=-1",
        "/users?unexpected=private_marker",
    ]:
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
    page = call("GET", "/users?limit=1")[1]
    assert len(page) == 1 and page[0]["id"] == user["id"]
    cursor = page[0]["cursor"]
    assert call("GET", f"/users?limit=1&after={cursor}")[1][0]["id"] == other["id"]
    assert call("GET", "/users?after=-1")[0] == 400
    assert call("GET", "/users?offset=0")[0] == 400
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

    keyed_and_paged(container, cursor, other)
    metrics = call("GET", "/metrics")[1].decode()
    assert "http_requests_total" in metrics and "db_pool_idle" in metrics
    assert "private_marker" not in metrics and (not token or token not in metrics)

    # Send headers but withhold the body until the application deadline.
    client = http.client.HTTPConnection("127.0.0.1", api_port, timeout=8)
    client.request(
        "POST",
        "/users",
        headers={
            "Authorization": "Bearer " + token,
            "Content-Length": "42",
            "Content-Type": "application/json",
        },
    )
    response = client.getresponse()
    assert response.status == json.load(response)["error"]["code"] == 504
    client.close()


def sql(container, statement):
    return docker(
        "exec",
        container,
        "psql",
        "-U",
        "postgres",
        "-Atq",
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        statement,
    )


def locked(container, table):
    return holding(container, f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")


@contextmanager
def holding(container, statement):
    proc = subprocess.Popen(
        [
            "docker",
            "exec",
            "-i",
            container,
            "psql",
            "-U",
            "postgres",
            "-Atq",
            "-v",
            "ON_ERROR_STOP=1",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        proc.stdin.write(f"BEGIN; {statement}; SELECT 1;\n")
        proc.stdin.flush()
        assert proc.stdout.readline().strip() == "1"
        yield
    finally:
        proc.stdin.close()
        proc.stdout.close()
        assert proc.wait(timeout=10) == 0


def keyed_and_paged(container, cursor, other):
    # The row at cursor was deleted. A new insert must not shift the next page.
    key = str(uuid.uuid4())
    body = {"username": "retry"}
    with locked(container, "users"):
        client = http.client.HTTPConnection("127.0.0.1", api_port, timeout=0.2)
        client.request(
            "POST",
            "/users",
            json.dumps(body),
            {
                "Content-Type": "application/json",
                "Authorization": "Bearer " + token,
                "Idempotency-Key": key,
            },
        )
        try:
            client.getresponse()
            raise AssertionError("Expected client timeout")
        except TimeoutError:
            pass
        finally:
            client.close()
        eventually(
            lambda: (
                sql(
                    container,
                    "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type='Lock' AND query LIKE 'INSERT INTO users%'",
                )
                == "1"
            )
        )
    eventually(
        lambda: (
            sql(container, "SELECT count(*) FROM users WHERE username='retry'") == "1"
        )
    )
    status, original = call("POST", "/users", body, key=key)
    assert status == 201
    assert call("POST", "/users", body, key=key) == (201, original)
    assert call("POST", "/users", {"username": "changed"}, key=key)[0] == 409
    assert call("POST", "/users", body, key="bad")[0] == 400
    after = call("GET", f"/users?after={cursor}")[1]
    assert [u["id"] for u in after] == [other["id"], original["id"]]
    assert call("GET", f"/users?after={after[-1]['cursor']}")[1] == []
    repeat_key = str(uuid.uuid4())

    def write_once(_):
        return call("POST", "/users", {"username": "once"}, key=repeat_key)

    with concurrent.futures.ThreadPoolExecutor(2) as clients:
        left, right = clients.map(write_once, range(2))
    assert left == right and left[0] == 201
    assert sql(container, "SELECT count(*) FROM users WHERE username='once'") == "1"
    if auth:
        second = account("other")
        path = "/users/" + original["id"]
        assert call("GET", "/users", bearer=second) == (200, [])
        assert call("GET", path, bearer=second)[0] == 404
        assert call("PUT", path, {"username": "changed"}, bearer=second)[0] == 404
        assert call("DELETE", path, bearer=second)[0] == 404
        assert call("GET", path) == (200, original)
        assert (
            call("POST", "/users", body, key=key, bearer=second)[1]["id"]
            != original["id"]
        )


secrets = []


def account(name):
    credentials = {"login": name, "password": uuid.uuid4().hex}
    secrets.append(credentials["password"])
    assert call("POST", "/accounts", credentials)[0] == 201
    result = signin(credentials)
    if name == "primary":
        another = signin(credentials)
        assert call("DELETE", "/sessions", bearer=result)[0] == 204
        for expired in [result, another]:
            assert call("GET", "/users", bearer=expired)[0] == 401
        return signin(credentials)
    return result


def signin(credentials):
    status, data = call("POST", "/sessions", credentials)
    assert status == 200, status
    secrets.append(data["token"])
    return data["token"]


@contextmanager
def running(env, logs):
    server = subprocess.Popen([binary], env=env, stdout=logs)
    try:
        eventually(
            lambda: call("GET", "/ready", address=int(env["SERVER_PORT"]))[0] == 200
        )
        yield server
    finally:
        if server.poll() is None:
            server.terminate()
            assert server.wait(timeout=12) == 0


def run_servers(env, logs, container):
    global token
    wrong = {"login": "private_marker", "password": uuid.uuid4().hex}
    with running(env, logs):
        if auth:
            assert call("GET", "/users")[0] == 401
            token = account("primary")
            assert call("POST", "/sessions", {**wrong, "login": "primary"})[0] == 401
            assert (
                sql(
                    container,
                    "SELECT password_hash LIKE '$argon2id$v=19$m=19456,t=2,p=1$%' FROM accounts",
                )
                == "t"
            )
            for _ in range(5):
                assert call("POST", "/sessions", wrong)[0] == 401
        else:
            assert call("POST", "/sessions", wrong)[0] == 404
    with running(env, logs) as server:
        if auth:
            assert call("POST", "/sessions", wrong)[0] == 429
            assert call("GET", "/users")[0] == 200
            sql(
                container,
                "UPDATE login_windows SET start_time=now()-interval '2 minutes'",
            )
            assert call("POST", "/sessions", wrong)[0] == 401
        exercise(container)
        if jobs:
            eventually(
                lambda: (
                    sql(
                        container, "SELECT count(*) FROM jobs WHERE finished_at IS NULL"
                    )
                    == "0"
                )
            )
            # Crash the worker while the receipt is blocked. A second worker
            # must skip the locked job, then claim it when the first dies.
            with ExitStack() as replicas:
                with locked(container, "job_receipts"):
                    assert call("POST", "/users", {"username": "queued"})[0] == 201

                    def waiting():
                        return sql(
                            container,
                            "SELECT pid FROM pg_stat_activity WHERE wait_event_type='Lock' AND query LIKE 'INSERT INTO job_receipts%'",
                        ).splitlines()

                    eventually(lambda: len(waiting()) == 1)
                    first = waiting()
                    replica = replicas.enter_context(
                        running(dict(env, SERVER_PORT=str(port())), logs)
                    )
                    time.sleep(0.8)
                    assert replica.poll() is None and waiting() == first
                    server.kill()
                    server.wait(timeout=5)
                # The blocked backend can observe the disconnect once the lock is released.
                eventually(
                    lambda: (
                        sql(
                            container,
                            "SELECT count(*) FROM jobs WHERE finished_at IS NULL",
                        )
                        == "0"
                    )
                )
                assert sql(container, "SELECT count(*) FROM jobs") == sql(
                    container, "SELECT count(*) FROM job_receipts"
                )
        else:
            assert sql(container, "SELECT to_regclass('jobs') IS NULL") == "t"


def run():
    db_port = port()
    container = docker(
        "run",
        "-d",
        "-p",
        f"127.0.0.1:{db_port}:5432",
        "-e",
        "POSTGRES_HOST_AUTH_METHOD=trust",
        "postgres:17-alpine",
    )
    try:
        eventually(
            lambda: (
                subprocess.run(
                    ["docker", "exec", container, "pg_isready", "-h", "127.0.0.1"],
                    check=False,
                    stdout=subprocess.DEVNULL,
                ).returncode
                == 0
            )
        )
        env = dict(
            os.environ,
            DATABASE_URL=f"postgres://postgres@127.0.0.1:{db_port}/postgres",
            SERVER_PORT=str(api_port),
        )
        docker("exec", container, "createdb", "-U", "postgres", "upgrade")
        subprocess.run(
            ["cargo", "test", "--locked", "--test", "upgrade", "--", "--ignored"],
            env=dict(
                env,
                SQLX_OFFLINE="true",
                UPGRADE_DATABASE_URL=env["DATABASE_URL"].rsplit("/", 1)[0] + "/upgrade",
            ),
            check=True,
        )
        with tempfile.TemporaryFile(mode="w+") as logs:
            run_servers(env, logs, container)
            logs.seek(0)
            text = logs.read()
            assert all(
                s not in text
                for s in ["private_marker", "postgres://", "updated", "Bearer "]
                + secrets
            )
            logged = {
                json.loads(line)["fields"].get("request_id")
                for line in text.splitlines()
            }
            assert request_ids <= logged

        # Recompile against the migrated database and compare with offline metadata.
        with tempfile.TemporaryDirectory() as cache:
            env.update(SQLX_OFFLINE="false", SQLX_OFFLINE_DIR=cache)
            subprocess.run(["cargo", "check", "--locked"], env=env, check=True)

            def metadata(folder):
                return {
                    p.name: json.loads(p.read_text())
                    for p in Path(folder).glob("query-*.json")
                }

            assert metadata(cache) == metadata(".sqlx"), "Refresh .sqlx metadata"
    finally:
        docker("rm", "-fv", container)


if __name__ == "__main__":
    api_port = port()
    request_ids = set()
    subprocess.run(
        ["cargo", "build", "--locked"],
        check=True,
        env=dict(os.environ, SQLX_OFFLINE="true"),
    )
    target = json.loads(
        subprocess.check_output(
            ["cargo", "metadata", "--format-version=1", "--no-deps"]
        )
    )["target_directory"]
    binary = Path(target, "debug", "rust_api_scaffold")
    for url, server_port, expected in [
        ("invalid_private_marker", "8080", "DATABASE_URL"),
        ("postgres://localhost/db", "0", "SERVER_PORT"),
    ]:
        bad = subprocess.run(
            [binary],
            env=dict(os.environ, DATABASE_URL=url, SERVER_PORT=server_port),
            check=False,
            capture_output=True,
            text=True,
            timeout=4,
        )
        assert (
            bad.returncode
            and expected in bad.stderr
            and "private_marker" not in bad.stderr
        )
    run()
    print("HTTP, recovery, shutdown and SQLx metadata checks passed")
