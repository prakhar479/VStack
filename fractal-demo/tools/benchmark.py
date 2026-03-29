from __future__ import annotations

import argparse
import contextlib
import concurrent.futures
import hashlib
import json
import math
import os
import random
import sys
import time
from pathlib import Path
from typing import Any, Callable

from api import run_client
from manager import ComposeCommandError, ManagerError, SystemManager
from tools.fractal_common import (
    DEFAULT_EDGE_URLS,
    DEFAULT_TIERS,
    FractalHttpClient,
    dedup_check,
    default_video_id,
    fetch_dashboard_state,
    fingerprint_pair,
    find_chunk,
    health_urls,
    parse_edge_urls,
    payload_for,
    provision_demo_video,
    register_edge_aliases,
    utc_timestamp,
    wait_for_endpoints,
)


PROFILE_PRESETS: dict[str, dict[str, int]] = {
    "quick": {
        "workers": 4,
        "manifest_fanout": 4,
        "mixed_seconds": 8,
    },
    "balanced": {
        "workers": 8,
        "manifest_fanout": 8,
        "mixed_seconds": 18,
    },
    "stress": {
        "workers": 20,
        "manifest_fanout": 24,
        "mixed_seconds": 45,
    },
}


StoredShardTuple = tuple[str, str, str, int]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FRACTAL benchmark and evaluation workflow")
    parser.add_argument("--metadata-url", default="http://127.0.0.1:8000")
    parser.add_argument("--dashboard-url", default="http://127.0.0.1:9000")
    parser.add_argument("--edge-urls", default=",".join(DEFAULT_EDGE_URLS))
    parser.add_argument("--video-id", default="")
    parser.add_argument("--token", default=os.getenv("FRACTAL_TOKEN", "change-me"))

    parser.add_argument(
        "--start-stack",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Start docker compose stack before benchmarking",
    )
    parser.add_argument("--build", action="store_true", help="Build images when starting compose")
    parser.add_argument(
        "--teardown",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Stop compose stack at the end (only if started by this script)",
    )
    parser.add_argument("--stack-timeout", type=float, default=120.0)
    parser.add_argument("--wait-timeout", type=float, default=60.0)

    parser.add_argument("--iterations", type=int, default=40)
    parser.add_argument("--payload-bytes", type=int, default=128 * 1024)
    parser.add_argument(
        "--profile",
        choices=tuple(PROFILE_PRESETS.keys()),
        default="balanced",
        help="Benchmark intensity profile for concurrency and mixed-workload defaults",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=0,
        help="Concurrent worker count (0 uses profile default)",
    )
    parser.add_argument(
        "--manifest-fanout",
        type=int,
        default=0,
        help="Manifest requests per iteration burst (0 uses profile default)",
    )
    parser.add_argument(
        "--mixed-seconds",
        type=int,
        default=-1,
        help="Duration for mixed stress workload (negative uses profile default, 0 disables)",
    )
    parser.add_argument(
        "--dedup-duplicate-ratio",
        type=float,
        default=0.75,
        help="Share of dedup requests expected to be duplicates (0.0-1.0)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=1337,
        help="Random seed for deterministic stress mix generation",
    )
    parser.add_argument(
        "--include-client",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Include end-to-end client playback timing",
    )
    parser.add_argument("--output", default="benchmark-results.json", help="JSON output path")
    parser.add_argument(
        "--report-markdown",
        default="",
        help="Optional markdown report output path",
    )
    return parser.parse_args()


def _percentile(sorted_values: list[float], p: float) -> float:
    if not sorted_values:
        return 0.0
    index = max(0, min(len(sorted_values) - 1, math.ceil(p * len(sorted_values)) - 1))
    return sorted_values[index]


def _latency_summary(samples_ms: list[float]) -> dict[str, Any]:
    if not samples_ms:
        return {
            "count": 0,
            "min_ms": 0.0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "mean_ms": 0.0,
            "max_ms": 0.0,
        }

    ordered = sorted(samples_ms)
    return {
        "count": len(ordered),
        "min_ms": round(ordered[0], 3),
        "p50_ms": round(_percentile(ordered, 0.50), 3),
        "p95_ms": round(_percentile(ordered, 0.95), 3),
        "mean_ms": round(sum(ordered) / len(ordered), 3),
        "max_ms": round(ordered[-1], 3),
    }


