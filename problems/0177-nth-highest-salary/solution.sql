CREATE OR REPLACE FUNCTION NthHighestSalary(N INT) RETURNS TABLE (Salary INT) AS $$
#variable_conflict use_column
BEGIN
  RETURN QUERY (
    -- Write your PostgreSQL query statement below.
    SELECT CASE
        WHEN N < 1 THEN NULL
        WHEN N = 1 THEN (SELECT MAX(salary) FROM Employee)
        ELSE (
        SELECT DISTINCT salary
        FROM Employee
        ORDER BY SALARY DESC
        OFFSET (N-1) LIMIT 1)
    END
  );
END;
$$ LANGUAGE plpgsql;