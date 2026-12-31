ALTER TABLE jobs
    ADD COLUMN attempts integer NOT NULL DEFAULT 0,
    ADD COLUMN run_after timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN dead_at timestamptz;

DROP INDEX pending_jobs;
CREATE INDEX pending_jobs ON jobs(run_after, id)
    WHERE finished_at IS NULL AND dead_at IS NULL;
