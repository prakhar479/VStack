from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

import httpx

from manager import ComposeCommandError, ManagerError, SystemManager
from tools.fractal_common import (
    DEFAULT_EDGE_URLS,
    FractalHttpClient,
    default_video_id,
    fetch_dashboard_state,
    health_urls,
    list_nodes,
    parse_edge_urls,
    register_edge_aliases,
    wait_for_endpoints,
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Interactive live demo: upload local video and stream with real-time events",
    )
    parser.add_argument("--metadata-url", default=os.getenv("METADATA_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--dashboard-url", default=os.getenv("DASHBOARD_URL", "http://127.0.0.1:9000"))
    parser.add_argument(
        "--edge-urls",
        default=os.getenv("EDGE_URLS", ",".join(DEFAULT_EDGE_URLS)),
        help="Comma-separated edge URLs reachable from this machine",
    )
    parser.add_argument("--video-file", default="", help="Path to local video file")
    parser.add_argument("--video-id", default="", help="Optional video id")
    parser.add_argument("--token", default=os.getenv("FRACTAL_TOKEN", "change-me"))

    parser.add_argument(
        "--start-stack",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Start docker compose stack before running demo",
    )
    parser.add_argument("--build", action="store_true", help="Build images when starting compose")
    parser.add_argument(
        "--teardown",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Stop compose stack at end (only if started by this script)",
    )
    parser.add_argument("--stack-timeout", type=float, default=120.0)
    parser.add_argument("--wait-timeout", type=float, default=60.0)

    parser.add_argument(
        "--interactive",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Prompt before each stage",
    )
    parser.add_argument(
        "--run-playback",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Run playback client after upload",
    )
    parser.add_argument(
        "--open-dashboard",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Open dashboard in default browser during interactive flow",
    )
    parser.add_argument(
        "--linger-seconds",
        type=float,
        default=2.0,
        help="Seconds to keep streaming events after upload/playback summary",
    )
    parser.add_argument(
        "--summary-output",
        default="",
        help="Optional JSON summary output path",
    )
    return parser.parse_args()


def _title(text: str) -> None:
    print(f"\n== {text} ==")


def _pause(enabled: bool, text: str) -> bool:
    if not enabled:
        return False
    response = input(
        f"\n{text}\n"
        "Press Enter to continue, 'a' to disable future pauses, or 'q' to quit: "
    ).strip().lower()
    if response == "q":
        raise RuntimeError("live_demo_aborted_by_user")
    if response == "a":
        return False
    return True


def _prompt_file_path(initial: str) -> str:
    if initial:
        path = Path(initial).expanduser()
        if path.is_file():
            return str(path.resolve())
        raise RuntimeError(f"Provided --video-file does not exist: {initial}")

    while True:
        raw = input("Enter local video file path: ").strip()
        path = Path(raw).expanduser()
        if path.is_file():
            return str(path.resolve())
        print("Path does not exist or is not a file. Try again.")


def _prompt_video_id(initial: str) -> str:
    if initial:
        return initial.strip()
    default_id = default_video_id("live")
    raw = input(f"Enter video id [{default_id}]: ").strip()
    return raw or default_id


class LiveEventPrinter:
    def __init__(self, dashboard_url: str, token: str) -> None:
        self.dashboard_url = dashboard_url.rstrip("/")
        self.token = token
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _auth_headers(self) -> dict[str, str]:
        if not self.token:
            return {}
        return {"X-Fractal-Token": self.token}

    def _run(self) -> None:
        url = f"{self.dashboard_url}/events/stream"
        try:
            with httpx.Client(timeout=None) as client:
                with client.stream("GET", url, headers=self._auth_headers()) as response:
                    if response.status_code >= 400:
                        print(f"[live] event stream unavailable: HTTP {response.status_code}")
                        return

                    for line in response.iter_lines():
                        if self._stop.is_set():
                            return
                        if not line or not line.startswith("data:"):
                            continue

                        payload = line.split("data:", 1)[1].strip()
                        if not payload:
                            continue

                        try:
                            event = json.loads(payload)
                        except json.JSONDecodeError:
                            continue

                        if event.get("event") == "ping":
                            continue

                        ts = event.get("ts", "")
                        component = event.get("component", "")
                        name = event.get("event", "")

                        details: list[str] = []
                        for key in (
                            "video_id",
                            "chunk_id",
                            "seq_num",
                            "quality_tier",
                            "from_tier",
                            "to_tier",
                            "node_url",
                            "detail",
                        ):
                            value = event.get(key)
                            if value is not None and value != "":
                                details.append(f"{key}={value}")

                        suffix = f" {' '.join(details[:4])}" if details else ""
                        print(f"[live] {ts} {component}:{name}{suffix}", flush=True)
        except Exception as exc:
            if not self._stop.is_set():
                print(f"[live] event stream stopped: {exc}")


def _open_dashboard_if_enabled(enabled: bool, dashboard_url: str) -> None:
    if not enabled:
        return
    try:
        webbrowser.open(dashboard_url, new=2)
        print(f"Opened dashboard in browser: {dashboard_url}")
    except Exception:
        print(f"Unable to auto-open dashboard. Open manually: {dashboard_url}")


def _fmt_seconds(seconds: float) -> str:
    if seconds < 1:
        return f"{seconds * 1000:.0f}ms"
    return f"{seconds:.2f}s"


def run_live_demo(args: argparse.Namespace) -> int:
    edge_urls = parse_edge_urls(args.edge_urls)

    os.environ["FRACTAL_TOKEN"] = args.token
    os.environ["METADATA_URL"] = args.metadata_url
    os.environ["DASHBOARD_URL"] = args.dashboard_url
    if edge_urls:
        os.environ["NODE_URL"] = edge_urls[0]

    # Import after env setup so telemetry clients bind to current URLs.
    from api import run_client, upload_video

    manager = SystemManager()
    started_stack = False
    event_printer: LiveEventPrinter | None = None
    interactive_enabled = args.interactive
    stage_times: list[tuple[str, float]] = []

    try:
        if args.start_stack:
            _title("Compose Startup")
            print("Starting docker compose stack...")
            t0 = time.perf_counter()
            manager.start_compose(build=args.build, wait_ready=True, timeout_s=args.stack_timeout)
            stage_times.append(("compose_startup", time.perf_counter() - t0))
            started_stack = True
            print("Compose stack is up.")

        with FractalHttpClient(
            metadata_url=args.metadata_url,
            dashboard_url=args.dashboard_url,
            token=args.token,
            timeout_s=8.0,
        ) as client:
            _title("Health Checks")
            t0 = time.perf_counter()
            wait_for_endpoints(
                client,
                urls=health_urls(args.metadata_url, args.dashboard_url, edge_urls),
                timeout_s=args.wait_timeout,
            )
            stage_times.append(("health_checks", time.perf_counter() - t0))
            print("Metadata, dashboard, and edge nodes are reachable.")

            if interactive_enabled:
                _open_dashboard_if_enabled(args.open_dashboard, args.dashboard_url)

            _title("Edge Registration")
            t0 = time.perf_counter()
            register_edge_aliases(client, edge_urls)
            nodes = list_nodes(client)
            stage_times.append(("edge_registration", time.perf_counter() - t0))
            print(f"Metadata currently sees {len(nodes)} nodes.")

            video_file = _prompt_file_path(args.video_file)
            video_id = _prompt_video_id(args.video_id)
            print(f"Video file: {video_file}")
            print(f"Video id: {video_id}")

            interactive_enabled = _pause(
                interactive_enabled,
                "About to start live telemetry stream and upload your video.",
            )

            _title("Real-Time Event Stream")
            event_printer = LiveEventPrinter(args.dashboard_url, args.token)
            event_printer.start()
            time.sleep(0.2)
            print("Streaming dashboard events in real time...")

            _title("Upload")
            t_upload = time.perf_counter()
            upload_video(video_file, video_id, args.metadata_url)
            upload_seconds = time.perf_counter() - t_upload
            stage_times.append(("upload", upload_seconds))
            print(f"Upload completed in {upload_seconds:.2f}s")

            playback_seconds: float | None = None
            if args.run_playback:
                interactive_enabled = _pause(
                    interactive_enabled,
                    "Upload finished. Starting playback stream now.",
                )
                _title("Playback Stream")
                t_play = time.perf_counter()
                run_client(video_id, args.metadata_url)
                playback_seconds = time.perf_counter() - t_play
                stage_times.append(("playback", playback_seconds))
                print(f"Playback completed in {playback_seconds:.2f}s")

            if args.linger_seconds > 0:
                print(f"Keeping event stream open for {args.linger_seconds:.1f}s...")
                time.sleep(args.linger_seconds)

            _title("Live Demo Summary")
            t_state = time.perf_counter()
            state = fetch_dashboard_state(client)
            stage_times.append(("dashboard_snapshot", time.perf_counter() - t_state))
            stats = state.get("stats", {})
            summary = {
                "video_id": video_id,
                "video_file": video_file,
                "upload_seconds": round(upload_seconds, 3),
                "playback_seconds": round(playback_seconds, 3) if playback_seconds is not None else None,
                "linger_seconds": args.linger_seconds,
                "stage_timings": [
                    {"stage": name, "seconds": round(seconds, 3)} for name, seconds in stage_times
                ],
                "stats": {
                    "total_chunks_registered": stats.get("total_chunks_registered", 0),
                    "dedup_hits": stats.get("dedup_hits", 0),
                    "tier_switches": stats.get("tier_switches", 0),
                    "etag_hits": stats.get("etag_hits", 0),
                },
            }
            print(json.dumps(summary, indent=2, sort_keys=True))

            _title("Stage Timings")
            if stage_times:
                slowest = max(stage_times, key=lambda item: item[1])[0]
                for name, seconds in stage_times:
                    marker = "*" if name == slowest else " "
                    print(f"{marker} {name:20s} {_fmt_seconds(seconds):>8s}")
                print("* slowest stage")

            if args.summary_output.strip():
                out_path = args.summary_output
                os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
                with open(out_path, "w", encoding="utf-8") as handle:
                    json.dump(summary, handle, indent=2, sort_keys=True)
                    handle.write("\n")
                print(f"Summary written to {out_path}")

    except (ComposeCommandError, ManagerError, RuntimeError, OSError) as exc:
        print(f"Live demo failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if event_printer is not None:
            event_printer.stop()

        if started_stack and args.teardown:
            try:
                _title("Compose Teardown")
                manager.stop_compose(remove_volumes=False, remove_orphans=True)
                print("Compose stack stopped.")
            except ComposeCommandError as exc:
                print(f"Teardown warning: {exc}", file=sys.stderr)

    return 0


def main() -> None:
    raise SystemExit(run_live_demo(_parse_args()))


if __name__ == "__main__":
    main()