def _augment_summary(
    samples_ms: list[float],
    elapsed_s: float,
    *,
    errors: int = 0,
    bytes_total: int = 0,
    throughput_on_success_bytes: bool = True,
    first_error: str | None = None,
) -> dict[str, Any]:
    summary = _latency_summary(samples_ms)
    total_requests = summary["count"] + max(0, errors)
    summary["errors"] = max(0, errors)
    summary["error_rate_pct"] = round((errors / total_requests) * 100, 3) if total_requests else 0.0
    summary["success_rate_pct"] = round((summary["count"] / total_requests) * 100, 3) if total_requests else 0.0
    summary["rps"] = round(summary["count"] / elapsed_s, 3) if elapsed_s > 0 else 0.0
    if bytes_total:
        summary["bytes_total"] = bytes_total
        throughput_bytes = bytes_total if throughput_on_success_bytes else 0
        summary["throughput_mib_s"] = (
            round((throughput_bytes / (1024 * 1024)) / elapsed_s, 3) if elapsed_s > 0 else 0.0
        )
    if first_error:
        summary["first_error"] = first_error
    return summary


@contextlib.contextmanager
def _temporary_env(var_name: str, value: str) -> Any:
    previous = os.getenv(var_name)
    os.environ[var_name] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(var_name, None)
        else:
            os.environ[var_name] = previous


def _run_parallel(
    total_ops: int,
    workers: int,
    op: Callable[[int], Any],
) -> tuple[list[Any], int, str | None]:
    if total_ops <= 0:
        return [], 0, None

    results: list[Any] = []
    errors = 0
    first_error: str | None = None

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(op, i) for i in range(total_ops)]
        for future in concurrent.futures.as_completed(futures):
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: PERF203 - explicit exception accounting for benchmark reporting
                errors += 1
                if first_error is None:
                    first_error = str(exc)

    return results, errors, first_error


def _resolve_profile(args: argparse.Namespace) -> dict[str, int]:
    profile = PROFILE_PRESETS[args.profile]
    workers = args.workers if args.workers > 0 else profile["workers"]
    manifest_fanout = args.manifest_fanout if args.manifest_fanout > 0 else profile["manifest_fanout"]
    mixed_seconds = args.mixed_seconds if args.mixed_seconds >= 0 else profile["mixed_seconds"]
    return {
        "workers": workers,
        "manifest_fanout": manifest_fanout,
        "mixed_seconds": mixed_seconds,
    }


def _benchmark_edge_put(
    client: FractalHttpClient,
    edge_urls: list[str],
    iterations: int,
    payload_bytes: int,
    run_id: str,
    workers: int,
) -> tuple[dict[str, Any], list[StoredShardTuple]]:
    payload = payload_for(f"{run_id}:edge-put", payload_bytes)
    shard_hash = hashlib.sha256(payload).hexdigest()

    def _put_one(i: int) -> tuple[float, StoredShardTuple]:
        node_url = edge_urls[i % len(edge_urls)]
        shard_id = hashlib.sha256(f"{run_id}:put:{i}".encode("utf-8")).hexdigest()

        t0 = time.perf_counter()
        client.put_bytes(
            f"{node_url}/shard/{shard_id}",
            payload,
            headers={"X-Shard-Hash": shard_hash},
            expected_status={201},
        )
        return (time.perf_counter() - t0) * 1000, (node_url, shard_id, shard_hash, len(payload))

    phase_t0 = time.perf_counter()
    records, errors, first_error = _run_parallel(iterations, workers, _put_one)
    elapsed = time.perf_counter() - phase_t0

    samples_ms: list[float] = []
    stored_shards: list[StoredShardTuple] = []
    for latency_ms, shard in records:
        samples_ms.append(latency_ms)
        stored_shards.append(shard)

    total_bytes = len(payload) * len(stored_shards)
    summary = _augment_summary(
        samples_ms,
        elapsed,
        errors=errors,
        bytes_total=total_bytes,
        first_error=first_error,
    )
    summary["workers"] = workers
    return summary, stored_shards


