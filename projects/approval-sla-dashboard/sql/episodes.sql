CREATE OR REPLACE VIEW episodes AS
WITH intervals AS (
    SELECT import_id, request_id, revision, state AS stage, occurred_at AS entered_at, deadline,
           lead(occurred_at) OVER history AS exited_at,
           lead(decision) OVER history AS exit_decision,
           lead(previous_deadline) OVER history AS reported_exit_deadline
    FROM events
    WINDOW history AS (PARTITION BY import_id, request_id ORDER BY revision)
)
SELECT intervals.import_id, request_id, revision, stage, entered_at, exited_at,
       deadline, exit_decision, as_of,
       epoch(coalesce(exited_at, as_of) - entered_at) / 3600 AS hours,
       coalesce(exited_at, as_of) > coalesce(reported_exit_deadline, deadline) AS breached
FROM intervals
JOIN imports ON imports.id = intervals.import_id
WHERE stage IN ('LEAD_REVIEW', 'FINANCE_REVIEW');
