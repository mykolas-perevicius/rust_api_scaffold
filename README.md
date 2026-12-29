# rust_api_scaffold

A small Actix Web service with persistent users, PostgreSQL 17 and SQLx.
From a fresh checkout with Docker Compose v2 and BuildKit, run

```sh
docker compose up --build
```

Open [the request page](http://127.0.0.1:8080/docs) and choose POST /users.
Send a username, then use the returned ID to read, change or delete that row.
The page reads [OpenAPI 3](http://127.0.0.1:8080/openapi.json) locally.

Compose waits for Postgres, applies embedded migrations on API startup and
publishes only the API on loopback. The database uses trust authentication
on a private internal network for local development. Use a trusted machine.
`docker compose down` keeps your data. Adding `-v` deletes it.

## Start a new project

From a clean clone, run `python3 scripts/rename.py ../inventory-api` and
`cd ../inventory-api`. The directory name becomes the Cargo package and
binary name. The script copies tracked files without Git history, build
artifacts, the rename script or untracked configuration. Run the Compose
command above, or initialize a new Git repository with `git init`.
Choose a distinct project directory and stop the previous stack first
if it uses port 8080.

## HTTP contract

```sh
curl -i -H 'Content-Type: application/json' -d '{"username":"sample_1"}' http://127.0.0.1:8080/users
curl 'http://127.0.0.1:8080/users?limit=20&offset=0'
```

| Method and path | Success |
| --- | --- |
| POST /users | 201 with a UUID, username and Location header |
| GET /users/{id} | 200 with one user |
| GET /users | 200 with an array ordered by UUID |
| PUT /users/{id} | 200 with the replacement username and unchanged ID |
| DELETE /users/{id} | 204 with an empty body |
| GET /health | 200 while the process can answer, even during database outages |
| GET /ready | 200 after a successful database round trip, otherwise 503 |

POST and PUT take exactly one JSON string field, `username`. Use 1–32 ASCII
letters, digits, underscores or hyphens. Names are case-sensitive. A unique
constraint resolves races. Concurrent edits to the same row use last write
wins. The limit defaults to 20 (1–100) and offset to 0 (unsigned 32-bit).
Inserts and deletes between requests can shift offset pages.

Application errors look like
`{"error":{"code":409,"message":"Username already taken"}}`.
Expect 400 for invalid input, 404 for missing users, 409 for duplicates,
413 above 8 KiB of JSON, 415 for missing or wrong JSON content type,
500 for unexpected failures, 503 for database unavailability and 504
after five seconds on user routes. A timed-out write may still commit.
Check state before retrying. Each response includes a generated
`X-Request-ID`. JSON request logs contain that ID, the route template,
status and duration. Bodies, raw paths, query strings, SQL and client
headers stay out of request logs.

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
cargo audit
```

The Python suite uses the standard library to start a fresh Postgres
container and the compiled server on temporary ports. It checks real HTTP
requests, duplicate writes from two clients, recovery after stopping
Postgres, logs, limits and SIGTERM. It recompiles queries against the
migrated database and compares the results with `.sqlx`. It removes the
container and its volume on exit. No existing database is needed.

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

## Runtime and dependencies

The stripped Linux amd64 image measures 28.84 MB (28,838,217 bytes uncompressed, excluding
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

## Before exposing this service to the internet

There is no login. Anyone who can reach the API can read and change every
user. Add authentication and per-operation authorization, HTTPS, explicit
browser origin rules, rate limits and a trusted proxy configuration.
Restrict the docs and probes. Replace development trust authentication
with managed credentials and verified database TLS. Separate migration
privileges from the runtime role, protect backups, test restores, monitor
errors and review log retention and privacy across the whole stack.
