from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

import httpx

from uploader.merkle import compute_merkle_root

DEFAULT_TIERS: tuple[str, ...] = ("720p", "1080p", "4K")
DEFAULT_EDGE_URLS: tuple[str, ...] = (
    "http://127.0.0.1:8081",
    "http://127.0.0.1:8082",
    "http://127.0.0.1:8083",
    "http://127.0.0.1:8084",
)


@dataclass(frozen=True)
class StoredShard:
    shard_id: str
    shard_index: int
    node_url: str
    shard_hash: str
    size_bytes: int


@dataclass
class StoredChunk:
    chunk_id: str
    quality_tier: str
    seq_num: int
    raw_size: int
    merkle_root: str
    is_init_segment: bool
    semantic_ref_id: str | None = None
    visual_phash: str | None = None
    audio_fp: str | None = None
    shards: list[StoredShard] = field(default_factory=list)


@dataclass
class ProvisionedVideo:
    video_id: str
    tiers: dict[str, list[StoredChunk]]
    dedup_checks: dict[str, dict[str, dict[str, Any]]]
    sample_shard: StoredShard


class FractalHttpClient:
    def __init__(
        self,
        metadata_url: str,
        dashboard_url: str,
        token: str,
        timeout_s: float = 5.0,
    ) -> None:
        self.metadata_url = metadata_url.rstrip("/")
        self.dashboard_url = dashboard_url.rstrip("/")
        self.token = token
        self._client = httpx.Client(timeout=timeout_s)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "FractalHttpClient":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def _auth_headers(self, headers: Mapping[str, str] | None = None) -> dict[str, str]:
        merged: dict[str, str] = {}
        if self.token:
            merged["X-Fractal-Token"] = self.token
        if headers:
            merged.update(headers)
        return merged

    def request(
        self,
        method: str,
        url: str,
        expected_status: Iterable[int] | None = None,
        retries: int = 0,
        retry_delay_s: float = 0.2,
        retry_statuses: Iterable[int] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        expected = set(expected_status or [])
        retryable_statuses = set(retry_statuses or [])

        headers = self._auth_headers(kwargs.pop("headers", None))

        for attempt in range(retries + 1):
            try:
                response = self._client.request(method=method, url=url, headers=headers, **kwargs)
            except httpx.HTTPError as exc:
                if attempt < retries:
                    time.sleep(retry_delay_s * (2**attempt))
                    continue
                raise RuntimeError(f"{method} {url} -> request_error; detail={exc}") from exc

            if expected and response.status_code not in expected:
                if response.status_code in retryable_statuses and attempt < retries:
                    time.sleep(retry_delay_s * (2**attempt))
                    continue

                body = response.text.strip()
                detail = body[:240] if body else "<empty response>"
                raise RuntimeError(
                    f"{method} {url} -> {response.status_code}; expected {sorted(expected)}; detail={detail}"
                )

            return response

        raise RuntimeError(f"{method} {url} -> retry_exhausted")

    def get_json(self, url: str, expected_status: Iterable[int] | None = None, **kwargs: Any) -> dict[str, Any]:
        response = self.request("GET", url, expected_status=expected_status, **kwargs)
        if not response.content:
            return {}
        return response.json()

    def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        expected_status: Iterable[int] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        response = self.request("POST", url, expected_status=expected_status, json=payload, **kwargs)
        if not response.content:
            return {}
        return response.json()

    def put_bytes(
        self,
        url: str,
        data: bytes,
        expected_status: Iterable[int] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        return self.request("PUT", url, expected_status=expected_status, content=data, **kwargs)


def parse_edge_urls(raw: str | None) -> list[str]:
    if not raw:
        return list(DEFAULT_EDGE_URLS)
    values = [v.strip().rstrip("/") for v in raw.split(",") if v.strip()]
    if not values:
        return list(DEFAULT_EDGE_URLS)
    return values


def default_video_id(prefix: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{prefix}-{stamp}"


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def chunk_id_for(video_id: str, tier: str, seq_num: int) -> str:
    return hashlib.sha256(f"{video_id}:{tier}:{seq_num}".encode("utf-8")).hexdigest()


def shard_id_for(chunk_id: str, epoch: int, shard_index: int) -> str:
    return hashlib.sha256(f"{chunk_id}:{epoch}:{shard_index}".encode("utf-8")).hexdigest()


def payload_for(tag: str, size_bytes: int) -> bytes:
    if size_bytes <= 0:
        raise ValueError("size_bytes must be > 0")
    seed = f"FRACTAL|{tag}|".encode("utf-8")
    repeated = seed * ((size_bytes // len(seed)) + 1)
    return repeated[:size_bytes]


def fingerprint_pair(video_id: str, tier: str, seq_num: int) -> tuple[str, str]:
    visual_seed = hashlib.sha256(f"{video_id}:{tier}:{seq_num}:visual".encode("utf-8")).hexdigest()
    audio_seed = hashlib.sha256(f"{video_id}:{tier}:{seq_num}:audio".encode("utf-8")).hexdigest()
    return visual_seed[:16], audio_seed[:64]


def health_urls(metadata_url: str, dashboard_url: str, edge_urls: Sequence[str]) -> list[str]:
    urls = [
        f"{metadata_url.rstrip('/')}/health",
        f"{dashboard_url.rstrip('/')}/state",
    ]
    urls.extend(f"{edge.rstrip('/')}/health" for edge in edge_urls)
    return urls


def wait_for_endpoints(
    client: FractalHttpClient,
    urls: Sequence[str],
    timeout_s: float,
    poll_interval_s: float = 0.75,
) -> None:
    deadline = time.monotonic() + timeout_s
    last_error: str = ""

    while time.monotonic() < deadline:
        all_ready = True
        for url in urls:
            try:
                response = client.request("GET", url)
                if response.status_code >= 400:
                    all_ready = False
                    last_error = f"{url} -> {response.status_code}"
                    break
            except Exception as exc:
                all_ready = False
                last_error = f"{url} -> {exc}"
                break

        if all_ready:
            return
        time.sleep(poll_interval_s)

    raise RuntimeError(f"Timed out waiting for endpoints after {timeout_s:.1f}s; last_error={last_error}")


def register_edge_aliases(client: FractalHttpClient, edge_urls: Sequence[str]) -> None:
    existing_nodes: set[str] = set()
    try:
        for node in list_nodes(client):
            raw = str(node.get("node_url", "")).strip()
            if raw:
                existing_nodes.add(raw.rstrip("/"))
    except RuntimeError:
        # Proceed with registration attempts if listing nodes is temporarily unavailable.
        existing_nodes = set()

    for node_url in edge_urls:
        normalized = node_url.rstrip("/")
        if normalized in existing_nodes:
            continue

        last_error: RuntimeError | None = None
        for attempt in range(10):
            try:
                client.post_json(
                    f"{client.metadata_url}/nodes/register",
                    {"node_url": normalized},
                    expected_status={201},
                )
                existing_nodes.add(normalized)
                last_error = None
                break
            except RuntimeError as exc:
                last_error = exc
                message = str(exc)
                if "POST" not in message or "nodes/register" not in message:
                    raise
                if " 401" in message or "unauthorized" in message:
                    raise
                if attempt == 9:
                    break
                time.sleep(0.2 * (attempt + 1))

        if last_error is not None:
            raise last_error


def list_nodes(client: FractalHttpClient) -> list[dict[str, Any]]:
    payload = client.get_json(
        f"{client.metadata_url}/nodes",
        expected_status={200},
    )
    return list(payload.get("nodes", []))


def publish_materialized_chunk(
    client: FractalHttpClient,
    video_id: str,
    tier: str,
    seq_num: int,
    payload: bytes,
    edge_urls: Sequence[str],
    round_robin_offset: int,
    duration_ms: int | None,
    is_init_segment: bool = False,
    visual_phash: str | None = None,
    audio_fp: str | None = None,
) -> tuple[StoredChunk, int]:
    if not edge_urls:
        raise RuntimeError("edge_urls is empty; cannot place shards")

    chunk_id = chunk_id_for(video_id, tier, seq_num)
    shard_hash = hashlib.sha256(payload).hexdigest()

    replica_count = min(3, len(edge_urls))
    shard_hashes: list[str] = []
    shard_entries: list[StoredShard] = []

    for shard_index in range(replica_count):
        node_url = edge_urls[(round_robin_offset + shard_index) % len(edge_urls)]
        shard_id = shard_id_for(chunk_id, 1, shard_index)

        client.put_bytes(
            f"{node_url}/shard/{shard_id}",
            payload,
            headers={"X-Shard-Hash": shard_hash},
            expected_status={201},
        )

        client.post_json(
            f"{client.metadata_url}/shard/register",
            {
                "shard_id": shard_id,
                "chunk_id": chunk_id,
                "epoch": 1,
                "shard_index": shard_index,
                "node_url": node_url,
                "shard_hash": shard_hash,
            },
            expected_status={201},
            retries=4,
            retry_delay_s=0.2,
            retry_statuses={500, 503},
        )

        shard_hashes.append(shard_hash)
        shard_entries.append(
            StoredShard(
                shard_id=shard_id,
                shard_index=shard_index,
                node_url=node_url,
                shard_hash=shard_hash,
                size_bytes=len(payload),
            )
        )

    merkle_root = compute_merkle_root(shard_hashes)

    client.post_json(
        f"{client.metadata_url}/chunk/register",
        {
            "chunk_id": chunk_id,
            "video_id": video_id,
            "seq_num": seq_num,
            "quality_tier": tier,
            "is_init_segment": is_init_segment,
            "duration_ms": duration_ms,
            "semantic_ref_id": None,
            "visual_phash": visual_phash,
            "audio_fp": audio_fp,
            "merkle_root": merkle_root,
            "raw_size": len(payload),
        },
        expected_status={201},
        retries=4,
        retry_delay_s=0.2,
        retry_statuses={500, 503},
    )

    next_offset = (round_robin_offset + replica_count) % len(edge_urls)

    return (
        StoredChunk(
            chunk_id=chunk_id,
            quality_tier=tier,
            seq_num=seq_num,
            raw_size=len(payload),
            merkle_root=merkle_root,
            is_init_segment=is_init_segment,
            semantic_ref_id=None,
            visual_phash=visual_phash,
            audio_fp=audio_fp,
            shards=shard_entries,
        ),
        next_offset,
    )


def publish_deduplicated_chunk(
    client: FractalHttpClient,
    video_id: str,
    tier: str,
    seq_num: int,
    semantic_ref_id: str,
    raw_size: int,
    visual_phash: str,
    audio_fp: str,
    duration_ms: int,
) -> StoredChunk:
    chunk_id = chunk_id_for(video_id, tier, seq_num)
    client.post_json(
        f"{client.metadata_url}/chunk/register",
        {
            "chunk_id": chunk_id,
            "video_id": video_id,
            "seq_num": seq_num,
            "quality_tier": tier,
            "is_init_segment": False,
            "duration_ms": duration_ms,
            "semantic_ref_id": semantic_ref_id,
            "visual_phash": visual_phash,
            "audio_fp": audio_fp,
            "merkle_root": "0" * 64,
            "raw_size": raw_size,
        },
        expected_status={201},
        retries=4,
        retry_delay_s=0.2,
        retry_statuses={500, 503},
    )

    return StoredChunk(
        chunk_id=chunk_id,
        quality_tier=tier,
        seq_num=seq_num,
        raw_size=raw_size,
        merkle_root="0" * 64,
        is_init_segment=False,
        semantic_ref_id=semantic_ref_id,
        visual_phash=visual_phash,
        audio_fp=audio_fp,
        shards=[],
    )


def dedup_check(
    client: FractalHttpClient,
    *,
    visual_phash: str,
    audio_fp: str,
    quality_tier: str,
    seq_num: int,
    uploaded_chunk_id: str,
    video_id: str,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "visual_phash": visual_phash,
        "audio_fp": audio_fp,
        "quality_tier": quality_tier,
        "seq_num": seq_num,
        "uploaded_chunk_id": uploaded_chunk_id,
        "video_id": video_id,
    }

    try:
        return client.post_json(
            f"{client.metadata_url}/dedup/check",
            payload,
            expected_status={200},
        )
    except RuntimeError as exc:
        message = str(exc)
        if (
            "validation_error" not in message
            or "extra_forbidden" not in message
            or (
                "uploaded_chunk_id" not in message
                and "video_id" not in message
            )
        ):
            raise

        fallback_payload = {
            "visual_phash": visual_phash,
            "audio_fp": audio_fp,
            "quality_tier": quality_tier,
            "seq_num": seq_num,
        }
        return client.post_json(
            f"{client.metadata_url}/dedup/check",
            fallback_payload,
            expected_status={200},
        )


def fetch_manifest(client: FractalHttpClient, video_id: str, quality_tier: str) -> dict[str, Any]:
    return client.get_json(
        f"{client.metadata_url}/manifest/{video_id}",
        params={"quality": quality_tier},
        expected_status={200},
    )


def verify_shard_roundtrip(client: FractalHttpClient, shard: StoredShard) -> dict[str, Any]:
    url = f"{shard.node_url}/shard/{shard.shard_id}"
    response = client.request("GET", url, expected_status={200})
    payload = response.content
    digest = hashlib.sha256(payload).hexdigest()

    etag_raw = response.headers.get("ETag", "")
    etag = etag_raw.strip('"')
    etag_hit = False
    if etag:
        conditional = client.request(
            "GET",
            url,
            expected_status={304},
            headers={"If-None-Match": f'"{etag}"'},
        )
        etag_hit = conditional.status_code == 304

    return {
        "bytes": len(payload),
        "computed_hash": digest,
        "expected_hash": shard.shard_hash,
        "hash_ok": digest == shard.shard_hash,
        "etag": etag,
        "etag_hit": etag_hit,
    }


def find_chunk(chunks: Sequence[StoredChunk], seq_num: int) -> StoredChunk:
    for chunk in chunks:
        if chunk.seq_num == seq_num:
            return chunk
    raise RuntimeError(f"Unable to find seq_num={seq_num} in chunk list")


def provision_demo_video(
    client: FractalHttpClient,
    video_id: str,
    edge_urls: Sequence[str],
    tiers: Sequence[str] = DEFAULT_TIERS,
    segment_duration_ms: int = 4000,
) -> ProvisionedVideo:
    if not tiers:
        raise RuntimeError("tiers must not be empty")

    rr_offset = 0
    tier_chunks: dict[str, list[StoredChunk]] = {}
    dedup_results: dict[str, dict[str, dict[str, Any]]] = {}
    sample_shard: StoredShard | None = None

    for tier in tiers:
        chunks: list[StoredChunk] = []

        init_payload = payload_for(f"{video_id}:{tier}:init", size_bytes=8 * 1024)
        init_chunk, rr_offset = publish_materialized_chunk(
            client=client,
            video_id=video_id,
            tier=tier,
            seq_num=-1,
            payload=init_payload,
            edge_urls=edge_urls,
            round_robin_offset=rr_offset,
            duration_ms=None,
            is_init_segment=True,
        )
        chunks.append(init_chunk)

        seg0_payload = payload_for(f"{video_id}:{tier}:seg0", size_bytes=64 * 1024)
        seg0_chunk, rr_offset = publish_materialized_chunk(
            client=client,
            video_id=video_id,
            tier=tier,
            seq_num=0,
            payload=seg0_payload,
            edge_urls=edge_urls,
            round_robin_offset=rr_offset,
            duration_ms=segment_duration_ms,
            is_init_segment=False,
        )
        chunks.append(seg0_chunk)

        visual_1, audio_1 = fingerprint_pair(video_id, tier, 1)
        seg1_payload = payload_for(f"{video_id}:{tier}:seg1", size_bytes=72 * 1024)
        seg1_chunk, rr_offset = publish_materialized_chunk(
            client=client,
            video_id=video_id,
            tier=tier,
            seq_num=1,
            payload=seg1_payload,
            edge_urls=edge_urls,
            round_robin_offset=rr_offset,
            duration_ms=segment_duration_ms,
            is_init_segment=False,
            visual_phash=visual_1,
            audio_fp=audio_1,
        )
        chunks.append(seg1_chunk)

        visual_novel, audio_novel = fingerprint_pair(video_id, tier, 2)
        novel_check = dedup_check(
            client,
            visual_phash=visual_novel,
            audio_fp=audio_novel,
            quality_tier=tier,
            seq_num=2,
            uploaded_chunk_id=chunk_id_for(video_id, tier, 2),
            video_id=video_id,
        )

        duplicate_check = dedup_check(
            client,
            visual_phash=visual_1,
            audio_fp=audio_1,
            quality_tier=tier,
            seq_num=1,
            uploaded_chunk_id=f"probe-{chunk_id_for(video_id, tier, 1)}",
            video_id=video_id,
        )
        if not duplicate_check.get("duplicate"):
            raise RuntimeError(f"Expected duplicate hit for tier={tier}, seq_num=1")

        seg2_chunk = publish_deduplicated_chunk(
            client=client,
            video_id=video_id,
            tier=tier,
            seq_num=2,
            semantic_ref_id=seg1_chunk.chunk_id,
            raw_size=seg1_chunk.raw_size,
            visual_phash=visual_1,
            audio_fp=audio_1,
            duration_ms=segment_duration_ms,
        )
        chunks.append(seg2_chunk)

        manifest = fetch_manifest(client, video_id, tier)
        if len(manifest.get("chunks", [])) < 3:
            raise RuntimeError(f"Unexpected manifest chunk count for tier={tier}")

        tier_chunks[tier] = chunks
        dedup_results[tier] = {
            "novel": novel_check,
            "duplicate": duplicate_check,
        }

        if sample_shard is None and seg0_chunk.shards:
            sample_shard = seg0_chunk.shards[0]

    if sample_shard is None:
        raise RuntimeError("No sample shard available after provisioning")

    return ProvisionedVideo(
        video_id=video_id,
        tiers=tier_chunks,
        dedup_checks=dedup_results,
        sample_shard=sample_shard,
    )


def fetch_dashboard_state(client: FractalHttpClient) -> dict[str, Any]:
    return client.get_json(
        f"{client.dashboard_url}/state",
        expected_status={200},
    )
