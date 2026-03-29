import asyncio

import pytest
from fastapi.testclient import TestClient

import dashboard.main as dashboard_main
from dashboard.collector import SystemCollector


@pytest.mark.phase7
def test_phase7_ingest_and_state_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    collector = SystemCollector()
    monkeypatch.setattr(dashboard_main, "collector", collector)

    with TestClient(dashboard_main.app) as client:
        ev1 = {
            "event": "chunk_registered",
            "chunk_id": "chunk-1",
            "video_id": "video-1",
            "ts": "2026-03-29T00:00:00Z",
        }
        ev2 = {
            "event": "dedup_match",
            "uploaded_chunk_id": "u1",
            "matched_chunk_id": "chunk-1",
            "video_id": "video-2",
            "ts": "2026-03-29T00:00:01Z",
        }

        assert client.post("/events/ingest", json=ev1).status_code == 202
        assert client.post("/events/ingest", json=ev2).status_code == 202

        state_resp = client.get("/state")
        assert state_resp.status_code == 200
        state = state_resp.json()

        assert state["stats"]["total_chunks_registered"] == 1
        assert state["stats"]["dedup_hits"] == 1
        assert "chunk-1" in state["chunks"]


@pytest.mark.phase7
def test_phase7_subscriber_queue_consistency(monkeypatch: pytest.MonkeyPatch) -> None:
    collector = SystemCollector()
    monkeypatch.setattr(dashboard_main, "collector", collector)

    async def _run() -> None:
        queue = await collector.subscribe()
        event = {
            "event": "tier_switch",
            "client_id": "c1",
            "from_tier": "1080p",
            "to_tier": "4K",
            "ts": "2026-03-29T00:00:02Z",
        }
        collector.ingest(event)

        observed = await asyncio.wait_for(queue.get(), timeout=1.0)
        await collector.unsubscribe(queue)

        assert observed == event

    asyncio.run(_run())
