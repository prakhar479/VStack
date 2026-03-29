import sqlite3
from typing import Any

import pytest

from metadata import db as metadata_db
from tools.fractal_common import dedup_check


class _NoopSqliteVec:
    @staticmethod
    def load(conn: sqlite3.Connection) -> None:
        del conn


@pytest.fixture
def patched_metadata_db(monkeypatch):
    monkeypatch.setattr(metadata_db, "sqlite_vec", _NoopSqliteVec())
    monkeypatch.setattr(
        metadata_db,
        "VECTOR_SCHEMA",
        "CREATE TABLE IF NOT EXISTS chunk_vectors (embedding BLOB)",
    )
    return metadata_db


def test_initialize_db_migrates_legacy_edge_nodes_last_seen(tmp_path, patched_metadata_db) -> None:
    db_path = tmp_path / "legacy-edge-nodes.db"

    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE edge_nodes (
            node_url TEXT PRIMARY KEY,
            shard_count INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.commit()
    conn.close()

    migrated = patched_metadata_db.initialize_db(str(db_path))
    columns = {row["name"] for row in migrated.execute("PRAGMA table_info(edge_nodes)").fetchall()}

    assert "last_seen" in columns

    migrated.execute(
        """
        INSERT INTO edge_nodes (node_url, shard_count, last_seen)
        VALUES (?, 0, CURRENT_TIMESTAMP)
        ON CONFLICT(node_url) DO UPDATE SET last_seen = CURRENT_TIMESTAMP
        """,
        ("http://127.0.0.1:8081",),
    )
    migrated.commit()

    patched_metadata_db.close_db(str(db_path))


def test_dedup_check_retries_without_optional_fields() -> None:
    class FakeClient:
        metadata_url = "http://metadata.test"

        def __init__(self) -> None:
            self.calls: list[dict[str, str | int]] = []

        def post_json(self, url: str, payload: dict[str, str | int], expected_status=None):
            del expected_status
            assert url.endswith("/dedup/check")
            self.calls.append(payload)
            if len(self.calls) == 1:
                raise RuntimeError(
                    "POST http://metadata.test/dedup/check -> 422; "
                    "detail={\"error\":\"validation_error\",\"detail\":\"extra_forbidden uploaded_chunk_id\"}"
                )
            return {"duplicate": False, "matched_chunk_id": None}

    client = FakeClient()

    response = dedup_check(
        client=client,  # type: ignore[arg-type]
        visual_phash="0123456789abcdef",
        audio_fp="ab" * 32,
        quality_tier="1080p",
        seq_num=1,
        uploaded_chunk_id="chunk-123",
        video_id="video-123",
    )

    assert response["duplicate"] is False
    assert len(client.calls) == 2
    assert "uploaded_chunk_id" in client.calls[0]
    assert "video_id" in client.calls[0]
    assert "uploaded_chunk_id" not in client.calls[1]
    assert "video_id" not in client.calls[1]
