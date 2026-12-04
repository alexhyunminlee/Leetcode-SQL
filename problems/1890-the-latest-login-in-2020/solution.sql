-- Write your PostgreSQL query statement below
SELECT
    user_id,
    MAX(time_stamp) AS last_stamp
FROM
    Logins
WHERE
    EXTRACT(YEAR FROM time_stamp::date) = 2020
GROUP BY
    user_id
;