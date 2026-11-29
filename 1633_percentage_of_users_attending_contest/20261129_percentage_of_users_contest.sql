-- Write your PostgreSQL query statement below
WITH t AS(
    SELECT COUNT(*) AS total
    FROM Users
)
SELECT
    contest_id,
    ROUND(r.participants::numeric / t.total * 100, 2) AS percentage
FROM
    (
        SELECT contest_id, COUNT(DISTINCT user_id) AS participants
        FROM Register
        GROUP BY contest_id
    ) As r
    CROSS JOIN t
ORDER BY
    r.participants DESC,
    contest_id ASC
;