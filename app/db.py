"""SQLite 数据访问层。MVP 使用单文件数据库，便于私有化部署。"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable

from .config import (
    AUTO_SEED_FROM_SQLITE,
    DATABASE_URL,
    DB_PATH,
    SOURCES as SOURCE_CONFIG,
)

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    category TEXT DEFAULT 'celebrity',
    aliases TEXT DEFAULT '[]',
    market_scope TEXT DEFAULT 'domestic',
    status TEXT DEFAULT 'active',
    overall_level TEXT DEFAULT 'blue',
    overall_level_score INTEGER,
    red_flag TEXT,
    tainted INTEGER DEFAULT 0,
    tainted_basis TEXT,
    cleared INTEGER DEFAULT 0,
    eval_status TEXT DEFAULT 'effective',
    evidence_at TEXT,
    recovery_eligible_at TEXT,
    rule_version TEXT,
    event_count INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_collected_at TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT,
    occurred_at TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    source_count INTEGER DEFAULT 0,
    main_doc_id INTEGER,
    level TEXT,
    level_score INTEGER,
    red_flag TEXT,
    level_basis TEXT DEFAULT '[]',
    tainted INTEGER DEFAULT 0,
    tainted_basis TEXT,
    tainted_revoked_at TEXT,
    cleared INTEGER DEFAULT 0,
    cleared_basis TEXT DEFAULT '[]',
    eval_status TEXT DEFAULT 'effective',
    evidence_at TEXT,
    recovery_eligible_at TEXT,
    decay_type TEXT,
    prior_level TEXT,
    observation_until TEXT,
    rollback_until TEXT,
    rule_version TEXT,
    score_breakdown TEXT DEFAULT '{}',
    matched_rules TEXT DEFAULT '[]',
    facts TEXT DEFAULT '{}',
    ai_status TEXT DEFAULT 'pending',
    basis_due_at TEXT,
    unrelated_flag INTEGER DEFAULT 0,
    archived_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(entity_id, fingerprint)
);

CREATE INDEX IF NOT EXISTS idx_event_entity ON events(entity_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_event_level ON events(level, eval_status);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    url TEXT,
    source TEXT,
    source_type TEXT DEFAULT 'web',
    authority INTEGER DEFAULT 40,
    published_at TEXT,
    fetched_at TEXT NOT NULL,
    snippet TEXT,
    content TEXT,
    is_primary INTEGER DEFAULT 0,
    UNIQUE(entity_id, url, title)
);

CREATE INDEX IF NOT EXISTS idx_doc_event ON documents(event_id);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    category TEXT DEFAULT 'topic'
);

CREATE TABLE IF NOT EXISTS event_tags (
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (event_id, tag_id)
);

CREATE TABLE IF NOT EXISTS level_basis (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER REFERENCES events(id) ON DELETE CASCADE,
    entity_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
    basis_type TEXT NOT NULL,
    title TEXT NOT NULL,
    source TEXT,
    url TEXT,
    published_at TEXT,
    verified INTEGER DEFAULT 0,
    retrieved_at TEXT,
    link_dead INTEGER DEFAULT 0,
    created_by TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_basis_event ON level_basis(event_id);

CREATE TABLE IF NOT EXISTS level_change_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER,
    entity_id INTEGER,
    from_level TEXT,
    to_level TEXT,
    from_score INTEGER,
    to_score INTEGER,
    action TEXT,
    red_flag TEXT,
    reason TEXT,
    basis_ids TEXT DEFAULT '[]',
    rule_version TEXT,
    ai_task_id INTEGER,
    operator TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER,
    event_id INTEGER,
    capability TEXT,
    status TEXT,
    provider TEXT,
    model TEXT,
    request_meta TEXT,
    response_json TEXT,
    error TEXT,
    latency_ms INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS platform_status (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    status TEXT DEFAULT 'UNVERIFIED',
    method TEXT DEFAULT 'link_only',
    url TEXT,
    evidence_url TEXT,
    note TEXT,
    result_count INTEGER DEFAULT 0,
    matched_count INTEGER DEFAULT 0,
    samples TEXT,
    verified_by TEXT,
    verified_at TEXT,
    expires_at TEXT,
    UNIQUE(entity_id, platform)
);

CREATE TABLE IF NOT EXISTS hot_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id TEXT NOT NULL,
    source TEXT NOT NULL,
    board TEXT,
    rank INTEGER,
    title TEXT NOT NULL,
    url TEXT,
    hot_score TEXT,
    raw_json TEXT,
    fetched_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_hot_scan ON hot_items(scan_id);
CREATE INDEX IF NOT EXISTS idx_hot_source_scan ON hot_items(source, scan_id, rank);

CREATE TABLE IF NOT EXISTS collection_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER,
    mode TEXT,
    status TEXT DEFAULT 'running',
    stats TEXT DEFAULT '{}',
    error TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER,
    event_id INTEGER,
    field TEXT,
    old_value TEXT,
    new_value TEXT,
    reason TEXT,
    operator TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entity_level_override (
    entity_id INTEGER PRIMARY KEY REFERENCES entities(id) ON DELETE CASCADE,
    level TEXT NOT NULL,
    reason TEXT,
    operator TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS batch_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT DEFAULT 'collect',
    payload TEXT DEFAULT '{}',
    status TEXT DEFAULT 'running',
    total INTEGER DEFAULT 0,
    done INTEGER DEFAULT 0,
    results TEXT DEFAULT '[]',
    error TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS hot_scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id TEXT NOT NULL,
    source_key TEXT,
    trigger TEXT DEFAULT 'manual',
    status TEXT DEFAULT 'running',
    item_count INTEGER DEFAULT 0,
    error_count INTEGER DEFAULT 0,
    stats TEXT DEFAULT '{}',
    errors TEXT DEFAULT '[]',
    error TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS hot_source_config (
    source_key TEXT PRIMARY KEY,
    enabled INTEGER DEFAULT 1,
    interval_minutes INTEGER DEFAULT 60,
    last_fetch_at TEXT,
    last_status TEXT,
    last_item_count INTEGER DEFAULT 0,
    last_error TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS hot_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id TEXT,
    source TEXT,
    source_key TEXT,
    title TEXT NOT NULL,
    url TEXT,
    hot_score TEXT,
    rank INTEGER,
    entity_name TEXT NOT NULL,
    category TEXT DEFAULT 'celebrity',
    level TEXT,
    matched_terms TEXT DEFAULT '[]',
    entity_id INTEGER,
    event_id INTEGER,
    status TEXT DEFAULT 'pending',
    event_count INTEGER DEFAULT 0,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_hot_alert_status ON hot_alerts(status, id);
CREATE INDEX IF NOT EXISTS idx_hot_alert_entity ON hot_alerts(entity_name, title);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT
);
"""

