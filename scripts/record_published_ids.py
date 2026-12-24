"""Remember which credential each published analyst ID uses, so later runs never change it.

    python scripts/record_published_ids.py <published copy>/_catalog/analysts.parquet [--apply]

Run after every publication (needs pyarrow and psycopg). Rows are only added: the first published
credential of a person at an institution stays. People published under several IDs are skipped.
"""

import argparse
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def published_codes(rows):
    """{(institution, name): credential} from the rows of the published analyst catalog."""
    codes = defaultdict(set)
    for row in rows:
        if row["id_tier"] == "cert_global":
            _, kind, digits = row["analyst_id"].split("_", 2)
            for institution in row["institutions"]:
                codes[institution, row["canonical_name"]].add(kind.upper() + digits)
    return {person: min(found) for person, found in codes.items() if len(found) == 1}


def main():
    import psycopg
    import pyarrow.parquet as pq

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("--apply", action="store_true")
    opt = parser.parse_args()
    people = published_codes(pq.read_table(opt.catalog).to_pylist())
    with psycopg.connect(f"host={ROOT}/postgresql/run port=5435 dbname=ima_reports") as conn:
        conn.execute((ROOT / "db/analyst_print_schema.sql").read_text())
        known = {(i, n): c for i, n, c in conn.execute(
            "SELECT institution, name, code FROM ima_reports.analyst_published_codes")}
        with conn.cursor() as cursor:
            cursor.executemany("""INSERT INTO ima_reports.analyst_published_codes (institution,name,code)
                VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""", [(*k, c) for k, c in people.items()])
        changed = {k: (known[k], c) for k, c in people.items() if known.get(k, c) != c}
        print("published people", len(people), "new", len(people.keys() - known.keys()), "changed ID", len(changed))
        for person, (old, new) in changed.items():
            print("CHANGED", *person, old, "->", new)
        if not opt.apply:
            conn.rollback()
            print("dry run: rolled back")


if __name__ == "__main__":
    main()
