-- The trace of a run (W3C traceparent), so every process continues it.
ALTER TABLE runs ADD COLUMN traceparent text;

-- Tell a takeover from a normal hand-over: a worker that finishes releases
-- its lease; one that died or stalled does not.
ALTER TABLE leases ADD COLUMN released boolean NOT NULL DEFAULT false;
ALTER TABLE leases ADD COLUMN taken_over_from text;
UPDATE leases SET released = true;
