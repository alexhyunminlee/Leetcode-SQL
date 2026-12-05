-- Write your PostgreSQL query statement below
SELECT
    employee_id
FROM
    Employees AS e
    FULL OUTER JOIN Salaries AS s USING(employee_id)
WHERE
    e.employee_id IS NULL OR s.employee_id IS NULL
ORDER BY
    employee_id ASC;