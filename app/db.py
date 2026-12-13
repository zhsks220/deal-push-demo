"""DB 연결과 마이그레이션 적용."""
import os
from pathlib import Path

import psycopg

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"


def connect(autocommit: bool = True) -> psycopg.Connection:
    dsn = os.environ.get("DATABASE_URL", "postgresql://dev:dev@localhost:5432/dealdemo")
    return psycopg.connect(dsn, autocommit=autocommit)


def migrate(conn: psycopg.Connection) -> None:
    for path in sorted(MIGRATIONS.glob("*.sql")):
        conn.execute(path.read_text(encoding="utf-8"))
