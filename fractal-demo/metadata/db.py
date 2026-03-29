import sqlite3
import threading
from pathlib import Path

from fastapi import Request

try:
    import sqlite_vec
except ImportError:  # pragma: no cover - import guard is runtime dependent
    sqlite_vec = None  # type: ignore[assignment]


SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS fractal_chunks (
        chunk_id         TEXT PRIMARY KEY,
        video_id         TEXT NOT NULL,
        seq_num          INTEGER NOT NULL,
        quality_tier     TEXT NOT NULL,
        is_init_segment  INTEGER NOT NULL DEFAULT 0,
        duration_ms      INTEGER,
        semantic_ref_id  TEXT,
        visual_phash     TEXT,
        audio_fp         TEXT,
        merkle_root      TEXT NOT NULL,
        raw_size         INTEGER NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_chunks_video ON fractal_chunks(video_id, quality_tier, seq_num)",
    """
    CREATE TABLE IF NOT EXISTS chunk_ec_state (
        chunk_id         TEXT PRIMARY KEY,
        epoch            INTEGER NOT NULL DEFAULT 1,
        format           TEXT NOT NULL DEFAULT 'REP_3',
        heat_score       REAL NOT NULL DEFAULT 100.0,
        morph_state      TEXT NOT NULL DEFAULT 'STABLE',
        morph_started_at TIMESTAMP,
        dwell_until      TIMESTAMP,
        FOREIGN KEY (chunk_id) REFERENCES fractal_chunks(chunk_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ec_shards (
        shard_id         TEXT PRIMARY KEY,
        chunk_id         TEXT NOT NULL,
        epoch            INTEGER NOT NULL,
        shard_index      INTEGER NOT NULL,
        node_url         TEXT NOT NULL,
        shard_hash       TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_shards_chunk ON ec_shards(chunk_id, epoch)",
    """
    CREATE TABLE IF NOT EXISTS chunk_access_log (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        chunk_id         TEXT NOT NULL,
        accessed_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        client_ip        TEXT,
        FOREIGN KEY (chunk_id) REFERENCES fractal_chunks(chunk_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_access_chunk_time ON chunk_access_log(chunk_id, accessed_at)",
    """
    CREATE TABLE IF NOT EXISTS edge_nodes (
        node_url         TEXT PRIMARY KEY,
        shard_count      INTEGER NOT NULL DEFAULT 0,
        last_seen        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS active_peers (
        peer_id          TEXT PRIMARY KEY,
        listen_addr      TEXT NOT NULL,
        last_heartbeat   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS peer_videos (
        peer_id          TEXT NOT NULL,
        video_id         TEXT NOT NULL,
        PRIMARY KEY (peer_id, video_id),
        FOREIGN KEY (peer_id) REFERENCES active_peers(peer_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS chunk_vector_map (
        vec_rowid        INTEGER PRIMARY KEY,
        chunk_id         TEXT NOT NULL UNIQUE,
        FOREIGN KEY (chunk_id) REFERENCES fractal_chunks(chunk_id)
    )
    """,
]

VECTOR_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_vectors USING vec0(
    embedding bit[320]
)
"""

# Keep backward compatibility for existing DB volumes created by older demos.
COLUMN_MIGRATIONS: dict[str, dict[str, str]] = {
    "fractal_chunks": {
        "is_init_segment": "INTEGER NOT NULL DEFAULT 0",
        "duration_ms": "INTEGER",
        "semantic_ref_id": "TEXT",
        "visual_phash": "TEXT",
        "audio_fp": "TEXT",
    },
    "edge_nodes": {
        "last_seen": "TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
    },
}

_db_lock = threading.RLock()
_connections: dict[str, sqlite3.Connection] = {}


def _column_names(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(row["name"]) for row in rows}


def _run_column_migrations(conn: sqlite3.Connection) -> None:
    for table_name, columns in COLUMN_MIGRATIONS.items():
        existing = _column_names(conn, table_name)
        if not existing:
            continue

        for column_name, ddl in columns.items():
            if column_name in existing:
                continue
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {ddl}")


def initialize_db(db_path: str) -> sqlite3.Connection:
    resolved = str(Path(db_path).resolve())
    with _db_lock:
        if resolved in _connections:
            return _connections[resolved]

        Path(resolved).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(resolved, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")

        if sqlite_vec is None:
            raise RuntimeError(
                "sqlite-vec is required but not installed. "
                "Install dependencies from metadata/requirements.txt"
            )

        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)

        for stmt in SCHEMA_STATEMENTS:
            conn.execute(stmt)

        _run_column_migrations(conn)
        conn.execute(VECTOR_SCHEMA)
        conn.commit()

        _connections[resolved] = conn
        return conn


def close_db(db_path: str) -> None:
    resolved = str(Path(db_path).resolve())
    with _db_lock:
        conn = _connections.pop(resolved, None)
        if conn is not None:
            conn.close()


def db_lock() -> threading.RLock:
    return _db_lock


def get_db(request: Request) -> sqlite3.Connection:
    return request.app.state.db