IS_POSTGRES = DATABASE_URL.lower().startswith(("postgres://", "postgresql://"))

_ID_TABLES = {
    "entities", "events", "documents", "tags", "level_basis", "level_change_log",
    "ai_tasks", "platform_status", "hot_items", "collection_runs", "corrections",
    "batch_jobs", "hot_scans", "hot_alerts",
}

_TABLE_ORDER = [
    "entities", "events", "documents", "tags", "event_tags", "level_basis",
    "level_change_log", "ai_tasks", "platform_status", "hot_items",
    "collection_runs", "corrections", "entity_level_override", "batch_jobs",
    "hot_scans", "hot_source_config", "hot_alerts", "app_settings",
]

_PRAGMA_TABLE_RE = re.compile(r"^PRAGMA\s+table_info\(([A-Za-z_][\w]*)\)$", re.I)
_INSERT_TABLE_RE = re.compile(r"^INSERT\s+(?:OR\s+IGNORE\s+)?INTO\s+([A-Za-z_][\w]*)", re.I)


def _postgres_schema() -> str:
    """把 SQLite 建表语句转换为 PostgreSQL 兼容 DDL。"""
    schema = SCHEMA.replace("PRAGMA journal_mode=WAL;", "")
    return re.sub(
        r"INTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT",
        "INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY",
        schema,
        flags=re.I,
    )


PG_SCHEMA = _postgres_schema()

def _split_sql(script: str) -> list[str]:
    return [part.strip() for part in script.split(";") if part.strip()]


def _translate_sql(sql: str) -> tuple[str, str | None, bool]:
    """把应用层的 SQLite 风格 SQL 转成 psycopg 可执行的 SQL。

    返回 (SQL, PRAGMA 表名或 None, 是否需要读取 RETURNING id)。
    """
    text = sql.strip().rstrip(";").strip()
    match = _PRAGMA_TABLE_RE.match(text)
    if match:
        return (
            "SELECT column_name AS name FROM information_schema.columns "
            "WHERE table_name = %s AND table_schema = current_schema()",
            match.group(1),
            False,
        )
    ignore = bool(re.match(r"^INSERT\s+OR\s+IGNORE\b", text, re.I))
    text = re.sub(r"^INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", text, flags=re.I)
    # 应用层只使用 ? 占位符；其余百分号按字面量转义。
    text = "%s".join(part.replace("%", "%%") for part in text.split("?"))
    table_match = _INSERT_TABLE_RE.match(text)
    table = table_match.group(1).lower() if table_match else ""
    returning = table in _ID_TABLES and "RETURNING" not in text.upper()
    if ignore:
        text += " ON CONFLICT DO NOTHING"
    if returning:
        text += " RETURNING id"
    return text, None, returning


