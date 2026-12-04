-- Messages to publish to Redis, written in the same transaction as the change
-- they announce (transactional outbox, ADR-005).
CREATE TABLE outbox (
    id           bigserial PRIMARY KEY,
    topic        text NOT NULL,
    payload      jsonb NOT NULL,
    created_at   timestamptz NOT NULL,
    published_at timestamptz
);

-- The publisher only ever looks for unpublished rows.
CREATE INDEX outbox_unpublished ON outbox (id) WHERE published_at IS NULL;
-- The sweeper asks "was this run announced recently?".
CREATE INDEX outbox_run ON outbox ((payload ->> 'run_id'), created_at);

-- Who may write to a run, and until when. fencing_token grows by one on every
-- acquisition; a write carrying an older token is rejected.
CREATE TABLE leases (
    run_id        uuid PRIMARY KEY REFERENCES runs(id),
    worker_id     text NOT NULL,
    fencing_token bigint NOT NULL,
    expires_at    timestamptz NOT NULL
);