def _benchmark_edge_get(
    client: FractalHttpClient,
    stored_shards: list[StoredShardTuple],
    iterations: int,
    workers: int,
) -> dict[str, Any]:
    get_samples_ms: list[float] = []
    conditional_samples_ms: list[float] = []
    total_bytes = 0

    if not stored_shards:
        raise RuntimeError("No stored shards available for edge GET benchmark")

    def _get_one(i: int) -> tuple[float, float | None, int]:
        node_url, shard_id, expected_hash, size_bytes = stored_shards[i % len(stored_shards)]

        t0 = time.perf_counter()
        response = client.request("GET", f"{node_url}/shard/{shard_id}", expected_status={200})
        get_ms = (time.perf_counter() - t0) * 1000

        digest = hashlib.sha256(response.content).hexdigest()
        if digest != expected_hash:
            raise RuntimeError(f"Shard hash mismatch for {shard_id}: got={digest} expected={expected_hash}")

        conditional_ms: float | None = None
        etag = response.headers.get("ETag")
        if etag:
            t1 = time.perf_counter()
            client.request(
                "GET",
                f"{node_url}/shard/{shard_id}",
                expected_status={304},
                headers={"If-None-Match": etag},
            )
            conditional_ms = (time.perf_counter() - t1) * 1000

        return get_ms, conditional_ms, size_bytes

    phase_t0 = time.perf_counter()
    records, errors, first_error = _run_parallel(iterations, workers, _get_one)
    for get_ms, conditional_ms, size_bytes in records:
        get_samples_ms.append(get_ms)
        total_bytes += size_bytes
        if conditional_ms is not None:
            conditional_samples_ms.append(conditional_ms)

    elapsed = time.perf_counter() - phase_t0

    summary = {
        "read": _augment_summary(
            get_samples_ms,
            elapsed,
            errors=errors,
            bytes_total=total_bytes,
            first_error=first_error,
        ),
        "conditional_304": _augment_summary(
            conditional_samples_ms,
            elapsed,
            errors=errors,
            first_error=first_error,
        ),
        "bytes_total": total_bytes,
        "workers": workers,
        "throughput_mib_s": round((total_bytes / (1024 * 1024)) / elapsed, 3) if elapsed > 0 else 0.0,
        "etag_hit_ratio_pct": (
            round((len(conditional_samples_ms) / len(get_samples_ms)) * 100, 3) if get_samples_ms else 0.0
        ),
    }
    return summary


def _benchmark_manifest(
    client: FractalHttpClient,
    video_id: str,
    quality_tier: str,
    iterations: int,
    fanout: int,
    workers: int,
) -> dict[str, Any]:
    samples_ms: list[float] = []
    total_ops = iterations * max(1, fanout)

    def _manifest_one(_: int) -> float:
        t0 = time.perf_counter()
        payload = client.get_json(
            f"{client.metadata_url}/manifest/{video_id}",
            params={"quality": quality_tier},
            expected_status={200},
        )
        if "init_segment" not in payload:
            raise RuntimeError("manifest response is missing init_segment")
        return (time.perf_counter() - t0) * 1000

    phase_t0 = time.perf_counter()
    records, errors, first_error = _run_parallel(total_ops, workers, _manifest_one)
    elapsed = time.perf_counter() - phase_t0
    samples_ms.extend(float(v) for v in records)

    summary = _augment_summary(samples_ms, elapsed, errors=errors, first_error=first_error)
    summary["fanout"] = fanout
    summary["workers"] = workers
    summary["total_requests"] = total_ops
    return summary


def _benchmark_dedup(
    client: FractalHttpClient,
    video_id: str,
    quality_tier: str,
    seq_num: int,
    visual_phash: str,
    audio_fp: str,
    iterations: int,
    duplicate_ratio: float,
    seed: int,
    duplicate_chunk_size: int,
) -> dict[str, Any]:
    samples_ms: list[float] = []
    if iterations <= 0:
        return _augment_summary([], 0.0)

    rng = random.Random(seed)
    expected_duplicate: list[bool] = [rng.random() < duplicate_ratio for _ in range(iterations)]

    tp = 0
    tn = 0
    fp = 0
    fn = 0

    phase_t0 = time.perf_counter()

    for i, should_duplicate in enumerate(expected_duplicate):
        if should_duplicate:
            req_visual = visual_phash
            req_audio = audio_fp
            uploaded_chunk_id = f"bench-probe-dup-{i}"
        else:
            req_visual, req_audio = fingerprint_pair(f"{video_id}-novel", quality_tier, 10_000 + i)
            uploaded_chunk_id = f"bench-probe-novel-{i}"

        t0 = time.perf_counter()
        payload = dedup_check(
            client,
            visual_phash=req_visual,
            audio_fp=req_audio,
            quality_tier=quality_tier,
            seq_num=seq_num,
            uploaded_chunk_id=uploaded_chunk_id,
            video_id=video_id,
        )
        samples_ms.append((time.perf_counter() - t0) * 1000)

        got_duplicate = bool(payload.get("duplicate"))
        if should_duplicate and got_duplicate:
            tp += 1
        elif (not should_duplicate) and (not got_duplicate):
            tn += 1
        elif (not should_duplicate) and got_duplicate:
            fp += 1
        else:
            fn += 1

    elapsed = time.perf_counter() - phase_t0
    summary = _augment_summary(samples_ms, elapsed)
    summary.update(
        {
            "true_positive": tp,
            "true_negative": tn,
            "false_positive": fp,
            "false_negative": fn,
            "expected_duplicate_requests": sum(1 for v in expected_duplicate if v),
            "observed_duplicate_responses": tp + fp,
            "match_rate_pct": round(((tp + tn) / len(expected_duplicate)) * 100, 3),
            "duplicate_ratio_expected_pct": round(duplicate_ratio * 100, 3),
            "duplicate_ratio_observed_pct": round(((tp + fp) / len(expected_duplicate)) * 100, 3),
            "bytes_saved_estimate": tp * duplicate_chunk_size,
        }
    )
    return summary