class _PGCursor:
    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor
        self._lastrowid: int | None = None

    @property
    def lastrowid(self) -> int | None:
        return self._lastrowid

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    def fetchone(self) -> Any:
        return self._cursor.fetchone()

    def fetchall(self) -> list[Any]:
        return self._cursor.fetchall()

    def fetchmany(self, size: int | None = None) -> list[Any]:
        return self._cursor.fetchmany(size) if size else self._cursor.fetchmany()

    def __iter__(self):
        return iter(self._cursor)


class _PGConnection:
    """对 psycopg 连接做一层 sqlite3 风格适配。"""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    @property
    def raw(self) -> Any:
        return self._raw

    def execute(self, sql: str, params: Any = ()) -> _PGCursor:
        text, pragma_table, returning = _translate_sql(sql)
        cursor = self._raw.cursor()
        if pragma_table:
            cursor.execute(text, (pragma_table,))
        elif isinstance(params, dict):
            cursor.execute(text, params)
        else:
            cursor.execute(text, tuple(params or ()))
        wrapped = _PGCursor(cursor)
        if returning:
            row = cursor.fetchone()
            if row:
                wrapped._lastrowid = int(row["id"])
        return wrapped

    def executescript(self, script: str) -> None:
        for statement in _split_sql(script):
            self.execute(statement)

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        self._raw.close()


def import_sqlite_to_pg(pg_conn: _PGConnection, sqlite_path: Any, *, clear: bool = False) -> dict[str, int]:
    """把 SQLite 快照导入 PostgreSQL。用于首次启动自动播种或手动迁移。"""
    source = sqlite3.connect(str(sqlite_path))
    source.row_factory = sqlite3.Row
    raw = pg_conn.raw
    counts: dict[str, int] = {}
    try:
        if clear:
            with raw.cursor() as cursor:
                cursor.execute(f"TRUNCATE {', '.join(_TABLE_ORDER)} RESTART IDENTITY CASCADE")
        for table in _TABLE_ORDER:
            try:
                rows = source.execute(f"SELECT * FROM {table}").fetchall()
            except sqlite3.Error:
                continue
            if not rows:
                continue
            columns = list(rows[0].keys())
            statement = (
                f"INSERT INTO {table} ({', '.join(columns)}) "
                f"VALUES ({', '.join(['%s'] * len(columns))})"
            )
            with raw.cursor() as cursor:
                cursor.executemany(statement, [tuple(row) for row in rows])
            counts[table] = len(rows)
        for table in _ID_TABLES:
            with raw.cursor() as cursor:
                cursor.execute(
                    "SELECT setval(pg_get_serial_sequence(%s, 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {table}), 1), "
                    f"(SELECT MAX(id) FROM {table}) IS NOT NULL)",
                    (table,),
                )
    finally:
        source.close()
    return counts


def _seed_from_sqlite(conn: _PGConnection) -> None:
    try:
        row = conn.execute("SELECT COUNT(*) AS c FROM entities").fetchone()
    except Exception:
        return
    if row and int(row["c"] or 0) > 0:
        return
    if not DB_PATH.exists():
        return
    import_sqlite_to_pg(conn, DB_PATH)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def today_iso() -> str:
    return datetime.now().date().isoformat()


_PG_POOL: Any = None


def _pg_pool() -> Any:
    """复用 PostgreSQL 连接，避免每个请求都重新建连（Neon 上尤其昂贵）。"""
    global _PG_POOL
    if _PG_POOL is None:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        url = DATABASE_URL.replace("postgres://", "postgresql://", 1)
        _PG_POOL = ConnectionPool(
            conninfo=url,
            min_size=0,
            max_size=4,
            timeout=8,
            max_idle=240,
            kwargs={"row_factory": dict_row, "connect_timeout": 5},
            open=True,
        )
    return _PG_POOL


