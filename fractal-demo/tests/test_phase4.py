import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from meta_engine.observer import determine_target
from meta_engine import saga_recovery


def _init_phase4_db(db_path: str) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE chunk_ec_state (
            chunk_id TEXT PRIMARY KEY,
            morph_state TEXT NOT NULL,
            morph_started_at TEXT,
            epoch INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE ec_shards (
            shard_id TEXT NOT NULL,
            chunk_id TEXT NOT NULL,
            epoch INTEGER NOT NULL,
            node_url TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()


@pytest.mark.phase4
def test_phase4_heat_target_thresholds() -> None:
    assert determine_target("REP_3", 39.9) == "RS_4_2"
    assert determine_target("RS_4_2", 14.9) == "RS_10_4"
    assert determine_target("RS_4_2", 71.0) == "REP_3"
    assert determine_target("RS_10_4", 80.0) == "REP_3"
    assert determine_target("REP_3", 70.0) is None


@pytest.mark.phase4
def test_phase4_recovery_resets_stuck_preparing(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    async def _run() -> None:
        db_path = str(tmp_path / "phase4_preparing.db")
        _init_phase4_db(db_path)

        started = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO chunk_ec_state (chunk_id, morph_state, morph_started_at, epoch) VALUES (?, ?, ?, ?)",
            ("chunk-prep", "PREPARING", started, 2),
        )
        conn.commit()
        conn.close()

        patched: list[tuple[str, dict]] = []

        async def fake_patch(metadata_url: str, chunk_id: str, payload: dict) -> None:  # noqa: ARG001
            patched.append((chunk_id, payload))

        monkeypatch.setattr(saga_recovery, "patch_ec_state", fake_patch)

        await saga_recovery.run_recovery(db_path, "http://metadata:8000")

        assert patched == [("chunk-prep", {"morph_state": "STABLE"})]

    asyncio.run(_run())


@pytest.mark.phase4
def test_phase4_recovery_replays_cleanup(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    async def _run() -> None:
        db_path = str(tmp_path / "phase4_cleanup.db")
        _init_phase4_db(db_path)

        started = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO chunk_ec_state (chunk_id, morph_state, morph_started_at, epoch) VALUES (?, ?, ?, ?)",
            ("chunk-clean", "CLEANUP", started, 3),
        )
        conn.execute(
            "INSERT INTO ec_shards (shard_id, chunk_id, epoch, node_url) VALUES (?, ?, ?, ?)",
            ("old-s1", "chunk-clean", 2, "http://edge-a:8080"),
        )
        conn.execute(
            "INSERT INTO ec_shards (shard_id, chunk_id, epoch, node_url) VALUES (?, ?, ?, ?)",
            ("old-s2", "chunk-clean", 2, "http://edge-b:8080"),
        )
        conn.commit()
        conn.close()

        patched: list[tuple[str, dict]] = []
        deleted_urls: list[str] = []

        async def fake_patch(metadata_url: str, chunk_id: str, payload: dict) -> None:  # noqa: ARG001
            patched.append((chunk_id, payload))

        class FakeAsyncClient:
            def __init__(self, timeout: float) -> None:  # noqa: ARG002
                return

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def delete(self, url: str, headers: dict | None = None):  # noqa: ARG002
                deleted_urls.append(url)

        monkeypatch.setattr(saga_recovery, "patch_ec_state", fake_patch)
        monkeypatch.setattr(saga_recovery.httpx, "AsyncClient", FakeAsyncClient)

        await saga_recovery.run_recovery(db_path, "http://metadata:8000")

        assert ("chunk-clean", {"morph_state": "STABLE"}) in patched
        assert len(deleted_urls) == 2
        assert any(url.endswith("/shard/old-s1") for url in deleted_urls)
        assert any(url.endswith("/shard/old-s2") for url in deleted_urls)

    asyncio.run(_run())
