import re
import logging
import decimal
import datetime
import psycopg2
import psycopg2.pool
import psycopg2.extras
from contextlib import contextmanager
from app.config import get_settings

logger = logging.getLogger(__name__)

_BLOCKED_KEYWORDS = ["drop", "delete", "update", "insert", "alter", "truncate", "grant", "revoke"]


def _serialize(obj):
    if isinstance(obj, decimal.Decimal):
        return float(obj)
    if isinstance(obj, (datetime.date, datetime.datetime)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: _serialize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_serialize(i) for i in obj]
    return obj


class Database:
    def __init__(self):
        self._pool = None
        self._schema_cache = None
        self._fk_cache = None
        self._date_range_cache = None

    def connect(self):
        settings = get_settings()
        self._pool = psycopg2.pool.ThreadedConnectionPool(
            minconn=2, maxconn=10, dsn=settings.database_url,
        )
        logger.info("Database connected")

    def close(self):
        if self._pool:
            self._pool.closeall()

    @contextmanager
    def _conn(self):
        if not self._pool:
            raise RuntimeError("Database not connected. Call connect() first.")
        conn = self._pool.getconn()
        try:
            yield conn
        finally:
            self._pool.putconn(conn)

    def query(self, sql: str, params: tuple = None) -> list[dict]:
        with self._conn() as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                return [dict(row) for row in cur.fetchall()]

    def safe_query(self, sql: str) -> dict:
        """Execute a read-only SQL query with write-blocking and timeout."""
        normalized = sql.strip().lower()
        if not normalized.startswith("select") and not normalized.startswith("with"):
            return {"rows": [], "row_count": 0, "error": "Only SELECT queries are allowed."}

        for kw in _BLOCKED_KEYWORDS:
            if re.search(rf"\b{kw}\b", sql, re.IGNORECASE):
                return {"rows": [], "row_count": 0, "error": f'Blocked: "{kw}" statements are not allowed.'}

        with self._conn() as conn:
            try:
                conn.set_session(readonly=True, autocommit=False)
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute("SET statement_timeout = 5000")
                    cur.execute(sql)
                    rows = [_serialize(dict(row)) for row in cur.fetchall()]
                    conn.rollback()
                    return {"rows": rows, "row_count": len(rows)}
            except Exception as e:
                conn.rollback()
                return {"rows": [], "row_count": 0, "error": str(e)}
            finally:
                conn.set_session(readonly=False, autocommit=True)

    def get_schema(self) -> list[dict]:
        if self._schema_cache:
            return self._schema_cache

        tables_raw = self.query(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name"
        )

        tables = []
        for row in tables_raw:
            name = row["table_name"]
            columns = self.query(
                "SELECT column_name, data_type, is_nullable, column_default "
                "FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position",
                (name,),
            )
            count = self.query(f'SELECT COUNT(*)::int AS count FROM "{name}"')
            sample = self.query(f'SELECT * FROM "{name}" LIMIT 3')

            tables.append({
                "table_name": name,
                "columns": columns,
                "row_count": count[0]["count"],
                "sample_values": _serialize(sample),
            })

        self._schema_cache = tables
        return tables

    def get_foreign_keys(self) -> list[dict]:
        if self._fk_cache:
            return self._fk_cache

        self._fk_cache = self.query(
            "SELECT tc.table_name AS source_table, kcu.column_name AS source_column, "
            "ccu.table_name AS target_table, ccu.column_name AS target_column "
            "FROM information_schema.table_constraints tc "
            "JOIN information_schema.key_column_usage kcu ON tc.constraint_name = kcu.constraint_name "
            "JOIN information_schema.constraint_column_usage ccu ON ccu.constraint_name = tc.constraint_name "
            "WHERE tc.constraint_type = 'FOREIGN KEY' ORDER BY tc.table_name"
        )
        return self._fk_cache

    def get_date_range(self) -> dict:
        """Return actual min/max order_date so the LLM always knows the data
        window. Without this, users asking "revenue since 1970" get SQL that
        trivially matches all rows and an answer falsely framed as covering
        that period."""
        if self._date_range_cache is not None:
            return self._date_range_cache
        try:
            row = self.query(
                "SELECT MIN(order_date) AS min_d, MAX(order_date) AS max_d, COUNT(*)::int AS n FROM orders"
            )[0]
            self._date_range_cache = {
                "min": row["min_d"].isoformat() if row["min_d"] else None,
                "max": row["max_d"].isoformat() if row["max_d"] else None,
                "count": row["n"],
            }
        except Exception:
            self._date_range_cache = {"min": None, "max": None, "count": 0}
        return self._date_range_cache

    def get_schema_context(self, compact: bool = False) -> str:
        """Build schema description for LLM context. Compact mode for token-limited models."""
        tables = self.get_schema()
        fks = self.get_foreign_keys()
        dr = self.get_date_range()
        date_line = (
            f"Orders span {dr['min']} to {dr['max']} ({dr['count']} total)."
            if dr["min"] else ""
        )

        if compact:
            parts = ["## Schema\n"]
            if date_line:
                parts.append(date_line + "\n")
            for t in tables:
                cols = ", ".join(f"{c['column_name']}({c['data_type']})" for c in t["columns"])
                parts.append(f"{t['table_name']}[{t['row_count']}]: {cols}")
            parts.append("\nRelationships:")
            for fk in fks:
                parts.append(f"  {fk['source_table']}.{fk['source_column']} -> {fk['target_table']}.{fk['target_column']}")
            return "\n".join(parts)

        parts = ["## Northwind Database Schema\n"]
        if date_line:
            parts.append(date_line + "\n")
        for t in tables:
            parts.append(f"### {t['table_name']} ({t['row_count']} rows)")
            for c in t["columns"]:
                nullable = "" if c["is_nullable"] == "YES" else " NOT NULL"
                parts.append(f"  - {c['column_name']}: {c['data_type']}{nullable}")
            parts.append("")

        parts.append("### Relationships")
        for fk in fks:
            parts.append(f"  {fk['source_table']}.{fk['source_column']} -> {fk['target_table']}.{fk['target_column']}")

        return "\n".join(parts)


db = Database()
