SELECT grouping(stage) AS is_total, stage,
       count(*) FILTER (WHERE exited_at IS NOT NULL) AS closed,
       count(*) FILTER (WHERE exited_at IS NULL) AS waiting,
       count(*) FILTER (WHERE exited_at IS NOT NULL AND breached) AS closed_late,
       count(*) FILTER (WHERE exited_at IS NULL AND breached) AS waiting_late,
       quantile_cont(hours, 0.5) FILTER (WHERE exited_at IS NOT NULL) AS median_hours,
       quantile_cont(hours, 0.9) FILTER (WHERE exited_at IS NOT NULL) AS p90_hours,
       max(hours) FILTER (WHERE exited_at IS NULL) AS oldest_hours
FROM filtered
GROUP BY GROUPING SETS ((), (stage))
ORDER BY is_total DESC, stage;
