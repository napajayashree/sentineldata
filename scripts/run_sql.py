"""Run the Athena queries in sql/ against the local result tables with DuckDB.

The queries use only syntax both engines share, so the same files work in the Athena workgroup.

    python scripts/run_sql.py
"""

from pathlib import Path

import duckdb
import pandas as pd

con = duckdb.connect()
for table in ("daily_revenue", "zone_demand"):
    con.execute(f"CREATE VIEW {table} AS SELECT * FROM read_parquet('dashboard/snapshot/{table}.parquet')")

lines = ["# Query results", "", "Produced by `python scripts/run_sql.py` from the tables the local replay built.", ""]
for path in sorted(Path("sql").glob("*.sql")):
    text = path.read_text()
    frame = con.execute(text).df()
    for column in frame.select_dtypes("number"):
        if (frame[column].dropna() % 1 == 0).all():
            frame[column] = frame[column].astype("Int64")
    title = " ".join(line.removeprefix("-- ") for line in text.splitlines() if line.startswith("--"))
    lines += [
        f"## {path.name}",
        "",
        title,
        "",
        "| " + " | ".join(frame.columns) + " |",
        "|" + " --- |" * len(frame.columns),
    ]
    lines += [
        "| " + " | ".join("" if pd.isna(v) else str(v) for v in row) + " |" for row in frame.itertuples(index=False)
    ]
    lines.append("")
Path("docs/results/analytics.md").write_text("\n".join(lines))
print("\n".join(lines))
