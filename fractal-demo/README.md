# fractal-demo

FRACTAL first-iteration proof-of-concept workspace for adaptive distributed video storage and playback.

## Components
- metadata: FastAPI control plane with SQLite WAL, chunk state, shard routing, and dedup APIs.
- uploader: ingest path, ABR segmentation, fingerprinting, and chunk-to-shard publication.
- edge: Go shard node with circuit breaker, morph handlers, and telemetry.
- client: asynchronous playback with hedged fetches, integrity checks, and tier switching.
- meta_engine: observer and saga recovery loops for format morphing.
- dashboard: telemetry ingest, SSE stream, state snapshots, and static UI.

## Prerequisites
- Python 3.12+
- Docker with docker compose
- FFmpeg and ffprobe for uploader workflows
- GNU make (optional, for developer shortcuts)

## Quickstart
For a fast setup path and copy-paste commands, see QUICKSTART.md.

## Environment
Set environment values from .env.example before running locally.

```bash
export FRACTAL_TOKEN=change-me
export DB_PATH=./fractal.db
export METADATA_URL=http://localhost:8000
export NODE_URL=http://localhost:8080
export DASHBOARD_URL=http://localhost:9000
```

## Run Full Stack (Compose)

```bash
docker compose up -d --build
docker compose ps
```

Stop stack:

```bash
docker compose down -v
```

## Interactive Demo

Run a guided interactive walkthrough that starts the stack, provisions synthetic multi-tier data,
demonstrates dedup + manifest flows, verifies shard integrity (including ETag behavior), and
optionally runs playback client logic.

```bash
python -m tools.demo --start-stack --interactive --run-client
```

Useful flags:
- `--no-start-stack` to run against an already-running environment.
- `--teardown` to stop compose at the end of the run.
- `--no-interactive` for CI or scripted execution.
- `--open-dashboard` to auto-open the live dashboard page in your browser.
- `--summary-output demo-summary.json` to persist a structured demo run summary.

The dashboard UI is now a richer control deck with:
- pause/resume buffering for live stream inspection
- component and text filters for event log triage
- log depth controls and clear action
- chunk inspector and format distribution chart
- event-rate timeline and advantage lens cards
- interactive local video preview player with one-click upload and adaptive playback triggers

## Browser Uploader + Player (Interactive)

With the stack running, open `http://localhost:9000` and use the
Mission Deck lanes to:
- select a local video file and preview it in-browser
- upload it to FRACTAL directly from the dashboard UI
- trigger adaptive FRACTAL playback for the uploaded video id
- watch resulting telemetry and event flow in the same control deck

At-a-glance UX improvements in the Mission Deck:
- clear lane separation: Local Preview Lane vs Distributed Playback Lane
- end-to-end process journey steps with progress bar and phase labels
- service flow map (browser -> dashboard -> uploader -> metadata -> edge -> client)
- timeline view of process milestones and failures
- session KPI delta cards for upload/playback validation

If you recently pulled this change, rebuild containers once so the dashboard has
uploader/player runtime dependencies:

```bash
docker compose up -d --build
```

## Interactive Upload + Real-Time Stream

Run an interactive live demo where you choose a local video file from your filesystem,
upload it into FRACTAL, and stream playback while watching live dashboard events.

```bash
python -m tools.live_demo --start-stack --interactive --run-playback
```

Useful flags:
- `--video-file /absolute/or/relative/path/to/video.mp4` to skip file prompt.
- `--video-id my-live-demo` to force a specific video id.
- `--no-run-playback` to only upload and inspect live ingest events.
- `--no-start-stack` to run against an already-running stack.
- `--linger-seconds 5` to keep tailing live events after playback completes.
- `--summary-output live-demo-summary.json` to save a machine-readable summary.

## Benchmark Evaluation

Run an expansive benchmark suite that measures:
- concurrent edge shard PUT latency/throughput
- concurrent edge shard GET and conditional GET (ETag/304) behavior
- manifest fanout burst latency under contention
- dedup mixed workload accuracy (duplicate + novel)
- dashboard state query latency under parallel load
- integrity rejection path latency (bad hash protection)
- mixed workload stress profile across edge + metadata + dashboard paths
- optional end-to-end playback timing
- derived novelty advantage metrics (dedup/etag bytes saved estimates)

```bash
python -m tools.benchmark --start-stack --iterations 40 --output benchmark-results.json
```

Useful flags:
- `--no-start-stack` to benchmark an existing stack.
- `--no-include-client` to skip playback timing.
- `--payload-bytes 262144` to increase shard payload size.
- `--profile quick|balanced|stress` to control concurrency and stress intensity.
- `--workers N` to override profile worker count.
- `--report-markdown benchmark.md` to emit a markdown report beside JSON output.
- `--mixed-seconds N` to tune stress workload duration.

## Developer Make Targets

The repository now includes a developer-focused Makefile:

```bash
make help
make setup
make compose-up
make demo
make live-demo
make bench
make bench-quick
make bench-stress
make test
```

## External Python Interface

This workspace now exposes a stable orchestration and facade interface for external Python callers.

### Lifecycle Manager
Use manager.py to start or stop local Python services and to control compose lifecycle.

```python
from manager import SystemManager

with SystemManager() as manager:
	manager.start_python_stack(wait_ready=True, timeout_s=60)
	status = manager.status()
	print(status)
```

Supported local component controls:
- start_metadata / start_dashboard / start_meta_engine
- start_python_stack / stop_python_stack
- wait_ready / status / restart_component

Supported compose controls:
- compose_up / compose_down / compose_ps
- start_compose / stop_compose

### Facade Module
Use api.py for high-level exports.

```python
from api import (
	SystemManager,
	managed_system,
	get_metadata_app,
	get_dashboard_app,
	run_client,
	upload_video,
)
```

## Testing
Run manager and export contract tests:

```bash
pytest tests/test_manager.py tests/test_exports.py
```

Run phase unit tests:

```bash
pytest tests/test_phase1.py tests/test_phase3.py tests/test_phase4.py tests/test_phase5.py tests/test_phase7.py
```

Run compose integration health test (requires Docker):

```bash
pytest tests/test_phase6.py -m integration
```

## Phase Gates
Phase gate acceptance criteria are tracked in PHASE_GATES.md. Keep gate verification in order and do not advance before current gate checks pass.
