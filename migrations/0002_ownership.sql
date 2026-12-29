-- The nil UUID reserves pre-auth records for the local, single-workspace build.
ALTER TABLE users
    DROP CONSTRAINT users_username_key,
    ADD COLUMN owner_id uuid NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000',
    ADD COLUMN cursor bigint GENERATED ALWAYS AS IDENTITY,
    ADD UNIQUE (owner_id, username),
    ADD UNIQUE (owner_id, cursor);
ALTER TABLE users ALTER COLUMN owner_id DROP DEFAULT;

-- Keep the original result even if the row is edited or removed.
CREATE TABLE creation_keys (
    owner_id uuid NOT NULL,
    request_key uuid NOT NULL,
    user_id uuid NOT NULL,
    username text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, request_key)
);
