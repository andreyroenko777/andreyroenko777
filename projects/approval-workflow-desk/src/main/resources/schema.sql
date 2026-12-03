CREATE TABLE IF NOT EXISTS routing_rule (
    slot INT PRIMARY KEY CHECK (slot = 1),
    revision INT NOT NULL,
    threshold_cents BIGINT NOT NULL CHECK (threshold_cents > 0),
    hours INT NOT NULL CHECK (hours BETWEEN 1 AND 168)
);

INSERT INTO routing_rule (slot, revision, threshold_cents, hours)
SELECT 1, 1, 1500000, 24 WHERE NOT EXISTS (SELECT 1 FROM routing_rule WHERE slot = 1);

CREATE TABLE IF NOT EXISTS approval_request (
    id UUID PRIMARY KEY,
    owner VARCHAR(40) NOT NULL,
    title VARCHAR(120) NOT NULL,
    category VARCHAR(20) NOT NULL,
    cents BIGINT NOT NULL CHECK (cents > 0),
    reason VARCHAR(1000) NOT NULL,
    state VARCHAR(20) NOT NULL,
    requires_finance BOOLEAN NOT NULL,
    rule_revision INT NOT NULL,
    hours INT NOT NULL,
    revision INT NOT NULL,
    deadline BIGINT,
    updated_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS approval_event (
    request_id UUID NOT NULL REFERENCES approval_request(id),
    revision INT NOT NULL,
    actor VARCHAR(40) NOT NULL,
    decision VARCHAR(20) NOT NULL,
    previous_state VARCHAR(20),
    state VARCHAR(20) NOT NULL,
    occurred_at BIGINT NOT NULL,
    previous_deadline BIGINT,
    deadline BIGINT,
    note VARCHAR(1000) NOT NULL,
    PRIMARY KEY (request_id, revision)
);
