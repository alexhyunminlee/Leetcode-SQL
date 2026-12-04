-- Write your PostgreSQL query statement below
SELECT
    employee_id,
    name,
    reports_count,
    average_age
FROM
    Employees AS e
    INNER JOIN (
        SELECT reports_to AS employee_id, COUNT(*) AS reports_count, ROUND(AVG(age)) AS average_age
        FROM Employees
        WHERE reports_to IS NOT NULL
        GROUP BY reports_to
    ) AS r USING(employee_id)
ORDER BY
    employee_id
;