# rust_api_scaffold

From a fresh clone with Docker Compose v2, BuildKit and Python 3, run

```sh
python demo.py
```

Use `python3` if that is your Python 3 command. The same script runs on
macOS, Windows and Linux. It starts Postgres and the API, waits for startup
migrations, then prints the requests and responses. With accounts enabled
it signs up a disposable account, signs in, creates and lists a user, then
signs out everywhere. Passwords and tokens are redacted. The API keeps
running and the sample data remains in the local database.

To start the stack without creating sample data, run

```sh
docker compose up --build
```

Open [the request page](http://127.0.0.1:8080/docs). It uses the local
[OpenAPI description](http://127.0.0.1:8080/openapi.json) and no CDN.

<!-- auth -->
1. Choose **POST /accounts**. Use a disposable login and a unique test password of 15–128 characters.
2. Choose **POST /sessions** and re-enter that password. The page holds the bearer token in memory. Refreshing clears the page's copy.
3. Choose **POST /users** and enter a username. The page fills in the new ID for GET, PUT and DELETE.
4. Choose **DELETE /sessions** to sign out on all devices.
<!-- /auth -->

Compose waits for PostgreSQL 17, runs embedded migrations and publishes only
the API on loopback. Wait for `GET /ready` to return 200. The private database
network uses trust authentication for local development on a trusted host.
`docker compose down` keeps the data. Adding `-v` deletes it.

The first build downloads locked crates and checks SQL with committed metadata.
BuildKit caches subsequent builds. Behind a TLS-inspecting proxy, supply
a public CA bundle to the build with
`docker compose -f docker-compose.yml -f compose.ca.yml up --build`.
Set `BUILD_CA_FILE` if it lives outside `/etc/ssl/certs/ca-certificates.crt`.
The bundle is mounted for the build only. Never supply a private key.

## Start a new project

From a clean clone, choose a new directory outside the repository.

```sh
python3 scripts/rename.py ../inventory-api
python3 scripts/rename.py --no-auth --no-jobs ../catalog-api
```

The flags work independently. Omitting a module removes its code, migration,
SQLx metadata and dedicated dependencies. That step uses Cargo and rustfmt.
The directory name becomes the package and binary name. The script copies
tracked files without Git history, the rename script or untracked configuration.
Change into the new directory, run `git init` if desired and start Compose.
Stop the previous stack first if it uses port 8080.

Both Cargo features are on by default. You can also run with
`--no-default-features` and selectively enable `--features auth` or
`--features jobs`. Cargo switches alone leave migrations in place.
Use the rename flags only for **new** databases.

<!-- auth -->
## Accounts and sessions

Accounts own user records. Pass `Authorization: Bearer <token>` on all
`/users` calls and on DELETE /sessions. A missing or expired session gets
401. A row belonging to another account gets 404. Usernames are unique per
owner. Existing rows from migration 0001 belong to a reserved workspace
(the nil UUID). Assign them to verified owners before enabling real access.

POST /accounts and POST /sessions take `login` and `password` as JSON.
Logins use the same syntax as usernames. Passwords use Argon2id v19 with
a fresh salt, 19 MiB, two iterations and one lane, following the
[OWASP Password Storage Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html#argon2id).
Two blocking hash tasks may run at once per process. Tune the cost for your hardware.

Postgres stores a SHA-256 digest of each random bearer token. Sessions
expire after 12 hours. DELETE /sessions revokes all existing sessions for
the caller. Requests already authorized can finish. A database counter
admits five sign-in attempts per login in a fixed one-minute window,
including successes and unknown logins. Excess attempts return 429. Hash requests wait in FIFO order inside the
five-second deadline. Only admitted sign-ins spend an attempt. Restarting the app preserves both sessions and limits.
<!-- /auth -->

## User records

| Request | Success |
| --- | --- |
| POST /users | 201 with UUID, username and Location |
| GET /users/{id} | 200 with one record |
| GET /users?limit=20&after=0 | 200 with an array, each row including its cursor |
| PUT /users/{id} | 200 with the new username and unchanged ID |
| DELETE /users/{id} | 204 without a body |
| GET /health | 200 when the process answers, even during a database outage |
| GET /ready | 200 after a database round trip, otherwise 503 |
| GET /metrics | Prometheus text with status classes, pool gauges and job errors |

POST and PUT accept exactly one field, for example `{"username":"sample_1"}`.
Use 1–32 ASCII letters, digits, underscores or hyphens. Case matters.
Concurrent edits use last write wins.

**Safe retries.** Send a fresh UUID as `Idempotency-Key` on POST /users.
If a client times out, repeat the same body and key. The key and row commit
together. A replay returns the original 201 and ID even after edits or deletion.
Changing the body returns 409. Keys belong to one owner and persist indefinitely
in this example. Omitting the header makes each request independent.

**Paging.** Pass the last row's numeric `cursor` as `after` for the next page.
The default limit is 20 (range 1–100). Database identity values can have gaps.
Deleting the previous page's last row still leaves a usable cursor. Newer
committed rows can appear later. This is a live traversal. A transaction that
commits late with a smaller cursor can be missed. Use a snapshot for exports.

Application errors look like `{"error":{"code":409,"message":"Username already taken"}}`.
Expect 400 for invalid input, 404 for missing rows, 409 for conflicts,
413 above 8 KiB of JSON, 415 for missing or wrong JSON media type,
500 for unexpected failures, 503 for unavailable database connections and
504 for canceled statements or the five-second HTTP deadline. Postgres
limits each pooled statement to four seconds. Migrations use a separate
connection with a 30-second limit. Database errors log SQLSTATE and
constraint name when available, never the server message. Each response includes a
generated `X-Request-ID`. Request logs contain that ID, route template,
status and duration. Logs and metrics omit raw paths, credentials, usernames,
bodies and client headers.

<!-- jobs -->
## Database worker

Creating a user also queues one job in that transaction. Each API process
polls for work, sleeping 250 ms when idle or after a failure. The worker
uses `FOR UPDATE SKIP LOCKED`, inserts a local receipt and marks the job
finished in a single transaction. A crashed worker loses its lock when
Postgres detects disconnection. Uncommitted effects roll back and another
worker can retry. Inspect `jobs` and `job_receipts` to follow progress.
A failed effect rolls back to a savepoint. Retries wait one second and
then two seconds. After the third failure the job stops until an operator
fixes the cause and resets that job. Inspect and retry in psql with the
chosen numeric ID in place of 42.

```sql
SELECT id, attempts, dead_at FROM jobs WHERE dead_at IS NOT NULL;
UPDATE jobs SET attempts=0, dead_at=NULL, run_after=now()
WHERE id=42 AND dead_at IS NOT NULL RETURNING id;
```

There is no mail delivery. Keep work short and transactional. External effects
would need their own idempotency guarantees.
<!-- /jobs -->

## Run without Compose

Use stable Rust and an empty Postgres database you control. Export
`DATABASE_URL` (required, e.g. `postgres://localhost/postgres`).
`SERVER_HOST` defaults to 127.0.0.1 locally and 0.0.0.0 in the image.
`SERVER_PORT` defaults to 8080 and accepts 1–65535. See `.env.example`
for shell settings. The binary reads the process environment.

```sh
SQLX_OFFLINE=true cargo run --locked
```

Offline mode checks SQL against the committed metadata, so the build can
finish before the schema exists. At runtime the service connects, migrates
and then listens. Pool acquisition and readiness each allow two seconds.
The pool has eight connections. Migrations have a 30-second deadline.
Send SIGTERM to drain requests for up to eight seconds and close the pool.

## Tests and schema changes

Use stable Rust with rustfmt and Clippy, Docker, Python 3.9+ and cargo-audit
(`cargo install cargo-audit --locked`).

```sh
export SQLX_OFFLINE=true
cargo fmt --all -- --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
python3 tests/service.py
python3 tests/regressions.py
cargo audit
```

The Rust property test checks the username grammar. The Python suite uses the standard library to start a fresh Postgres
container and the compiled server on temporary ports. It checks real HTTP
requests, duplicate writes from two clients, recovery after stopping
Postgres, logs, limits and SIGTERM. It recompiles queries against the
migrated database and compares the results with `.sqlx`. It removes the
container and its volume on exit. It also runs the isolated migration test
against a second database seeded at version 1, applies each later migration
and checks the old row. No existing database is needed.

Add numbered migrations under `migrations/`. Keep applied migrations
unchanged. To refresh query metadata, point DATABASE_URL at a disposable
development database and use the matching SQLx CLI.

```sh
cargo install sqlx-cli --version 0.9.1 --locked --no-default-features --features postgres,rustls
unset SQLX_OFFLINE
cargo sqlx migrate run
cargo sqlx prepare
git add migrations .sqlx
```

## Browser and load tests

Use a disposable project on a Linux host with Docker cgroup v2 memory control.
Install Playwright in a Python virtual environment. These tests create data
and briefly lock the users table. Never run them against a shared database.

```sh
export COMPOSE_PROJECT_NAME=startertest COMPOSE_FILE=docker-compose.yml:compose.load.yml
docker compose up --build -d
python3 -m pip install playwright==1.62.0
python3 -m playwright install --with-deps chromium webkit firefox
python3 tests/docs.py
python3 tests/load.py
docker compose down -v
```

The load script verifies a 256 MiB API cgroup, with the Postgres server and
client outside it. Eight clients each send 125 GETs for the same record and
then 125 unique POSTs over persistent HTTP connections. It reports throughput,
nearest-rank p99 and maximum client latency by operation. Finally it holds
all eight pool connections, checks for 503 on the next read, verifies
liveness and releases the lock to check recovery. Actions prints the results
in the container job. Local `SMOKE_ONLY=1` skips memory verification.

## Runtime and dependencies

The stripped Linux amd64 image measures about 29.1 MB (uncompressed, excluding
Postgres). Check with `docker image inspect "$(docker compose images -q api)" --format '{{.Size}}'`
after startup. BuildKit caches registry downloads and compiled dependencies.
The distroless runtime runs as UID/GID 65532.

| Direct dependency | Purpose |
| --- | --- |
| actix-web | HTTP routing, extractors, async runtime and graceful shutdown |
| sqlx | PostgreSQL pool, TLS, migrations and checked query macros |
| serde | Typed JSON and query parameters |
| serde_json | JSON response objects |
| uuid | Database identifiers and random request IDs |
| tracing | Structured request events |
| tracing-subscriber | Filtered JSON output |
| argon2 | Password hashing and verification |
| tokio | Semaphore bounding memory-intensive password work |
| proptest (tests only) | Generated inputs for the username grammar |

## Before exposing this service to the internet

- Require HTTPS and verified database TLS. Replace trust authentication with
  managed credentials. Separate schema privileges from the runtime role.
- Require authentication and review ownership rules on every resource.
  Restrict registration, add abuse controls across logins and sources,
  design recovery, MFA and session management, and protect against lockout.
- Set trusted proxy and origin rules. Restrict access to the docs, probes
  and metrics. Review application, proxy and database logging together.
- Define retention for credentials, expired sessions, throttle windows,
  replayed payloads, job history and backups. Support erasure, including
  old usernames retained for replay. Test restore and migration procedures.
- Alert operators on dead jobs and sustained database errors.
  Benchmark realistic traffic and password costs before sizing the pool.

MIT © 2025 Mykolas Perevicius
