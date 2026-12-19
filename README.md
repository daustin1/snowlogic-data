# snowlogic-data

`open_trails.json`: open trail and lift counts per ski resort, read from each resort's public report.

Each entry has `sourceUpdatedAt` (when the resort says it wrote the report, or null), `fetchedAt`,
`publishedAt`, `updatedAt` (the report time when known, else the fetch time) and `sourceUrl`.
Counts can be out of date or wrong. Check the resort before you travel.

The MIT license in this repository covers the collector code. It does not license the data, which
belongs to its sources. Entries read from the MTN Powder feed (mtnpowder.com) are included without a
confirmed right to redistribute them: no terms for the feed were found and permission has not been
obtained.
To ask for a resort to be removed, open an issue.

    pip install --require-hashes --only-binary=:all: -r tools/requirements.txt
    python -m unittest discover -s tools/tests
