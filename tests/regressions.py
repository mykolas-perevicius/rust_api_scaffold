"""Adversarial timing tests against one disposable Postgres. Run from the repo root."""

import json
import os
import subprocess
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import service as s


def sql(statement):
    return s.sql(db, statement)


def fields(logs):
    return [
        json.loads(line)["fields"] for line in Path(logs.name).read_text().splitlines()
    ]


def setUpModule():
    global db, env
    port = s.port()
    db = s.docker(
        "run",
        "-d",
        "-p",
        f"127.0.0.1:{port}:5432",
        "-e",
        "POSTGRES_HOST_AUTH_METHOD=trust",
        "postgres:17-alpine",
    )
    unittest.addModuleCleanup(s.docker, "rm", "-fv", db)
    s.eventually(
        lambda: (
            subprocess.call(
                [
                    "docker",
                    "exec",
                    db,
                    "pg_isready",
                    "-U",
                    "postgres",
                    "-h",
                    "127.0.0.1",
                ],
                stdout=subprocess.DEVNULL,
            )
            == 0
        )
    )
    s.api_port = s.port()
    s.request_ids = set()
    env = dict(
        os.environ,
        SERVER_PORT=str(s.api_port),
        DATABASE_URL=f"postgres://postgres@127.0.0.1:{port}/postgres",
    )
    meta = json.loads(
        subprocess.check_output(
            ["cargo", "metadata", "--no-deps", "--format-version=1"]
        )
    )
    s.binary = Path(meta["target_directory"], "debug", meta["packages"][0]["name"])
    with tempfile.NamedTemporaryFile() as logs, s.running(env, logs):
        if s.auth:
            s.token = s.account("suite")
    if os.getenv("MUTATION_BUILD"):
        subprocess.run(
            ["cargo", "build", "--locked"],
            env=dict(env, SQLX_OFFLINE="false"),
            check=True,
        )


