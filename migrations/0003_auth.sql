CREATE TABLE accounts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    login text UNIQUE NOT NULL,
    password_hash text NOT NULL
);
CREATE TABLE sessions (
    digest bytea PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES accounts ON DELETE CASCADE,
    expires_at timestamptz NOT NULL DEFAULT now() + interval '12 hours'
);
CREATE INDEX sessions_account ON sessions(account_id);
CREATE TABLE login_windows (
    login text PRIMARY KEY,
    start_time timestamptz NOT NULL DEFAULT now(),
    attempts integer NOT NULL DEFAULT 1
);