def _benchmark_dashboard_state(client: FractalHttpClient, iterations: int, workers: int) -> dict[str, Any]:
    samples_ms: list[float] = []

    def _dashboard_one(_: int) -> float:
        t0 = time.perf_counter()
        payload = fetch_dashboard_state(client)
        if "stats" not in payload:
            raise RuntimeError("dashboard state is missing stats")
        return (time.perf_counter() - t0) * 1000

    phase_t0 = time.perf_counter()
    records, errors, first_error = _run_parallel(iterations, workers, _dashboard_one)
    elapsed = time.perf_counter() - phase_t0
    samples_ms.extend(float(v) for v in records)

    summary = _augment_summary(samples_ms, elapsed, errors=errors, first_error=first_error)
    summary["workers"] = workers
    return summary


def _benchmark_integrity_reject(
    client: FractalHttpClient,
    edge_urls: list[str],
    iterations: int,
    payload_bytes: int,
    run_id: str,
    workers: int,
) -> dict[str, Any]:
    samples_ms: list[float] = []
    payload = payload_for(f"{run_id}:integrity-reject", payload_bytes)
    wrong_hash = hashlib.sha256(payload_for(f"{run_id}:integrity-reject:wrong", payload_bytes)).hexdigest()

    def _reject_one(i: int) -> float:
        node_url = edge_urls[i % len(edge_urls)]
        shard_id = hashlib.sha256(f"{run_id}:reject:{i}".encode("utf-8")).hexdigest()
        t0 = time.perf_counter()
        client.put_bytes(
            f"{node_url}/shard/{shard_id}",
            payload,
            headers={"X-Shard-Hash": wrong_hash},
            expected_status={400},
        )
        return (time.perf_counter() - t0) * 1000

    phase_t0 = time.perf_counter()
    records, errors, first_error = _run_parallel(iterations, workers, _reject_one)
    elapsed = time.perf_counter() - phase_t0
    samples_ms.extend(float(v) for v in records)

    summary = _augment_summary(samples_ms, elapsed, errors=errors, first_error=first_error)
    summary["workers"] = workers
    return summary


