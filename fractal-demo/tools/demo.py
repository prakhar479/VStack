from __future__ import annotations

import argparse
import json
import os
import sys
import time
import webbrowser
from typing import Any

from api import run_client
from manager import ComposeCommandError, ManagerError, SystemManager
from tools.fractal_common import (
    DEFAULT_EDGE_URLS,
    DEFAULT_TIERS,
    FractalHttpClient,
    default_video_id,
    fetch_dashboard_state,
    fetch_manifest,
    health_urls,
    list_nodes,
    parse_edge_urls,
    provision_demo_video,
    register_edge_aliases,
    verify_shard_roundtrip,
    wait_for_endpoints,
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Interactive FRACTAL demo workflow")
    parser.add_argument("--metadata-url", default="http://127.0.0.1:8000")
    parser.add_argument("--dashboard-url", default="http://127.0.0.1:9000")
    parser.add_argument("--edge-urls", default=",".join(DEFAULT_EDGE_URLS))
    parser.add_argument("--video-id", default="")
    parser.add_argument("--token", default=os.getenv("FRACTAL_TOKEN", "change-me"))

    parser.add_argument(
        "--start-stack",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Start docker compose stack before running the demo",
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

    parser.add_argument(
        "--interactive",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Pause between stages for guided walkthrough",
    )
    parser.add_argument(
        "--run-client",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Run client playback after data provisioning",
    )
    parser.add_argument(
        "--open-dashboard",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Open dashboard URL in default browser during interactive flow",
    )
    parser.add_argument(
        "--summary-output",
        default="",
        help="Optional JSON summary output path",
    )
    return parser.parse_args()


def _title(text: str) -> None:
    print(f"\n== {text} ==")


def _pause(enabled: bool, prompt: str) -> bool:
    if not enabled:
        return False
    response = input(
        f"\n{prompt}\n"
        "Press Enter to continue, 'a' to disable future pauses, or 'q' to quit: "
    ).strip().lower()
    if response == "q":
        raise RuntimeError("demo_aborted_by_user")
    if response == "a":
        return False
    return True


def _trimmed_stats(state: dict[str, Any]) -> dict[str, Any]:
    stats = state.get("stats", {})
    return {
        "total_chunks_registered": stats.get("total_chunks_registered", 0),
        "dedup_hits": stats.get("dedup_hits", 0),
        "etag_hits": stats.get("etag_hits", 0),
        "tier_switches": stats.get("tier_switches", 0),
        "total_morphs": stats.get("total_morphs", 0),
    }


def _format_seconds(seconds: float) -> str:
    if seconds < 1:
        return f"{seconds * 1000:.0f}ms"
    return f"{seconds:.2f}s"


def _open_dashboard_if_enabled(enabled: bool, dashboard_url: str) -> None:
    if not enabled:
        return
    try:
        webbrowser.open(dashboard_url, new=2)
        print(f"Opened dashboard in browser: {dashboard_url}")
    except Exception:
        print(f"Unable to auto-open dashboard. Open manually: {dashboard_url}")


def run_demo(args: argparse.Namespace) -> int:
    edge_urls = parse_edge_urls(args.edge_urls)
    video_id = args.video_id or default_video_id("demo")

    manager = SystemManager()
    started_stack = False
    interactive_enabled = args.interactive
    stage_times: list[tuple[str, float]] = []

    def timed(stage_name: str, fn: Any) -> Any:
        t0 = time.perf_counter()
        result = fn()
        stage_times.append((stage_name, time.perf_counter() - t0))
        return result

    try:
        if args.start_stack:
            _title("Compose Startup")
            print("Starting docker compose stack...")
            timed(
                "compose_startup",
                lambda: manager.start_compose(build=args.build, wait_ready=True, timeout_s=args.stack_timeout),
            )
            started_stack = True
            print("Compose stack is up.")

        with FractalHttpClient(
            metadata_url=args.metadata_url,
            dashboard_url=args.dashboard_url,
            token=args.token,
        ) as client:
            _title("Health Checks")
            timed(
                "health_checks",
                lambda: wait_for_endpoints(
                    client,
                    urls=health_urls(args.metadata_url, args.dashboard_url, edge_urls),
                    timeout_s=args.wait_timeout,
                ),
            )
            print("Metadata, dashboard, and edge nodes are reachable.")

            if interactive_enabled:
                _open_dashboard_if_enabled(args.open_dashboard, args.dashboard_url)
            interactive_enabled = _pause(
                interactive_enabled,
                "Dashboard is ready for live telemetry and event flow.",
            )

            _title("Node Registration")
            timed("node_registration", lambda: register_edge_aliases(client, edge_urls))
            nodes = timed("node_list", lambda: list_nodes(client))
            print(f"Registered nodes visible to metadata: {len(nodes)}")
            for node in nodes[:8]:
                print(f" - {node.get('node_url')} (shards={node.get('shard_count')})")

            interactive_enabled = _pause(
                interactive_enabled,
                "Next step provisions synthetic multi-tier data to exercise dedup and manifest logic.",
            )

            _title("Data Provisioning")
            provisioned = timed(
                "data_provisioning",
                lambda: provision_demo_video(
                    client=client,
                    video_id=video_id,
                    edge_urls=edge_urls,
                    tiers=DEFAULT_TIERS,
                ),
            )
            print(f"Provisioned video_id={video_id}")

            for tier in DEFAULT_TIERS:
                tier_chunks = provisioned.tiers[tier]
                duplicate = provisioned.dedup_checks[tier]["duplicate"]
                print(
                    f" - tier={tier} init+segments={len(tier_chunks)} "
                    f"dedup_hit={duplicate.get('duplicate')} "
                    f"matched={duplicate.get('matched_chunk_id')}"
                )

            interactive_enabled = _pause(
                interactive_enabled,
                "Next step fetches manifests and verifies shard integrity (hash plus ETag behavior).",
            )

            _title("Manifest Inspection")
            for tier in DEFAULT_TIERS:
                manifest = timed(
                    f"manifest_fetch_{tier}",
                    lambda tier=tier: fetch_manifest(client, video_id, tier),
                )
                print(
                    f" - {tier}: init={manifest['init_segment']['chunk_id']} "
                    f"segments={len(manifest['chunks'])}"
                )

            _title("Shard Verification")
            verify = timed("shard_verification", lambda: verify_shard_roundtrip(client, provisioned.sample_shard))
            print(
                f"sample_shard={provisioned.sample_shard.shard_id} "
                f"hash_ok={verify['hash_ok']} etag_hit={verify['etag_hit']} bytes={verify['bytes']}"
            )
            if not verify["hash_ok"]:
                raise RuntimeError("Shard integrity check failed")

            playback_seconds: float | None = None
            if args.run_client:
                interactive_enabled = _pause(
                    interactive_enabled,
                    "Next step runs playback over the generated dataset.",
                )
                _title("Client Playback")
                t0 = time.perf_counter()
                prev_token = os.getenv("FRACTAL_TOKEN")
                os.environ["FRACTAL_TOKEN"] = args.token
                try:
                    run_client(video_id, args.metadata_url)
                finally:
                    if prev_token is None:
                        os.environ.pop("FRACTAL_TOKEN", None)
                    else:
                        os.environ["FRACTAL_TOKEN"] = prev_token
                playback_seconds = time.perf_counter() - t0
                stage_times.append(("client_playback", playback_seconds))
                print(f"Client completed playback in {playback_seconds:.2f}s")

            _title("Dashboard Snapshot")
            dashboard_state = timed("dashboard_snapshot", lambda: fetch_dashboard_state(client))
            stats = _trimmed_stats(dashboard_state)
            print(json.dumps(stats, indent=2, sort_keys=True))

            _title("Demo Summary")
            summary: dict[str, Any] = {
                "video_id": video_id,
                "tiers": list(DEFAULT_TIERS),
                "edge_nodes_used": edge_urls,
                "playback_seconds": playback_seconds,
                "dashboard_stats": stats,
                "stage_timings": [
                    {"stage": name, "seconds": round(seconds, 3)}
                    for name, seconds in stage_times
                ],
            }
            print(json.dumps(summary, indent=2, sort_keys=True))

            _title("Stage Timings")
            if stage_times:
                longest_stage = max(stage_times, key=lambda item: item[1])[0]
                for name, seconds in stage_times:
                    marker = "*" if name == longest_stage else " "
                    print(f"{marker} {name:24s} {_format_seconds(seconds):>8s}")
                print("* slowest stage")

            if args.summary_output.strip():
                out_path = args.summary_output
                os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
                with open(out_path, "w", encoding="utf-8") as handle:
                    json.dump(summary, handle, indent=2, sort_keys=True)
                    handle.write("\n")
                print(f"Summary written to {out_path}")

    except (ComposeCommandError, ManagerError, RuntimeError, OSError) as exc:
        print(f"Demo failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if started_stack and args.teardown:
            try:
                _title("Compose Teardown")
                manager.stop_compose(remove_volumes=False, remove_orphans=True)
                print("Compose stack stopped.")
            except ComposeCommandError as exc:
                print(f"Teardown warning: {exc}", file=sys.stderr)

    return 0


def main() -> None:
    raise SystemExit(run_demo(_parse_args()))


if __name__ == "__main__":
    main()