def get_conn() -> Any:
    if IS_POSTGRES:
        import psycopg
        from psycopg.rows import dict_row

        url = DATABASE_URL.replace("postgres://", "postgresql://", 1)
        return _PGConnection(psycopg.connect(url, row_factory=dict_row, connect_timeout=5))
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def db() -> Iterable[Any]:
    if IS_POSTGRES:
        with _pg_pool().connection() as raw:
            conn = _PGConnection(raw)
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        if IS_POSTGRES:
            exists = conn.execute(
                "SELECT to_regclass('public.entities') AS t"
            ).fetchone()["t"]
            if not exists:
                conn.executescript(PG_SCHEMA)
            else:
                # 已初始化的库不再重复执行整套 DDL，避免每次冷启动几十次跨区往返。
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_hot_source_scan "
                    "ON hot_items(source, scan_id, rank)"
                )
        else:
            conn.executescript(SCHEMA)
        _migrate(conn)
        if IS_POSTGRES and AUTO_SEED_FROM_SQLITE:
            _seed_from_sqlite(conn)


def _migrate(conn: Any) -> None:
    """轻量迁移：兼容已存在的运行库。"""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(platform_status)")}
    additions = {
        "result_count": "INTEGER DEFAULT 0",
        "matched_count": "INTEGER DEFAULT 0",
        "samples": "TEXT",
    }
    for name, ddl in additions.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE platform_status ADD COLUMN {name} {ddl}")

    table_additions = {
        "hot_source_config": {
            "interval_minutes": "INTEGER DEFAULT 60",
            "last_fetch_at": "TEXT",
            "last_status": "TEXT",
            "last_item_count": "INTEGER DEFAULT 0",
            "last_error": "TEXT",
        },
        "hot_scans": {
            "source_key": "TEXT",
            "trigger": "TEXT DEFAULT 'manual'",
        },
        "events": {
            "archived_at": "TEXT",
            "unrelated_flag": "INTEGER DEFAULT 0",
        },
    }
    for table, table_columns in table_additions.items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in table_columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
                if table == "hot_source_config" and name == "interval_minutes":
                    for key, meta in SOURCE_CONFIG.items():
                        if meta.get("tier") == "hot" and meta.get("default_interval"):
                            conn.execute(
                                "UPDATE hot_source_config SET interval_minutes=? WHERE source_key=?",
                                (int(meta["default_interval"]), key),
                            )


def j(value: Any, default: Any = None) -> str:
    return json.dumps(value if value is not None else default, ensure_ascii=False)


def pj(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def decode_json_fields(row: dict[str, Any], fields: Iterable[str]) -> dict[str, Any]:
    for field in fields:
        if field in row:
            row[field] = pj(row[field], [] if field.endswith("s") or field in {
                "level_basis", "cleared_basis", "matched_rules", "facts", "score_breakdown", "aliases"
            } else None)
    return row


def log_change(
    conn: sqlite3.Connection,
    *,
    entity_id: int | None,
    event_id: int | None,
    from_level: str | None,
    to_level: str | None,
    from_score: int | None,
    to_score: int | None,
    action: str,
    red_flag: str | None = None,
    reason: str = "",
    rule_version: str = "",
    operator: str = "system",
) -> None:
    conn.execute(
        """INSERT INTO level_change_log
        (event_id, entity_id, from_level, to_level, from_score, to_score, action, red_flag,
         reason, rule_version, operator, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (event_id, entity_id, from_level, to_level, from_score, to_score, action,
         red_flag, reason, rule_version, operator, now_iso()),
    )


def log_ai_task(
    conn: sqlite3.Connection,
    *,
    entity_id: int | None,
    event_id: int | None,
    capability: str,
    status: str,
    provider: str,
    model: str,
    request_meta: Any,
    response_json: Any,
    error: str = "",
    latency_ms: int = 0,
) -> int:
    if status == "pending_agent" and event_id is not None:
        existing = conn.execute(
            """SELECT id FROM ai_tasks
            WHERE event_id=? AND capability=? AND status='pending_agent'
            ORDER BY id DESC LIMIT 1""",
            (event_id, capability),
        ).fetchone()
        if existing:
            conn.execute(
                """UPDATE ai_tasks SET request_meta=?, provider=?, model=?, error=?
                WHERE id=?""",
                (j(request_meta), provider, model, error, existing["id"]),
            )
            return int(existing["id"])
    cur = conn.execute(
        """INSERT INTO ai_tasks
        (entity_id, event_id, capability, status, provider, model, request_meta,
         response_json, error, latency_ms, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (entity_id, event_id, capability, status, provider, model, j(request_meta),
         j(response_json), error, latency_ms, now_iso()),
    )
    return int(cur.lastrowid)