def _benchmark_mixed_workload(
    client: FractalHttpClient,
    *,
    video_id: str,
    quality_tier: str,
    stored_shards: list[StoredShardTuple],
    visual_phash: str,
    audio_fp: str,
    duration_s: int,
    workers: int,
    seed: int,
) -> dict[str, Any]:
    if duration_s <= 0:
        return {
            "enabled": False,
            "duration_s": 0,
            "ops": {},
            "overall": _augment_summary([], 0.0),
        }

    if not stored_shards:
        raise RuntimeError("mixed workload requires at least one stored shard")

    op_names = [
        "edge_get",
        "edge_get_304",
        "manifest",
        "dedup_duplicate",
        "dedup_novel",
        "dashboard_state",
    ]

    deadline = time.monotonic() + duration_s

    def _choose_op(rng: random.Random) -> str:
        value = rng.random()
        if value < 0.24:
            return "edge_get"
        if value < 0.44:
            return "edge_get_304"
        if value < 0.62:
            return "manifest"
        if value < 0.78:
            return "dedup_duplicate"
        if value < 0.92:
            return "dedup_novel"
        return "dashboard_state"

    def _worker(worker_idx: int) -> tuple[dict[str, list[float]], dict[str, int], int]:
        rng = random.Random(seed + worker_idx * 17_341)
        local_samples: dict[str, list[float]] = {name: [] for name in op_names}
        local_errors: dict[str, int] = {name: 0 for name in op_names}
        local_bytes = 0
        novel_offset = 0

        while time.monotonic() < deadline:
            op_name = _choose_op(rng)
            t0 = time.perf_counter()
            try:
                if op_name == "edge_get":
                    node_url, shard_id, expected_hash, _ = stored_shards[rng.randrange(len(stored_shards))]
                    response = client.request("GET", f"{node_url}/shard/{shard_id}", expected_status={200})
                    digest = hashlib.sha256(response.content).hexdigest()
                    if digest != expected_hash:
                        raise RuntimeError("edge_get hash mismatch during mixed workload")
                    local_bytes += len(response.content)

                elif op_name == "edge_get_304":
                    node_url, shard_id, _, _ = stored_shards[rng.randrange(len(stored_shards))]
                    response = client.request("GET", f"{node_url}/shard/{shard_id}", expected_status={200})
                    etag = response.headers.get("ETag")
                    if not etag:
                        raise RuntimeError("missing ETag during mixed workload")
                    client.request(
                        "GET",
                        f"{node_url}/shard/{shard_id}",
                        expected_status={304},
                        headers={"If-None-Match": etag},
                    )

                elif op_name == "manifest":
                    payload = client.get_json(
                        f"{client.metadata_url}/manifest/{video_id}",
                        params={"quality": quality_tier},
                        expected_status={200},
                    )
                    if "init_segment" not in payload:
                        raise RuntimeError("manifest missing init_segment in mixed workload")

                elif op_name == "dedup_duplicate":
                    payload = dedup_check(
                        client,
                        visual_phash=visual_phash,
                        audio_fp=audio_fp,
                        quality_tier=quality_tier,
                        seq_num=1,
                        uploaded_chunk_id=f"mixed-dup-{worker_idx}-{novel_offset}",
                        video_id=video_id,
                    )
                    if not payload.get("duplicate"):
                        raise RuntimeError("expected duplicate=true in mixed dedup_duplicate")

                elif op_name == "dedup_novel":
                    novel_offset += 1
                    novel_visual, novel_audio = fingerprint_pair(
                        f"{video_id}-mixed-{worker_idx}",
                        quality_tier,
                        100_000 + novel_offset,
                    )
                    payload = dedup_check(
                        client,
                        visual_phash=novel_visual,
                        audio_fp=novel_audio,
                        quality_tier=quality_tier,
                        seq_num=1,
                        uploaded_chunk_id=f"mixed-novel-{worker_idx}-{novel_offset}",
                        video_id=video_id,
                    )
                    if payload.get("duplicate"):
                        raise RuntimeError("expected duplicate=false in mixed dedup_novel")

                else:
                    payload = fetch_dashboard_state(client)
                    if "stats" not in payload:
                        raise RuntimeError("dashboard state missing stats in mixed workload")

                local_samples[op_name].append((time.perf_counter() - t0) * 1000)
            except Exception:
                local_errors[op_name] += 1

        return local_samples, local_errors, local_bytes

    phase_t0 = time.perf_counter()
    futures: list[concurrent.futures.Future[tuple[dict[str, list[float]], dict[str, int], int]]] = []
    merged_samples: dict[str, list[float]] = {name: [] for name in op_names}
    merged_errors: dict[str, int] = {name: 0 for name in op_names}
    bytes_total = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for idx in range(max(1, workers)):
            futures.append(pool.submit(_worker, idx))
        for future in concurrent.futures.as_completed(futures):
            local_samples, local_errors, local_bytes = future.result()
            bytes_total += local_bytes
            for name in op_names:
                merged_samples[name].extend(local_samples.get(name, []))
                merged_errors[name] += int(local_errors.get(name, 0))

    elapsed = time.perf_counter() - phase_t0

    per_op: dict[str, Any] = {}
    all_samples: list[float] = []
    total_errors = 0
    for name in op_names:
        all_samples.extend(merged_samples[name])
        total_errors += merged_errors[name]
        per_op[name] = _augment_summary(
            merged_samples[name],
            elapsed,
            errors=merged_errors[name],
        )

    overall = _augment_summary(
        all_samples,
        elapsed,
        errors=total_errors,
        bytes_total=bytes_total,
    )
    overall["ops_total"] = len(all_samples)

    return {
        "enabled": True,
        "duration_s": duration_s,
        "workers": workers,
        "ops": per_op,
        "overall": overall,
    }


