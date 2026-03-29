import asyncio
import hashlib

import pytest

from client import fetcher
from client.fetcher import IntegrityError, fetch_chunk
from client.integrity import compute_merkle_root
from client.shard_cache import ShardCache
from client.tier_switcher import TierSwitcher


class _DummyBandit:
    def rank_nodes(self, node_urls: list[str]) -> list[str]:
        return sorted(node_urls)

    def observe(self, node_url: str, latency_ms: float, success: bool) -> None:  # noqa: ARG002
        return


class _FakeResponse:
    def __init__(self, status: int, payload: bytes) -> None:
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def read(self) -> bytes:
        return self._payload


class _FakeSession:
    def __init__(self, routes: dict[str, tuple[int, bytes]]) -> None:
        self._routes = routes

    def get(self, url: str, headers=None, timeout=None):  # noqa: ANN001, ARG002
        status, payload = self._routes[url]
        return _FakeResponse(status, payload)


def _build_rs42_manifest() -> tuple[dict, dict[str, tuple[int, bytes]]]:
    shard_payloads = {i: f"shard-{i}".encode() * 64 for i in range(5)}
    shard_hashes = {i: hashlib.sha256(b).hexdigest() for i, b in shard_payloads.items()}

    shards = [
        {
            "shard_id": f"s{i}",
            "shard_index": i,
            "node_url": f"http://edge-{i}:8080",
            "shard_hash": shard_hashes[i],
        }
        for i in range(5)
    ]

    ordered_hashes = [shard_hashes[i] for i in sorted(shard_hashes)]
    manifest = {
        "chunk_id": "chunk-rs42",
        "format": "RS_4_2",
        "raw_size": 128,
        "merkle_root": compute_merkle_root(ordered_hashes),
        "shards": shards,
    }

    routes = {
        f"{spec['node_url']}/shard/{spec['shard_id']}": (200, shard_payloads[spec["shard_index"]])
        for spec in shards
    }
    return manifest, routes


@pytest.mark.phase3
def test_phase3_hedge_table_constants() -> None:
    assert fetcher.REQUIRED == {"REP_3": 1, "RS_4_2": 4, "RS_10_4": 10}
    assert fetcher.HEDGE == {"REP_3": 2, "RS_4_2": 5, "RS_10_4": 11}


@pytest.mark.phase3
def test_phase3_tier_switch_thresholds() -> None:
    switcher = TierSwitcher(initial_tier="1080p")

    # Strong throughput should promote to 4K.
    promoted = switcher.update(raw_size_bytes=5_000_000, fetch_s=1.0, seq_num=1, client_id="c1")
    assert promoted == "4K"

    # Throughput drop should eventually demote back to 1080p (EWMA smoothing applies).
    demoted_mid = None
    for i in range(2, 20):
        demoted_mid = switcher.update(raw_size_bytes=150_000, fetch_s=3.0, seq_num=i, client_id="c1")
        if demoted_mid == "1080p":
            break
    assert demoted_mid == "1080p"

    # Sustained weak throughput eventually demotes to 720p.
    demoted_low = None
    for i in range(20, 50):
        demoted_low = switcher.update(raw_size_bytes=80_000, fetch_s=3.0, seq_num=i, client_id="c1")
        if demoted_low == "720p":
            break
    assert demoted_low == "720p"


@pytest.mark.phase3
def test_phase3_rs_spot_validation_runs_when_parity_present(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        manifest, routes = _build_rs42_manifest()
        session = _FakeSession(routes)

        spot_calls = {"count": 0}

        def fake_spot_validate(data_shards, received_parity, k, m):  # noqa: ANN001, ARG001
            spot_calls["count"] += 1
            return True, None

        monkeypatch.setattr(fetcher.rs_codec, "spot_validate", fake_spot_validate)
        monkeypatch.setattr(fetcher.rs_codec, "decode", lambda shard_map, fmt, raw_size: b"decoded")

        data = await fetch_chunk(manifest, _DummyBandit(), ShardCache(), session)
        assert data == b"decoded"
        assert spot_calls["count"] == 1

    asyncio.run(_run())


@pytest.mark.phase3
def test_phase3_merkle_mismatch_raises_integrity_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        manifest, routes = _build_rs42_manifest()
        manifest["merkle_root"] = "0" * 64

        session = _FakeSession(routes)
        monkeypatch.setattr(fetcher.rs_codec, "spot_validate", lambda data_shards, received_parity, k, m: (True, None))
        monkeypatch.setattr(fetcher.rs_codec, "decode", lambda shard_map, fmt, raw_size: b"decoded")

        with pytest.raises(IntegrityError):
            await fetch_chunk(manifest, _DummyBandit(), ShardCache(), session)

    asyncio.run(_run())
