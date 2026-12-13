-- Write your PostgreSQL query statement below
WITH lag_lead_rows AS (
    SELECT
        id,
        num,
        LAG(num) OVER(ORDER BY id) AS prev,
        LEAD(num) OVER(ORDER BY id) AS next
    FROM
        Logs
)
SELECT DISTINCT
    num AS "ConsecutiveNums"
FROM
    lag_lead_rows
WHERE
    num = prev
    AND num = next;