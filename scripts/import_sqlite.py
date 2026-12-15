"""Copy data from the old SQLite database into PostgreSQL.

    DATABASE_URL=postgresql://... python scripts/import_sqlite.py path/to/fasting.db [--append] [--only weights,fasts]

Refuses to write into tables that already hold rows unless --append is given.
Photos aren't in the database: copy the old uploads/ folder to the new UPLOAD_DIR.
"""
import argparse
import os
import sqlite3
import sys
from datetime import date, datetime, timezone

import psycopg

TABLES = {
    # table: (columns to copy, timestamp columns, date columns, boolean columns)
    "fasts": (["start_utc", "end_utc", "goal_hours", "planned_meal", "note"],
              {"start_utc", "end_utc", "planned_meal"}, set(), set()),
    "weights": (["ts", "weight", "note"], {"ts"}, set(), set()),
    "exercises": (["ts", "kind", "duration_min", "distance", "note", "source"], {"ts"}, set(), set()),
    "why_items": (["kind", "title", "body", "image", "target_date", "done", "created_ts"],
                  {"created_ts"}, {"target_date"}, {"done"}),
    "events": (None, set(), set(), set()),   # reshaped below
}


def ts(v):
    if not v:
        return None
    dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sqlite_path")
    ap.add_argument("--append", action="store_true", help="allow importing into non-empty tables")
    ap.add_argument("--only", help="comma-separated tables to import (default: all)")
    args = ap.parse_args()

    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("Set DATABASE_URL.")
    tables = args.only.split(",") if args.only else list(TABLES)

    # Make sure the schema exists by importing the app (it creates tables on start).
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    import app  # noqa: F401

    src = sqlite3.connect(args.sqlite_path)
    src.row_factory = sqlite3.Row
    existing = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    with psycopg.connect(url) as dst:
        for table in tables:
            if table not in existing:
                print(f"{table}: not in source, skipped")
                continue
            if not args.append and dst.execute(f"SELECT EXISTS (SELECT 1 FROM {table})").fetchone()[0]:
                sys.exit(f"{table} already has rows in Postgres; rerun with --append to add to them.")
            rows = src.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
            n = 0
            for r in rows:
                if table == "events":
                    all_day = bool(r["all_day"])
                    dst.execute(
                        "INSERT INTO events (title, all_day, start_ts, start_date) VALUES (%s, %s, %s, %s)",
                        (r["title"], all_day, None if all_day else ts(r["start_ts"]),
                         date.fromisoformat(r["start_ts"]) if all_day else None))
                else:
                    cols, ts_cols, date_cols, bool_cols = TABLES[table]
                    vals = []
                    for c in cols:
                        v = r[c] if c in r.keys() else None
                        if c in ts_cols:
                            v = ts(v)
                        elif c in date_cols:
                            v = date.fromisoformat(v) if v else None
                        elif c in bool_cols:
                            v = bool(v)
                        vals.append(v)
                    if table == "why_items" and vals[cols.index("created_ts")] is None:
                        vals[cols.index("created_ts")] = datetime.now(timezone.utc)
                    dst.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
                                vals)
                n += 1
            print(f"{table}: {n} rows")
        dst.commit()


if __name__ == "__main__":
    main()
