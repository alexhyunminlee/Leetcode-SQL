-- Write your PostgreSQL query statement below
WITH earliest_log AS(
    SELECT player_id, MIN(event_date) AS earliest_log
    FROM Activity
    GROUP BY player_id
),
consecutive_logs AS(
    SELECT 
        a.player_id AS "player_id"
    FROM Activity AS a
    INNER JOIN earliest_log 
        ON (a.player_id = earliest_log.player_id) AND (a.event_date = earliest_log.earliest_log + 1)
)
SELECT
    ROUND(
        (SELECT COUNT (*) FROM consecutive_logs)::numeric
        / (SELECT COUNT(*) FROM earliest_log)
    , 2) AS "fraction"
;