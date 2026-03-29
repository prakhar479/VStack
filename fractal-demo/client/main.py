import argparse
import asyncio
import copy
import os
import time
import uuid
from typing import Any

import aiohttp
import httpx

from .bandit import SlidingWindowBandit
from .fetcher import FetchError, fetch_chunk
from .p2p_server import P2PServer, pick_free_port
from .reorder_buffer import ReorderBuffer
from .shard_cache import ShardCache
from .telemetry import TelemetryClient
from .tier_switcher import TierSwitcher

TELEMETRY = TelemetryClient(component="client")


def _auth_headers() -> dict[str, str]:
    token = os.getenv("FRACTAL_TOKEN", "")
    return {"X-Fractal-Token": token} if token else {}


def _merge_peer_routes(chunk_manifest: dict[str, Any], peer_addrs: list[str]) -> dict[str, Any]:
    merged = copy.deepcopy(chunk_manifest)
    if not peer_addrs:
        return merged

    extended = list(merged.get("shards", []))
    for shard in merged.get("shards", []):
        for peer_addr in peer_addrs:
            extended.append(
                {
                    "shard_id": shard["shard_id"],
                    "shard_index": shard["shard_index"],
                    "node_url": peer_addr,
                    "shard_hash": shard["shard_hash"],
                }
            )
    merged["shards"] = extended
    return merged


async def heartbeat_loop(metadata_url: str, client_id: str, listen_addr: str, video_id: str) -> None:
    while True:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                await client.post(
                    f"{metadata_url}/peers/register",
                    headers=_auth_headers(),
                    json={
                        "peer_id": client_id,
                        "listen_addr": listen_addr,
                        "video_ids": [video_id],
                    },
                )
        except Exception:
            pass
        await asyncio.sleep(5)


async def _prefetch_chunk(
    chunk_manifest: dict,
    bandit: SlidingWindowBandit,
    shard_cache: ShardCache,
    session: aiohttp.ClientSession,
) -> None:
    try:
        await fetch_chunk(chunk_manifest, bandit, shard_cache, session)
    except Exception:
        return


async def run_client(video_id: str, metadata_url: str) -> None:
    client_id = str(uuid.uuid4())[:8]
    shard_cache = ShardCache()
    bandit = SlidingWindowBandit()
    tier_switcher = TierSwitcher(initial_tier="1080p")
    reorder_buf = ReorderBuffer()
    init_fetched: set[str] = set()

    async with httpx.AsyncClient(timeout=5.0) as http:
        manifests: dict[str, dict[str, Any]] = {}
        for tier in ["720p", "1080p", "4K"]:
            resp = await http.get(
                f"{metadata_url}/manifest/{video_id}",
                params={"quality": tier},
                headers=_auth_headers(),
            )
            resp.raise_for_status()
            manifests[tier] = resp.json()

        peers_resp = await http.get(
            f"{metadata_url}/peers/{video_id}",
            headers=_auth_headers(),
        )
        peers_resp.raise_for_status()
        peer_addrs = [p["listen_addr"] for p in peers_resp.json().get("peers", [])]

    for peer_addr in peer_addrs:
        bandit.seed_node(peer_addr)

    p2p = P2PServer(shard_cache, pick_free_port())
    await p2p.start()
    heartbeat_task = asyncio.create_task(heartbeat_loop(metadata_url, client_id, p2p.listen_addr, video_id))

    current_tier = "1080p"
    seq_num = 0

    async with aiohttp.ClientSession() as session:
        try:
            while seq_num < len(manifests[current_tier]["chunks"]):
                if current_tier not in init_fetched:
                    init_manifest = _merge_peer_routes(manifests[current_tier]["init_segment"], peer_addrs)
                    await fetch_chunk(init_manifest, bandit, shard_cache, session)
                    init_fetched.add(current_tier)

                chunk_manifest = manifests[current_tier]["chunks"][seq_num]
                resolved_manifest = _merge_peer_routes(chunk_manifest, peer_addrs)

                t0 = time.monotonic()
                try:
                    chunk_bytes = await fetch_chunk(resolved_manifest, bandit, shard_cache, session)
                except FetchError as exc:
                    TELEMETRY.post(
                        "fetch_error",
                        client_id=client_id,
                        chunk_id=chunk_manifest["chunk_id"],
                        seq_num=seq_num,
                        detail=str(exc),
                    )
                    seq_num += 1
                    continue
                elapsed = time.monotonic() - t0

                reorder_buf.push(seq_num, chunk_bytes, chunk_manifest)

                for _ready_bytes, ready_manifest in reorder_buf.drain():
                    TELEMETRY.post(
                        "chunk_played",
                        client_id=client_id,
                        chunk_id=ready_manifest["chunk_id"],
                        seq_num=ready_manifest["seq_num"],
                        quality_tier=current_tier,
                        duration_ms=ready_manifest.get("duration_ms"),
                    )

                new_tier = tier_switcher.update(
                    int(chunk_manifest["raw_size"]),
                    elapsed,
                    seq_num,
                    client_id,
                )
                if new_tier:
                    current_tier = new_tier

                for ahead in [1, 2]:
                    next_seq = seq_num + ahead
                    if next_seq < len(manifests[current_tier]["chunks"]):
                        prefetch_manifest = _merge_peer_routes(
                            manifests[current_tier]["chunks"][next_seq],
                            peer_addrs,
                        )
                        asyncio.create_task(
                            _prefetch_chunk(prefetch_manifest, bandit, shard_cache, session)
                        )

                seq_num += 1
        finally:
            heartbeat_task.cancel()
            await p2p.stop()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FRACTAL client")
    parser.add_argument("video_id", type=str)
    parser.add_argument("--metadata-url", default=os.getenv("METADATA_URL", "http://localhost:8000"))
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    asyncio.run(run_client(args.video_id, args.metadata_url))


if __name__ == "__main__":
    main()
