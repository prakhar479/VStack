import asyncio
import hashlib
import os
import time
from urllib.parse import urlparse

import aiohttp

from . import rs_codec
from .bandit import SlidingWindowBandit
from .integrity import compute_merkle_root
from .shard_cache import ShardCache
from .telemetry import TelemetryClient

TELEMETRY = TelemetryClient(component="client")

REQUIRED = {"REP_3": 1, "RS_4_2": 4, "RS_10_4": 10}
HEDGE = {"REP_3": 2, "RS_4_2": 5, "RS_10_4": 11}
FORMAT_PARAMS = {"RS_4_2": (4, 2), "RS_10_4": (10, 4)}

FETCH_TIMEOUT = aiohttp.ClientTimeout(total=2.0)
P2P_TIMEOUT = aiohttp.ClientTimeout(total=1.5)


class FetchError(Exception):
    def __init__(self, message: str, bad_node: str | None = None) -> None:
        super().__init__(message)
        self.bad_node = bad_node


class IntegrityError(FetchError):
    pass


def _auth_headers() -> dict[str, str]:
    token = os.getenv("FRACTAL_TOKEN", "")
    return {"X-Fractal-Token": token} if token else {}


def is_p2p_node(node_url: str) -> bool:
    parsed = urlparse(node_url)
    try:
        port = int(parsed.port or 0)
    except ValueError:
        return False
    return port < 8000 or port > 8999


async def fetch_chunk(
    chunk_manifest: dict,
    bandit: SlidingWindowBandit,
    shard_cache: ShardCache,
    session: aiohttp.ClientSession,
    exclude_nodes: set[str] | None = None,
) -> bytes:
    excluded = set(exclude_nodes or set())

    for _attempt in range(2):
        try:
            return await _fetch_chunk_once(chunk_manifest, bandit, shard_cache, session, excluded)
        except FetchError as exc:
            if exc.bad_node:
                excluded.add(exc.bad_node)
            if _attempt == 1:
                raise

    raise FetchError(f"Unable to fetch chunk {chunk_manifest.get('chunk_id', '')}")


