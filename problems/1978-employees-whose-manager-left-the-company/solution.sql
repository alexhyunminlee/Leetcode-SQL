-- Write your PostgreSQL query statement below
SELECT
    employee_id
FROM
    Employees AS e
WHERE
    salary < 30000
    AND e.manager_id IS NOT NULL
    AND NOT EXISTS (
        SELECT 1 
        FROM Employees AS m
        WHERE m.employee_id = e.manager_id)
ORDER BY
    employee_id;