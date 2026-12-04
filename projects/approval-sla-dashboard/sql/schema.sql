CREATE TABLE IF NOT EXISTS imports (
    id UUID PRIMARY KEY,
    name VARCHAR NOT NULL,
    created TIMESTAMP NOT NULL,
    as_of TIMESTAMP NOT NULL,
    quality JSON NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    import_id UUID NOT NULL REFERENCES imports(id),
    request_id VARCHAR NOT NULL,
    revision INTEGER NOT NULL,
    actor VARCHAR NOT NULL,
    decision VARCHAR NOT NULL,
    previous_state VARCHAR,
    state VARCHAR NOT NULL,
    occurred_at TIMESTAMP NOT NULL,
    previous_deadline TIMESTAMP,
    deadline TIMESTAMP,
    PRIMARY KEY (import_id, request_id, revision)
);
