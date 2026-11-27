-- Write your PostgreSQL query statement below
SELECT
    u.name AS name,
    COALESCE(SUM(r.distance), 0) AS travelled_distance
FROM
    Users AS u
    LEFT OUTER JOIN Rides AS r ON u.id = r.user_id
GROUP BY
    u.id,
    u.name
ORDER BY
    travelled_distance DESC,
    name ASC;