def _build_advantages(
    *,
    metrics: dict[str, Any],
    benchmark_tier: str,
    provisioned_chunk_count: int,
) -> dict[str, Any]:
    dedup = metrics.get("dedup", {})
    edge_read = metrics.get("edge_get_read", {})
    edge_304 = metrics.get("edge_get_304", {})
    integrity_reject = metrics.get("integrity_reject", {})

    avg_shard_bytes = 0
    if edge_read.get("count", 0) > 0:
        avg_shard_bytes = int(edge_read.get("bytes_total", 0) // max(1, edge_read.get("count", 1)))

    etag_saved = int(edge_304.get("count", 0)) * avg_shard_bytes
    dedup_saved = int(dedup.get("bytes_saved_estimate", 0))

    mixed_overall = (metrics.get("mixed_workload", {}) or {}).get("overall", {})
    mixed_rps = float(mixed_overall.get("rps", 0.0))

    return {
        "tier_under_test": benchmark_tier,
        "segments_provisioned_for_tier": provisioned_chunk_count,
        "dedup_true_positive": int(dedup.get("true_positive", 0)),
        "dedup_match_rate_pct": float(dedup.get("match_rate_pct", 0.0)),
        "dedup_bytes_saved_estimate": dedup_saved,
        "etag_304_hits": int(edge_304.get("count", 0)),
        "etag_hit_ratio_pct": float(edge_304.get("success_rate_pct", 0.0)),
        "etag_bytes_saved_estimate": etag_saved,
        "integrity_rejections": int(integrity_reject.get("count", 0)),
        "mixed_workload_rps": round(mixed_rps, 3),
    }


def _write_markdown_report(path: Path, results: dict[str, Any]) -> None:
    metrics = results.get("metrics", {})
    advantages = results.get("advantages", {})

    rows: list[str] = [
        "| Scenario | Count | p50 (ms) | p95 (ms) | Mean (ms) | Errors | RPS |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    ordered = [
        "edge_put",
        "edge_get_read",
        "edge_get_304",
        "manifest",
        "dedup",
        "dashboard_state",
        "integrity_reject",
    ]

    for name in ordered:
        metric = metrics.get(name)
        if not isinstance(metric, dict):
            continue
        rows.append(
            "| "
            f"{name} | {metric.get('count', 0)} | {metric.get('p50_ms', 0.0)} | {metric.get('p95_ms', 0.0)} | "
            f"{metric.get('mean_ms', 0.0)} | {metric.get('errors', 0)} | {metric.get('rps', 0.0)} |"
        )

    mixed = metrics.get("mixed_workload", {})
    mixed_overall = mixed.get("overall", {}) if isinstance(mixed, dict) else {}
    if mixed_overall:
        rows.append(
            "| mixed_workload.overall | "
            f"{mixed_overall.get('count', 0)} | {mixed_overall.get('p50_ms', 0.0)} | "
            f"{mixed_overall.get('p95_ms', 0.0)} | {mixed_overall.get('mean_ms', 0.0)} | "
            f"{mixed_overall.get('errors', 0)} | {mixed_overall.get('rps', 0.0)} |"
        )

    lines = [
        "# FRACTAL Benchmark Report",
        "",
        f"Generated: {results.get('generated_at', '')}",
        f"Video ID: {results.get('video_id', '')}",
        "",
        "## Configuration",
        "",
        "```json",
        json.dumps(results.get("config", {}), indent=2, sort_keys=True),
        "```",
        "",
        "## Scenario Metrics",
        "",
        *rows,
        "",
        "## Advantage Highlights",
        "",
        "```json",
        json.dumps(advantages, indent=2, sort_keys=True),
        "```",
        "",
        "## Dashboard Stats",
        "",
        "```json",
        json.dumps(results.get("dashboard_stats", {}), indent=2, sort_keys=True),
        "```",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def _print_summary(results: dict[str, Any]) -> None:
    print("\n== Benchmark Summary ==")
    print(f"video_id={results['video_id']}")
    metrics = results["metrics"]

    ordered = [
        "edge_put",
        "edge_get_read",
        "edge_get_304",
        "manifest",
        "dedup",
        "dashboard_state",
        "integrity_reject",
    ]

    for name in ordered:
        metric = metrics.get(name, {})
        if not metric:
            continue
        print(
            f"{name:16s} "
            f"count={metric.get('count', 0):3d} "
            f"p50={metric.get('p50_ms', 0.0):7.2f}ms "
            f"p95={metric.get('p95_ms', 0.0):7.2f}ms "
            f"mean={metric.get('mean_ms', 0.0):7.2f}ms "
            f"errors={metric.get('errors', 0):3d} "
            f"rps={metric.get('rps', 0.0):7.2f}"
        )

    mixed = metrics.get("mixed_workload", {})
    if mixed.get("enabled"):
        overall = mixed.get("overall", {})
        print(
            "mixed_workload    "
            f"ops={overall.get('ops_total', 0):4d} "
            f"p50={overall.get('p50_ms', 0.0):7.2f}ms "
            f"p95={overall.get('p95_ms', 0.0):7.2f}ms "
            f"rps={overall.get('rps', 0.0):7.2f}"
        )

    if "client_playback" in metrics:
        playback = metrics["client_playback"]
        print(
            f"client_playback  seconds={playback.get('seconds', 0.0):.2f} "
            f"chunks_played_delta={playback.get('chunks_played_delta', 0)}"
        )

    print("\nThroughput")
    print(f"edge_put_mib_s={metrics.get('edge_put', {}).get('throughput_mib_s', 0.0)}")
    print(f"edge_get_mib_s={metrics.get('edge_get_read', {}).get('throughput_mib_s', 0.0)}")

    print("\nNovelty Advantages")
    advantages = results.get("advantages", {})
    print(f"dedup_bytes_saved_estimate={advantages.get('dedup_bytes_saved_estimate', 0)}")
    print(f"etag_bytes_saved_estimate={advantages.get('etag_bytes_saved_estimate', 0)}")
    print(f"mixed_workload_rps={advantages.get('mixed_workload_rps', 0.0)}")


def run_benchmark(args: argparse.Namespace) -> int:
    edge_urls = parse_edge_urls(args.edge_urls)
    if args.iterations <= 0:
        raise RuntimeError("iterations must be > 0")
    if args.payload_bytes <= 0:
        raise RuntimeError("payload-bytes must be > 0")
    if not (0.0 <= args.dedup_duplicate_ratio <= 1.0):
        raise RuntimeError("dedup-duplicate-ratio must be between 0.0 and 1.0")

    video_id = args.video_id or default_video_id("bench")
    run_id = f"{video_id}-{int(time.time())}"
    profile_cfg = _resolve_profile(args)
    workers = profile_cfg["workers"]
    manifest_fanout = profile_cfg["manifest_fanout"]
    mixed_seconds = profile_cfg["mixed_seconds"]

    manager = SystemManager()
    started_stack = False

    try:
        if args.start_stack:
            print("Starting docker compose stack for benchmark...")
            manager.start_compose(build=args.build, wait_ready=True, timeout_s=args.stack_timeout)
            started_stack = True

        with FractalHttpClient(
            metadata_url=args.metadata_url,
            dashboard_url=args.dashboard_url,
            token=args.token,
            timeout_s=8.0,
        ) as client:
            wait_for_endpoints(
                client,
                urls=health_urls(args.metadata_url, args.dashboard_url, edge_urls),
                timeout_s=args.wait_timeout,
            )

            register_edge_aliases(client, edge_urls)

            tiers = DEFAULT_TIERS if args.include_client else ("1080p",)
            provisioned = provision_demo_video(
                client=client,
                video_id=video_id,
                edge_urls=edge_urls,
                tiers=tiers,
            )

            benchmark_tier = "1080p" if "1080p" in provisioned.tiers else tiers[0]
            seq1_chunk = find_chunk(provisioned.tiers[benchmark_tier], seq_num=1)
            if not seq1_chunk.visual_phash or not seq1_chunk.audio_fp:
                raise RuntimeError("Missing dedup fingerprint fields on benchmark chunk")

            print("Running concurrent edge PUT benchmark...")
            edge_put_summary, stored_shards = _benchmark_edge_put(
                client=client,
                edge_urls=edge_urls,
                iterations=args.iterations,
                payload_bytes=args.payload_bytes,
                run_id=run_id,
                workers=workers,
            )

            print("Running concurrent edge GET benchmark...")
            edge_get_summary = _benchmark_edge_get(
                client=client,
                stored_shards=stored_shards,
                iterations=args.iterations,
                workers=workers,
            )

            print("Running manifest fanout benchmark...")
            manifest_summary = _benchmark_manifest(
                client=client,
                video_id=video_id,
                quality_tier=benchmark_tier,
                iterations=args.iterations,
                fanout=manifest_fanout,
                workers=workers,
            )

            print("Running dedup mixed benchmark...")
            dedup_summary = _benchmark_dedup(
                client=client,
                video_id=video_id,
                quality_tier=benchmark_tier,
                seq_num=1,
                visual_phash=seq1_chunk.visual_phash,
                audio_fp=seq1_chunk.audio_fp,
                iterations=args.iterations,
                duplicate_ratio=args.dedup_duplicate_ratio,
                seed=args.seed,
                duplicate_chunk_size=seq1_chunk.raw_size,
            )

            print("Running dashboard state benchmark...")
            dashboard_summary = _benchmark_dashboard_state(
                client=client,
                iterations=args.iterations,
                workers=workers,
            )

            print("Running integrity rejection benchmark...")
            integrity_reject_summary = _benchmark_integrity_reject(
                client=client,
                edge_urls=edge_urls,
                iterations=args.iterations,
                payload_bytes=max(1024, args.payload_bytes // 4),
                run_id=run_id,
                workers=max(1, workers // 2),
            )

            print("Running mixed workload stress benchmark...")
            mixed_workload_summary = _benchmark_mixed_workload(
                client=client,
                video_id=video_id,
                quality_tier=benchmark_tier,
                stored_shards=stored_shards,
                visual_phash=seq1_chunk.visual_phash,
                audio_fp=seq1_chunk.audio_fp,
                duration_s=mixed_seconds,
                workers=workers,
                seed=args.seed,
            )

            metrics: dict[str, Any] = {
                "edge_put": edge_put_summary,
                "edge_get_read": {
                    **edge_get_summary["read"],
                    "bytes_total": edge_get_summary["bytes_total"],
                    "throughput_mib_s": edge_get_summary["throughput_mib_s"],
                },
                "edge_get_304": edge_get_summary["conditional_304"],
                "manifest": manifest_summary,
                "dedup": dedup_summary,
                "dashboard_state": dashboard_summary,
                "integrity_reject": integrity_reject_summary,
                "mixed_workload": mixed_workload_summary,
            }

            before_state = fetch_dashboard_state(client)
            if args.include_client:
                print("Running end-to-end client playback benchmark...")
                before_played = sum(
                    int(c.get("chunks_played", 0))
                    for c in before_state.get("clients", {}).values()
                    if isinstance(c, dict)
                )

                t0 = time.perf_counter()
                with _temporary_env("FRACTAL_TOKEN", args.token):
                    run_client(video_id, args.metadata_url)
                playback_seconds = time.perf_counter() - t0

                after_state = fetch_dashboard_state(client)
                after_played = sum(
                    int(c.get("chunks_played", 0))
                    for c in after_state.get("clients", {}).values()
                    if isinstance(c, dict)
                )
                metrics["client_playback"] = {
                    "seconds": round(playback_seconds, 3),
                    "chunks_played_delta": max(0, after_played - before_played),
                }
                final_state = after_state
            else:
                final_state = before_state

            advantages = _build_advantages(
                metrics=metrics,
                benchmark_tier=benchmark_tier,
                provisioned_chunk_count=len(provisioned.tiers.get(benchmark_tier, [])),
            )

            results: dict[str, Any] = {
                "generated_at": utc_timestamp(),
                "video_id": video_id,
                "config": {
                    "iterations": args.iterations,
                    "payload_bytes": args.payload_bytes,
                    "profile": args.profile,
                    "workers": workers,
                    "manifest_fanout": manifest_fanout,
                    "mixed_seconds": mixed_seconds,
                    "dedup_duplicate_ratio": args.dedup_duplicate_ratio,
                    "seed": args.seed,
                    "edge_urls": edge_urls,
                    "include_client": args.include_client,
                    "start_stack": args.start_stack,
                },
                "metrics": metrics,
                "advantages": advantages,
                "dashboard_stats": final_state.get("stats", {}),
            }

            output_path = Path(args.output)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json.dumps(results, indent=2, sort_keys=True) + "\n", encoding="utf-8")

            if args.report_markdown.strip():
                report_path = Path(args.report_markdown)
                _write_markdown_report(report_path, results)
                print(f"Markdown report written to {report_path}")

            _print_summary(results)
            print(f"\nJSON results written to {output_path}")

    except (ComposeCommandError, ManagerError, RuntimeError, OSError) as exc:
        print(f"Benchmark failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if started_stack and args.teardown:
            try:
                manager.stop_compose(remove_volumes=False, remove_orphans=True)
            except ComposeCommandError as exc:
                print(f"Teardown warning: {exc}", file=sys.stderr)

    return 0


def main() -> None:
    raise SystemExit(run_benchmark(_parse_args()))


if __name__ == "__main__":
    main()
