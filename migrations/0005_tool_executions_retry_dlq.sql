-- One row per tool call that was ever started (ADR-006). The row is claimed
-- before the side effect, so a takeover can tell "never started" from
-- "may have happened".
CREATE TABLE tool_executions (
    idempotency_key     text PRIMARY KEY,   -- sha256(run_id, step_no, tool_call_id)
    run_id              uuid NOT NULL REFERENCES runs(id),
    step_no             int NOT NULL,
    tool_call_id        text NOT NULL,
    tool                text NOT NULL,
    tool_schema_version text NOT NULL,
    status              text NOT NULL
        CHECK (status IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'UNKNOWN')),
    attempt             int NOT NULL DEFAULT 0,
    lease_token         bigint,
    input               jsonb NOT NULL,
    result              jsonb,
    error_class         text,
    updated_at          timestamptz NOT NULL
);
CREATE INDEX tool_executions_run ON tool_executions (run_id);

-- A scheduled retry: the run is not offered before retry_at, and its outbox
-- message is not published before available_at.
ALTER TABLE runs ADD COLUMN retry_at timestamptz;
ALTER TABLE outbox ADD COLUMN available_at timestamptz;

-- Claims that made no progress; a run that keeps killing its worker is
-- eventually given up.
ALTER TABLE runs ADD COLUMN claimed_seq int NOT NULL DEFAULT 0;
ALTER TABLE runs ADD COLUMN stalls int NOT NULL DEFAULT 0;

-- Dead letter queue: runs the engine gave up on, until someone requeues them.
CREATE TABLE dead_letters (
    id            bigserial PRIMARY KEY,
    run_id        uuid NOT NULL REFERENCES runs(id),
    error_class   text NOT NULL,
    error_message text NOT NULL,
    created_at    timestamptz NOT NULL,
    requeued_at   timestamptz
);
CREATE INDEX dead_letters_open ON dead_letters (run_id) WHERE requeued_at IS NULL;
