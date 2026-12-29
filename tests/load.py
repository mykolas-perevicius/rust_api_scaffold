"""Measure the Compose API only. Use a new disposable Compose project."""

import json
import math
import os
import subprocess
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from time import perf_counter

import service

workers = 8
samples = 125
service.api_port = 8080
service.request_ids = set()


def compose(*args):
    return subprocess.check_output(["docker", "compose", *args], text=True).strip()


def memory_limit():
    api = compose("ps", "-q", "api")
    pid = service.docker("inspect", "-f", "{{.State.Pid}}", api)
    # Inspect the live cgroup, since some rootless engines ignore --memory.
    group = Path(f"/proc/{pid}/cgroup").read_text().split("0::")[-1].strip()
    folder = Path("/sys/fs/cgroup") / group.lstrip("/")
    limit = (folder / "memory.max").read_text().strip()
    print("API cgroup memory.max", limit, flush=True)
    assert limit == "268435456", "Run on a cgroup v2 engine with memory control"
    return folder


def measure(method, path, expected):
    barrier = threading.Barrier(workers + 1)
    headers = {"Content-Type": "application/json"}
    if service.token:
        headers["Authorization"] = "Bearer " + service.token

    def client(index):
        conn = HTTPConnection("127.0.0.1", 8080, timeout=10)
        times = []
        try:
            barrier.wait(timeout=10)
            for i in range(samples):
                body = (
                    json.dumps({"username": f"item_{index}_{i}"})
                    if method == "POST"
                    else None
                )
                start = perf_counter()
                conn.request(method, path, body, headers)
                response = conn.getresponse()
                response.read()
                times.append(1000 * (perf_counter() - start))
                assert response.status == expected, response.status
            return times
        finally:
            conn.close()

    with ThreadPoolExecutor(workers) as clients:
        results = [clients.submit(client, i) for i in range(workers)]
        start = perf_counter()
        barrier.wait(timeout=10)
        timings = [t for result in results for t in result.result()]
        elapsed = perf_counter() - start
    timings.sort()
    n = len(timings)
    print(
        f"{method} {n} successes in {elapsed:.3f}s, {n / elapsed:.1f} req/s, "
        f"p99 {timings[math.ceil(0.99 * n) - 1]:.2f} ms, max {timings[-1]:.2f} ms",
        flush=True,
    )


def saturate(path):
    db = compose("ps", "-q", "db")
    with ThreadPoolExecutor(workers) as clients:
        with service.locked(db, "users"):
            blocked = [
                clients.submit(service.call, "GET", path) for _ in range(workers)
            ]
            service.eventually(
                lambda: (
                    service.sql(
                        db,
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE wait_event_type='Lock' AND query LIKE 'SELECT id, username FROM users%'",
                    )
                    == "8"
                )
            )
            start = perf_counter()
            status, _ = service.call("GET", path)
            elapsed = perf_counter() - start
            assert status == 503
            assert service.call("GET", "/health")[0] == 200
            print(
                f"8/8 busy, next read HTTP {status} after {elapsed:.3f}s, liveness 200",
                flush=True,
            )
        assert all(f.result()[0] == 200 for f in blocked)
    assert service.call("GET", path)[0] == 200
    print("All eight blocked reads completed and the next read returned 200")


if __name__ == "__main__":
    service.eventually(lambda: service.call("GET", "/ready")[0] == 200)
    cgroup = None if os.getenv("SMOKE_ONLY") == "1" else memory_limit()
    if cgroup is None:
        print("Functional smoke only. No memory limit verified.")
    if service.auth:
        service.token = service.account(uuid.uuid4().hex)
    status, seed = service.call("POST", "/users", {"username": uuid.uuid4().hex})
    assert status == 201
    path = "/users/" + seed["id"]
    measure("GET", path, 200)
    measure("POST", "/users", 201)
    saturate(path)
    if cgroup and (cgroup / "memory.peak").exists():
        print("API peak bytes", (cgroup / "memory.peak").read_text().strip())
