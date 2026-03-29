# FRACTAL Quickstart

This quickstart gets you from clone to demo + benchmark quickly.

## 1. Set Environment

```bash
export FRACTAL_TOKEN=change-me
```

## 2. Install Dependencies

Option A: Makefile

```bash
make setup
```

Option B: Manual

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## 3. Start Stack

```bash
make compose-up
```

Or directly:

```bash
docker compose up -d --build
```

## 4. Run Interactive Demo

```bash
make demo
```

Or directly:

```bash
python -m tools.demo --start-stack --interactive --run-client
```

Optional quality-of-life flags:

```bash
python -m tools.demo --start-stack --interactive --open-dashboard --summary-output demo-summary.json
```

For non-interactive automation:

```bash
python -m tools.demo --start-stack --no-interactive --run-client
```

### Optional: Browser Uploader + Player

Open `http://localhost:9000` and use the Mission Deck:
- Local Preview Lane for browser-only source validation
- Distributed Playback Lane for FRACTAL upload + adaptive playback actions
- Process Visualization board for end-to-end stage tracking at a glance

## 5. Run Interactive Local Upload + Stream Demo

This flow prompts for a local video path, uploads it, and streams playback while
printing live dashboard events.

```bash
make live-demo
```

Or directly:

```bash
python -m tools.live_demo --start-stack --interactive --run-playback
```

Optional flags:

```bash
python -m tools.live_demo --start-stack --interactive --linger-seconds 5 --summary-output live-demo-summary.json
```

## 6. Run Benchmark / Evaluation

```bash
make bench
```

Or directly:

```bash
python -m tools.benchmark --start-stack --iterations 40 --output benchmark-results.json
```

Profile presets:

```bash
make bench-quick
make bench
make bench-stress
```

Direct stress run with markdown report:

```bash
python -m tools.benchmark --start-stack --profile stress --iterations 120 --report-markdown benchmark-results.stress.md
```

The benchmark writes JSON metrics to `benchmark-results.json` by default.

## 7. Run Tests

```bash
make test
```

## 8. Cleanup

```bash
make compose-down
```

Or directly:

```bash
docker compose down -v
```
