import argparse
import hashlib
import os
import time
from pathlib import Path
from typing import Any

import httpx

from .abr_encoder import ABREncoder
from .fingerprint import build_embedding, compute_audio_fp, compute_visual_phash
from .merkle import compute_merkle_root
from .telemetry import TelemetryClient

TELEMETRY = TelemetryClient(component="uploader")


class UploadError(RuntimeError):
    pass


def _auth_headers() -> dict[str, str]:
    token = os.getenv("FRACTAL_TOKEN", "")
    return {"X-Fractal-Token": token} if token else {}


def _http_get_json(url: str, timeout: float = 3.0) -> dict[str, Any]:
    resp = httpx.get(url, headers=_auth_headers(), timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _http_post_json(url: str, payload: dict[str, Any], timeout: float = 3.0) -> dict[str, Any]:
    resp = httpx.post(url, json=payload, headers=_auth_headers(), timeout=timeout)
    if resp.status_code == 409:
        try:
            body = resp.json()
        except ValueError:
            body = {}

        conflict_error: str | None = None
        if isinstance(body, dict):
            if isinstance(body.get("error"), str):
                conflict_error = body["error"]
            else:
                detail = body.get("detail")
                if isinstance(detail, dict) and isinstance(detail.get("error"), str):
                    conflict_error = detail["error"]

        if conflict_error in {"shard_exists", "chunk_exists"}:
            # Registration endpoints are effectively idempotent for repeated demo runs.
            return body if isinstance(body, dict) else {}

    resp.raise_for_status()
    if resp.content:
        return resp.json()
    return {}


def _http_put_shard(url: str, data: bytes, shard_hash: str, timeout: float = 5.0) -> httpx.Response:
    headers = _auth_headers()
    headers["X-Shard-Hash"] = shard_hash
    return httpx.put(url, content=data, headers=headers, timeout=timeout)


def _is_legacy_dedup_validation_error(exc: httpx.HTTPStatusError) -> bool:
    if exc.response.status_code != 422:
        return False

    try:
        payload = exc.response.json()
    except ValueError:
        return False

    details = payload.get("detail")
    if not isinstance(details, list):
        return False

    for detail in details:
        if not isinstance(detail, dict) or detail.get("type") != "extra_forbidden":
            continue
        loc = detail.get("loc")
        if not isinstance(loc, list) or not loc:
            continue
        if str(loc[-1]) in {"uploaded_chunk_id", "video_id"}:
            return True

    return False


def _reachable_node_urls(node_urls: list[str], timeout: float = 1.5) -> list[str]:
    # Preserve source order while removing duplicates.
    ordered: list[str] = []
    for node_url in node_urls:
        normalized = node_url.rstrip("/")
        if normalized and normalized not in ordered:
            ordered.append(normalized)

    reachable: list[str] = []
    for node_url in ordered:
        try:
            resp = httpx.get(
                f"{node_url}/health",
                headers=_auth_headers(),
                timeout=timeout,
            )
            if 200 <= resp.status_code < 400:
                reachable.append(node_url)
        except Exception:
            continue

    # If none are probe-reachable, keep original behavior for compatibility.
    return reachable or ordered


def upload_video(source_path: str, video_id: str, metadata_url: str) -> None:
    output_dir = Path(f"/tmp/fractal_encode/{video_id}")
    tier_outputs = ABREncoder.encode(source_path, output_dir, video_id)

    nodes_resp = _http_get_json(f"{metadata_url}/nodes")
    node_urls = [n["node_url"] for n in nodes_resp.get("nodes", [])]
    if not node_urls:
        raise UploadError("No edge nodes registered in metadata service")
    node_urls = _reachable_node_urls(node_urls)
    if not node_urls:
        raise UploadError("No reachable edge nodes available from uploader runtime")

    rr_idx = 0
    for tier_name in ["720p", "1080p", "4K"]:
        out = tier_outputs[tier_name]

        upload_chunk(
            chunk_path=out.init_path,
            video_id=video_id,
            seq_num=-1,
            quality_tier=tier_name,
            is_init=True,
            duration_ms=None,
            node_urls=node_urls,
            rr_idx=rr_idx,
            metadata_url=metadata_url,
        )
        rr_idx = (rr_idx + 3) % max(len(node_urls), 1)

        for seg_info in out.segments:
            upload_chunk(
                chunk_path=seg_info.path,
                video_id=video_id,
                seq_num=seg_info.seq_num,
                quality_tier=tier_name,
                is_init=False,
                duration_ms=seg_info.duration_ms,
                node_urls=node_urls,
                rr_idx=rr_idx,
                metadata_url=metadata_url,
            )
            rr_idx = (rr_idx + 3) % max(len(node_urls), 1)


def upload_chunk(
    chunk_path: Path,
    video_id: str,
    seq_num: int,
    quality_tier: str,
    is_init: bool,
    duration_ms: int | None,
    node_urls: list[str],
    rr_idx: int,
    metadata_url: str,
) -> None:
    chunk_bytes = chunk_path.read_bytes()
    chunk_id = hashlib.sha256(f"{video_id}:{quality_tier}:{seq_num}".encode()).hexdigest()
    epoch = 1

    visual_phash: int | None = None
    audio_fp_bytes: bytes | None = None

    if not is_init:
        visual_phash = compute_visual_phash(chunk_path)
        audio_fp_bytes = compute_audio_fp(chunk_path)
        _ = build_embedding(visual_phash, audio_fp_bytes)

        dedup_payload = {
            "visual_phash": format(visual_phash, "016x"),
            "audio_fp": audio_fp_bytes.hex(),
            "quality_tier": quality_tier,
            "seq_num": seq_num,
            "uploaded_chunk_id": chunk_id,
            "video_id": video_id,
        }

        try:
            dedup = _http_post_json(
                f"{metadata_url}/dedup/check",
                dedup_payload,
            )
        except httpx.HTTPStatusError as exc:
            if not _is_legacy_dedup_validation_error(exc):
                raise

            dedup_payload.pop("uploaded_chunk_id", None)
            dedup_payload.pop("video_id", None)
            dedup = _http_post_json(
                f"{metadata_url}/dedup/check",
                dedup_payload,
            )

        if dedup.get("duplicate"):
            _http_post_json(
                f"{metadata_url}/chunk/register",
                {
                    "chunk_id": chunk_id,
                    "video_id": video_id,
                    "seq_num": seq_num,
                    "quality_tier": quality_tier,
                    "is_init_segment": False,
                    "duration_ms": duration_ms,
                    "semantic_ref_id": dedup.get("matched_chunk_id"),
                    "visual_phash": format(visual_phash, "016x"),
                    "audio_fp": audio_fp_bytes.hex(),
                    "merkle_root": "0" * 64,
                    "raw_size": len(chunk_bytes),
                },
            )
            TELEMETRY.post(
                "chunk_uploaded",
                chunk_id=chunk_id,
                video_id=video_id,
                seq_num=seq_num,
                quality_tier=quality_tier,
                deduplicated=True,
            )
            return

    selected_count = min(3, len(node_urls))
    selected = [node_urls[(rr_idx + i) % len(node_urls)] for i in range(selected_count)]

    shard_hashes: list[str] = []
    shard_hash_val = hashlib.sha256(chunk_bytes).hexdigest()

    for i, node_url in enumerate(selected):
        shard_id = hashlib.sha256(f"{chunk_id}:{epoch}:{i}".encode()).hexdigest()

        delay = 1
        for attempt in range(1, 4):
            try:
                resp = _http_put_shard(
                    f"{node_url}/shard/{shard_id}",
                    data=chunk_bytes,
                    shard_hash=shard_hash_val,
                )
                if resp.status_code == 201:
                    break
                TELEMETRY.post(
                    "shard_put_retry",
                    chunk_id=chunk_id,
                    shard_id=shard_id,
                    node_url=node_url,
                    attempt=attempt,
                    status_code=resp.status_code,
                )
            except httpx.HTTPError:
                TELEMETRY.post(
                    "shard_put_retry",
                    chunk_id=chunk_id,
                    shard_id=shard_id,
                    node_url=node_url,
                    attempt=attempt,
                    status_code=0,
                )
            time.sleep(delay)
            delay *= 2
        else:
            raise UploadError(f"Shard upload failed after retries: shard_index={i} chunk_id={chunk_id}")

        _http_post_json(
            f"{metadata_url}/shard/register",
            {
                "shard_id": shard_id,
                "chunk_id": chunk_id,
                "epoch": epoch,
                "shard_index": i,
                "node_url": node_url,
                "shard_hash": shard_hash_val,
            },
        )
        shard_hashes.append(shard_hash_val)

    merkle_root = compute_merkle_root(shard_hashes)

    _http_post_json(
        f"{metadata_url}/chunk/register",
        {
            "chunk_id": chunk_id,
            "video_id": video_id,
            "seq_num": seq_num,
            "quality_tier": quality_tier,
            "is_init_segment": is_init,
            "duration_ms": duration_ms,
            "semantic_ref_id": None,
            "visual_phash": format(visual_phash, "016x") if visual_phash is not None else None,
            "audio_fp": audio_fp_bytes.hex() if audio_fp_bytes is not None else None,
            "merkle_root": merkle_root,
            "raw_size": len(chunk_bytes),
        },
    )

    TELEMETRY.post(
        "chunk_uploaded",
        chunk_id=chunk_id,
        video_id=video_id,
        seq_num=seq_num,
        quality_tier=quality_tier,
        duration_ms=duration_ms,
        deduplicated=False,
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FRACTAL uploader")
    parser.add_argument("video_file", type=str)
    parser.add_argument("video_id", type=str)
    parser.add_argument("--metadata-url", default=os.getenv("METADATA_URL", "http://localhost:8000"))
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    upload_video(args.video_file, args.video_id, args.metadata_url)


if __name__ == "__main__":
    main()
