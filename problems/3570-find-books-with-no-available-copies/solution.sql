-- Write your PostgreSQL query statement below
SELECT
    book_id,
    title,
    author,
    genre,
    publication_year,
    current_borrowers
FROM
    library_books AS lb
    INNER JOIN (
        SELECT book_id, COUNT(*) AS current_borrowers
        FROM borrowing_records
        WHERE
            return_date IS NULL
        GROUP BY book_id
    ) AS br USING(book_id)
WHERE
    lb.total_copies = br.current_borrowers
ORDER BY
    br.current_borrowers DESC,
    lb.title ASC;