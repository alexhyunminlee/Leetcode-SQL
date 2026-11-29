-- Write your PostgreSQL query statement below
SELECT
    name,
    balance
FROM
    Users AS u
    INNER JOIN (
        SELECT account, SUM(amount) AS balance
        FROM Transactions
        GROUP BY
            account
        HAVING
            SUM(amount) > 10000
    ) AS t USING(account)
;