async def _fetch_chunk_once(
    chunk_manifest: dict,
    bandit: SlidingWindowBandit,
    shard_cache: ShardCache,
    session: aiohttp.ClientSession,
    excluded: set[str],
) -> bytes:
    fmt = chunk_manifest["format"]
    k_req = REQUIRED[fmt]
    k_ask = HEDGE[fmt]

    shards = [s for s in chunk_manifest["shards"] if s["node_url"] not in excluded]
    if len(shards) < k_req:
        raise FetchError(f"Only {len(shards)} shard routes available, need {k_req}")

    ranked_urls = bandit.rank_nodes(list({s["node_url"] for s in shards}))

    top_shards: list[dict] = []
    seen_shards: set[str] = set()
    for url in ranked_urls:
        for spec in shards:
            if spec["node_url"] != url:
                continue
            shard_id = spec["shard_id"]
            if shard_id in seen_shards:
                continue
            top_shards.append(spec)
            seen_shards.add(shard_id)
            if len(top_shards) >= k_ask:
                break
        if len(top_shards) >= k_ask:
            break

    if len(top_shards) < k_req:
        for spec in shards:
            if spec["shard_id"] in seen_shards:
                continue
            top_shards.append(spec)
            seen_shards.add(spec["shard_id"])
            if len(top_shards) >= k_req:
                break

    if len(top_shards) < k_req:
        raise FetchError(f"Could not build enough hedged routes for chunk {chunk_manifest['chunk_id']}")

    async def fetch_one(spec: dict) -> tuple[int, bytes, str] | None:
        shard_id = spec["shard_id"]
        node_url = spec["node_url"]
        expected_hash = spec["shard_hash"]

        cached = await shard_cache.get(shard_id)

        headers = _auth_headers()
        if cached:
            headers["If-None-Match"] = f'"{cached[1]}"'

        timeout = P2P_TIMEOUT if is_p2p_node(node_url) else FETCH_TIMEOUT
        t0 = time.monotonic()
        try:
            async with session.get(
                f"{node_url}/shard/{shard_id}",
                headers=headers,
                timeout=timeout,
            ) as resp:
                latency_ms = (time.monotonic() - t0) * 1000

                if resp.status == 304:
                    if cached is None:
                        bandit.observe(node_url, latency_ms, success=False)
                        return None
                    bandit.observe(node_url, latency_ms, success=True)
                    TELEMETRY.post(
                        "fetch_latency",
                        node_url=node_url,
                        shard_id=shard_id,
                        latency_ms=latency_ms,
                        success=True,
                        etag_hit=True,
                    )
                    return spec["shard_index"], cached[0], node_url

                if resp.status != 200:
                    bandit.observe(node_url, latency_ms, success=False)
                    TELEMETRY.post(
                        "fetch_latency",
                        node_url=node_url,
                        shard_id=shard_id,
                        latency_ms=latency_ms,
                        success=False,
                        etag_hit=False,
                    )
                    return None

                data = await resp.read()
                latency_ms = (time.monotonic() - t0) * 1000

                computed = hashlib.sha256(data).hexdigest()
                if computed != expected_hash:
                    TELEMETRY.post(
                        "integrity_fail",
                        chunk_id=chunk_manifest["chunk_id"],
                        stage="shard_hash",
                        detail=f"node={node_url}",
                    )
                    bandit.observe(node_url, latency_ms, success=False)
                    return None

                await shard_cache.put(shard_id, data, computed)
                bandit.observe(node_url, latency_ms, success=True)
                TELEMETRY.post(
                    "fetch_latency",
                    node_url=node_url,
                    shard_id=shard_id,
                    latency_ms=latency_ms,
                    success=True,
                    etag_hit=False,
                )
                return spec["shard_index"], data, node_url
        except (asyncio.TimeoutError, aiohttp.ClientError):
            bandit.observe(node_url, 2000, success=False)
            TELEMETRY.post(
                "fetch_latency",
                node_url=node_url,
                shard_id=shard_id,
                latency_ms=2000,
                success=False,
                etag_hit=False,
            )
            return None

    tasks = [asyncio.create_task(fetch_one(spec)) for spec in top_shards]
    received: dict[int, tuple[bytes, str]] = {}
    target_collect = k_req if fmt == "REP_3" else min(k_req + 1, len(top_shards))

    try:
        for fut in asyncio.as_completed(tasks):
            result = await fut
            if result is None:
                continue
            idx, data, node_url = result
            if idx in received:
                continue
            received[idx] = (data, node_url)
            if len(received) >= target_collect:
                break
    finally:
        for task, spec in zip(tasks, top_shards):
            if not task.done():
                task.cancel()
                TELEMETRY.post(
                    "hedge_cancel",
                    shard_id=spec["shard_id"],
                    node_url=spec["node_url"],
                    reason="completed",
                )

    if len(received) < k_req:
        raise FetchError(f"Got {len(received)}/{k_req} shards for {chunk_manifest['chunk_id']}")

    received_bytes: dict[int, bytes] = {idx: pair[0] for idx, pair in received.items()}

    if fmt != "REP_3":
        k, m = FORMAT_PARAMS[fmt]
        data_indices = sorted(i for i in received_bytes if i < k)
        parity_indices = sorted(i for i in received_bytes if i >= k)

        if len(data_indices) == k and len(parity_indices) >= 1:
            data_shards = [received_bytes[i] for i in data_indices]
            recv_parity = [received_bytes[i] for i in parity_indices]
            ok, bad_idx = rs_codec.spot_validate(data_shards, recv_parity, k, m)
            if not ok and bad_idx is not None:
                bad_shard_index = parity_indices[bad_idx]
                bad_node = received[bad_shard_index][1]
                TELEMETRY.post(
                    "rs_verify_fail",
                    chunk_id=chunk_manifest["chunk_id"],
                    parity_index=bad_idx,
                    node_url=bad_node,
                )
                bandit.observe(bad_node, 2000, success=False)
                raise FetchError(f"RS parity mismatch at parity index {bad_idx}", bad_node=bad_node)

            TELEMETRY.post("rs_verify_ok", chunk_id=chunk_manifest["chunk_id"], format=fmt)

    if fmt == "REP_3":
        chunk_bytes = next(iter(received_bytes.values()))
    else:
        chunk_bytes = rs_codec.decode(received_bytes, fmt, int(chunk_manifest["raw_size"]))

    expected_by_index = {s["shard_index"]: s["shard_hash"] for s in chunk_manifest["shards"]}
    for idx, data in received_bytes.items():
        expected_by_index[idx] = hashlib.sha256(data).hexdigest()

    ordered_hashes = [expected_by_index[i] for i in sorted(expected_by_index.keys())]
    computed_root = compute_merkle_root(ordered_hashes)
    if computed_root != chunk_manifest["merkle_root"]:
        TELEMETRY.post(
            "integrity_fail",
            chunk_id=chunk_manifest["chunk_id"],
            stage="merkle",
            detail="merkle_root_mismatch",
        )
        raise IntegrityError("Merkle root mismatch")

    return chunk_bytes
