"""Guards against models.py drifting from migrations/*.sql. `python test_schema.py`"""

import re
from pathlib import Path

from app.models import Base

SQL = "\n".join(
    p.read_text(encoding="utf-8")
    for p in sorted(Path(__file__).with_name("migrations").glob("*.sql"))
)


def sql_tables():
    out = {}
    for name, body in re.findall(r"CREATE TABLE (\w+) \((.*?)\n\);", SQL, re.S):
        cols = set()
        for line in body.strip().splitlines():
            line = line.strip()
            if not line or line.startswith("--") or line.upper().startswith(("PRIMARY", "FOREIGN", "UNIQUE", "CONSTRAINT")):
                continue
            cols.add(line.split()[0])
        out[name] = cols
    for table, col in re.findall(r"ALTER TABLE (\w+) ADD COLUMN(?: IF NOT EXISTS)? (\w+)", SQL):
        out[table].add(col)
    return out


def test_schema_matches():
    sql = sql_tables()
    orm = {t.name: {c.name for c in t.columns} for t in Base.metadata.tables.values()}
    assert sql.keys() == orm.keys(), f"tables differ: {sql.keys() ^ orm.keys()}"
    for table, cols in sql.items():
        assert cols == orm[table], f"{table} columns differ: {cols ^ orm[table]}"

    sql_enums = dict(re.findall(r"CREATE TYPE (\w+) AS ENUM \((.*?)\);", SQL))
    for col in (c for t in Base.metadata.tables.values() for c in t.columns):
        name = getattr(col.type, "name", None)
        if name in sql_enums:
            expected = set(re.findall(r"'(\w+)'", sql_enums[name]))
            assert set(col.type.enums) == expected, f"{name} labels differ"


if __name__ == "__main__":
    test_schema_matches()
    print("schema check ok")
