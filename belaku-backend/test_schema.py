"""Guards against models.py drifting from migrations/*.sql. `python test_schema.py`"""

import re
from pathlib import Path

from sqlalchemy import DateTime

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
    # labels bolted on by a later migration count too
    for name, label in re.findall(r"ALTER TYPE (\w+) ADD VALUE(?: IF NOT EXISTS)? '(\w+)'", SQL):
        sql_enums[name] += f", '{label}'"
    for col in (c for t in Base.metadata.tables.values() for c in t.columns):
        name = getattr(col.type, "name", None)
        if name in sql_enums:
            expected = set(re.findall(r"'(\w+)'", sql_enums[name]))
            assert set(col.type.enums) == expected, f"{name} labels differ"


def test_every_timestamp_is_timezone_aware():
    """A naive timestamp column silently reinterprets whatever instant it is handed —
    appointments.slot_time especially, where being 5:30 out means a missed visit."""
    for table, body in re.findall(r"CREATE TABLE (\w+) \((.*?)\n\);", SQL, re.S):
        for line in body.strip().splitlines():
            assert not re.search(r"\btimestamp\b(?!tz)", line), f"{table}: {line.strip()!r} is not timestamptz"

    for t in Base.metadata.tables.values():
        for c in t.columns:
            if isinstance(c.type, DateTime):
                assert c.type.timezone, f"{t.name}.{c.name}: DateTime needs timezone=True"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
