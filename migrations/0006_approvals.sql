-- Questions waiting for a human, and how they were answered. Derived from the
-- ApprovalRequested / ApprovalDecided events, kept for listing and expiry.
CREATE TABLE approvals (
    id           bigserial PRIMARY KEY,
    run_id       uuid NOT NULL REFERENCES runs(id),
    step_no      int NOT NULL,
    tool_call_id text NOT NULL,
    tool         text NOT NULL,
    arguments    jsonb NOT NULL,
    risk         text NOT NULL,
    kind         text NOT NULL CHECK (kind IN ('permission', 'unknown_outcome')),
    reason       text NOT NULL,
    requested_at timestamptz NOT NULL,
    expires_at   timestamptz,
    decision     text CHECK (decision IN ('approve', 'reject', 'mark_done')),
    decided_by   text,
    comment      text,
    decided_at   timestamptz
);
-- A run waits for at most one answer at a time.
CREATE UNIQUE INDEX approvals_open ON approvals (run_id) WHERE decision IS NULL;
CREATE INDEX approvals_due ON approvals (expires_at) WHERE decision IS NULL;

-- Runs that were already waiting before this table existed.
INSERT INTO approvals (run_id, step_no, tool_call_id, tool, arguments, risk, kind,
                       reason, requested_at)
SELECT DISTINCT ON (r.id)
       r.id, (e.payload ->> 'step_no')::int, e.payload ->> 'tool_call_id',
       e.payload ->> 'tool_name', '{}'::jsonb, '', 'unknown_outcome',
       e.payload ->> 'reason', e.created_at
FROM runs r
JOIN events e ON e.run_id = r.id AND e.type = 'ApprovalRequested'
WHERE r.status = 'waiting_approval'
ORDER BY r.id, e.seq DESC;
