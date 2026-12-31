CREATE TABLE jobs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id uuid UNIQUE NOT NULL,
    queued_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
CREATE INDEX pending_jobs ON jobs(id) WHERE finished_at IS NULL;

-- Local sample effect. No external delivery.
CREATE TABLE job_receipts (
    job_id bigint PRIMARY KEY REFERENCES jobs,
    processed_at timestamptz NOT NULL DEFAULT now()
);
