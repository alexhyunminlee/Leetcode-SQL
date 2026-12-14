-- Write your PostgreSQL query statement below
WITH department_max AS (
    SELECT
        departmentId,
        max_salary,
        d.name AS "name"
    FROM (
        SELECT departmentId, MAX(salary) AS max_salary
        FROM Employee
        GROUP BY departmentId
    ) AS e
    INNER JOIN Department AS d ON e.departmentId = d.id
)

SELECT
    dm.name AS "Department",
    e.name AS "Employee",
    e.salary AS "Salary"
FROM
    Employee AS e
    INNER JOIN department_max AS dm ON dm.departmentId = e.departmentId
WHERE
    e.salary = dm.max_salary;