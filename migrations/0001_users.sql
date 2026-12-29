CREATE TABLE users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    username text NOT NULL UNIQUE CHECK (username COLLATE "C" ~ '^[A-Za-z0-9_-]{1,32}$')
);