class Regression(unittest.TestCase):
    def setUp(self):
        self.logs = tempfile.NamedTemporaryFile()
        self.addCleanup(self.logs.close)

    def server(self):
        return s.running(env, self.logs)

    @unittest.skipUnless(s.auth, "auth disabled")
    def test_hash_queue(self):
        with self.server(), ThreadPoolExecutor(3) as clients:
            accounts = [
                {"login": uuid.uuid4().hex, "password": uuid.uuid4().hex}
                for _ in range(3)
            ]
            for account in accounts:
                self.assertEqual(s.call("POST", "/accounts", account)[0], 201)
            # Freeze both sign-ins between admission and hashing. A queued
            # third client must not spend its attempt until one slot frees.
            with s.locked(db, "accounts"):
                pending = [
                    clients.submit(s.call, "POST", "/sessions", a) for a in accounts
                ]
                s.eventually(
                    lambda: (
                        int(
                            sql(
                                "SELECT count(*) FROM login_windows WHERE login <> 'suite' AND length(login)=32"
                            )
                        )
                        >= 2
                    )
                )
                time.sleep(0.2)
                attempts = sql(
                    "SELECT sum(attempts) FROM login_windows WHERE length(login)=32"
                )
            statuses = sorted(f.result()[0] for f in pending)
            print("Concurrent sign-ins", statuses, "attempts before release", attempts)
            self.assertEqual((statuses, attempts), ([200] * 3, "2"))

    @unittest.skipUnless(s.auth, "auth disabled")
    def test_signup_contention(self):
        with self.server(), ThreadPoolExecutor(5) as clients:
            login = {"login": "queued_login", "password": uuid.uuid4().hex}
            self.assertEqual(s.call("POST", "/accounts", login)[0], 201)
            registrations = [
                clients.submit(
                    s.call,
                    "POST",
                    "/accounts",
                    {"login": uuid.uuid4().hex, "password": uuid.uuid4().hex},
                )
                for _ in range(4)
            ]
            status = s.call("POST", "/sessions", login)[0]
            self.assertEqual(
                (status, [f.result()[0] for f in registrations]), (200, [201] * 4)
            )

    @unittest.skipUnless(s.auth, "auth disabled")
    def test_expiry(self):
        with self.server():
            token = s.account("expiring")
            self.assertEqual(s.call("GET", "/users", bearer=token)[0], 200)
            where = "WHERE account_id=(SELECT id FROM accounts WHERE login='expiring')"
            remaining = float(
                sql(
                    "SELECT extract(epoch from expires_at-now()) FROM sessions " + where
                )
            )
            self.assertTrue(43180 < remaining <= 43200)
            sql("UPDATE sessions SET expires_at=now()-interval '1 second' " + where)
            self.assertEqual(s.call("GET", "/users", bearer=token)[0], 401)

    def test_blocked_write(self):
        with self.server():
            path = (
                "/users/" + s.call("POST", "/users", {"username": "original"})[1]["id"]
            )
            with s.locked(db, "users"):
                start = time.monotonic()
                status = s.call("PUT", path, {"username": "late"})[0]
                elapsed = time.monotonic() - start
                blocked = sql(
                    "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type='Lock' AND query LIKE 'UPDATE users%'"
                )
            time.sleep(0.2)
            saved = s.call("GET", path)[1]["username"]
            print(
                f"Blocked PUT {status} in {elapsed:.3f}s, {blocked} still waiting, changed={saved != 'original'}"
            )
            self.assertEqual((status, blocked, saved), (504, "0", "original"))
            self.assertTrue(
                any(e.get("sqlstate") == "57014" for e in fields(self.logs))
            )

    def test_api_logs(self):
        with self.server():
            for status in [201, 409]:
                self.assertEqual(
                    s.call("POST", "/users", {"username": "private_marker"})[0], status
                )
        self.assertTrue(
            any(
                e.get("sqlstate") == "23505"
                and e.get("constraint") == "users_owner_id_username_key"
                for e in fields(self.logs)
            )
        )
        self.assertNotIn("private_marker", Path(self.logs.name).read_text())

    def test_migration_logs(self):
        sql("CREATE DATABASE broken")
        s.docker(
            "exec",
            db,
            "psql",
            "-U",
            "postgres",
            "-d",
            "broken",
            "-c",
            "CREATE TABLE users (id int)",
        )
        broken = dict(
            env, DATABASE_URL=env["DATABASE_URL"].rsplit("/", 1)[0] + "/broken"
        )
        proc = subprocess.run(
            [s.binary],
            env=broken,
            stdout=self.logs,
            stderr=subprocess.PIPE,
            timeout=10,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue(any(e.get("sqlstate") == "42P07" for e in fields(self.logs)))

    def test_shutdown(self):
        with self.server() as server, ThreadPoolExecutor(1) as client:
            with s.locked(db, "users"):
                pending = client.submit(s.call, "GET", "/users")
                s.eventually(
                    lambda: (
                        sql(
                            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type='Lock' AND query LIKE 'SELECT id, username, cursor%'"
                        )
                        == "1"
                    )
                )
                server.terminate()
                time.sleep(0.6)
                self.assertIsNone(server.poll())
            self.assertEqual(pending.result()[0], 200)
            self.assertEqual(server.wait(timeout=10), 0)

    @unittest.skipUnless(s.jobs, "jobs disabled")
    def test_skip_locked(self):
        sql(
            "INSERT INTO jobs(id,user_id) OVERRIDING SYSTEM VALUE VALUES(-12,gen_random_uuid()),(-11,gen_random_uuid())"
        )
        with (
            s.holding(
                db, "DO $$ BEGIN PERFORM id FROM jobs WHERE id=-12 FOR UPDATE; END $$"
            ),
            self.server(),
        ):
            end = time.monotonic() + 2
            while (
                time.monotonic() < end
                and sql("SELECT count(*) FROM job_receipts WHERE job_id=-11") == "0"
            ):
                time.sleep(0.1)
            self.assertEqual(
                sql("SELECT job_id FROM job_receipts WHERE job_id IN (-12,-11)"), "-11"
            )

    @unittest.skipUnless(s.jobs, "jobs disabled")
    def test_poison_job(self):
        sql("ALTER TABLE job_receipts ADD CONSTRAINT reject_one CHECK(job_id<>-22)")
        sql(
            "INSERT INTO jobs(id,user_id) OVERRIDING SYSTEM VALUE VALUES(-22,gen_random_uuid()),(-21,gen_random_uuid())"
        )
        with self.server():
            time.sleep(1)
            with self.subTest("queue makes progress"):
                self.assertEqual(
                    sql("SELECT count(*) FROM job_receipts WHERE job_id=-21"), "1"
                )
            with self.subTest("logs"):
                self.assertTrue(
                    any(
                        e.get("sqlstate") == "23514"
                        and e.get("constraint") == "reject_one"
                        for e in fields(self.logs)
                    )
                )
            s.eventually(
                lambda: sql("SELECT dead_at IS NOT NULL FROM jobs WHERE id=-22") == "t"
            )
            self.assertEqual(sql("SELECT attempts FROM jobs WHERE id=-22"), "3")
            sql("ALTER TABLE job_receipts DROP CONSTRAINT reject_one")
            time.sleep(0.6)
            self.assertEqual(
                sql("SELECT count(*) FROM job_receipts WHERE job_id=-22"), "0"
            )
            sql("UPDATE jobs SET attempts=0,dead_at=NULL,run_after=now() WHERE id=-22")
            s.eventually(
                lambda: sql("SELECT count(*) FROM job_receipts WHERE job_id=-22") == "1"
            )

    def test_walkthrough(self):
        self.assertTrue(Path("demo.py").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
