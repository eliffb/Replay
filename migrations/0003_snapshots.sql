CREATE TABLE snapshots (
    run_id        uuid REFERENCES runs(id),
    upto_seq      int NOT NULL,
    state_version int NOT NULL,
    state         jsonb NOT NULL,
    PRIMARY KEY (run_id, upto_seq)
);
