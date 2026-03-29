import asyncio
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import HTMLResponse
from sse_starlette.sse import EventSourceResponse

from .collector import SystemCollector
from api import run_client, upload_video

app = FastAPI(title="FRACTAL Dashboard", version="0.1.0")
collector = SystemCollector()

DEFAULT_METADATA_URL = os.getenv("METADATA_URL", "http://metadata:8000")
UPLOAD_DIR = Path(os.getenv("DASHBOARD_UPLOAD_DIR", "/tmp/fractal-dashboard-uploads"))
UPLOAD_MAX_MB = max(20, int(os.getenv("DASHBOARD_UPLOAD_MAX_MB", "1200")))
UPLOAD_CHUNK_BYTES = 1024 * 1024
ALLOWED_VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}


class DemoPlaybackRequest(BaseModel):
    video_id: str = Field(min_length=1, max_length=120)
    metadata_url: str | None = None


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _emit_ui_event(event_name: str, **payload: Any) -> None:
    collector.ingest(
        {
            "ts": _iso_now(),
            "component": "dashboard_ui",
            "event": event_name,
            **payload,
        }
    )


def _clean_video_id(raw: str | None) -> str:
    if raw is None:
        raw = ""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", raw.strip()).strip("-_")
    if cleaned:
        return cleaned[:120]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"ui-demo-{stamp}"


def _safe_name(filename: str) -> str:
    candidate = Path(filename).name or "upload.mp4"
    return re.sub(r"[^A-Za-z0-9._-]+", "-", candidate)


def _require_video_extension(filename: str) -> None:
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_VIDEO_SUFFIXES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "invalid_file_type",
                "detail": f"Unsupported video type '{suffix or 'unknown'}'",
            },
        )


def _sum_chunks_played(stats_state: dict[str, Any]) -> int:
    total = 0
    clients = stats_state.get("clients", {})
    if not isinstance(clients, dict):
        return 0
    for meta in clients.values():
        if isinstance(meta, dict):
            total += int(meta.get("chunks_played", 0))
    return total


def _copy_upload_to_disk(file: UploadFile) -> tuple[Path, int]:
    safe_name = _safe_name(file.filename or "upload.mp4")
    _require_video_extension(safe_name)

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    target_path = UPLOAD_DIR / f"{stamp}-{safe_name}"

    total_bytes = 0
    max_bytes = UPLOAD_MAX_MB * 1024 * 1024

    with target_path.open("wb") as handle:
        while True:
            chunk = file.file.read(UPLOAD_CHUNK_BYTES)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > max_bytes:
                handle.close()
                target_path.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail={
                        "error": "upload_too_large",
                        "detail": f"File exceeds {UPLOAD_MAX_MB} MB limit",
                    },
                )
            handle.write(chunk)

    return target_path, total_bytes


@app.post("/events/ingest", status_code=202)
async def ingest(request: Request) -> dict[str, str]:
    body = await request.json()
    collector.ingest(body)
    return {"status": "ok"}


@app.get("/events/stream")
async def stream(request: Request) -> EventSourceResponse:
    async def generator():
        queue = await collector.subscribe()
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield {"data": json.dumps(event)}
                except asyncio.TimeoutError:
                    yield {"data": json.dumps({"event": "ping"})}
        finally:
            await collector.unsubscribe(queue)

    return EventSourceResponse(generator())


@app.get("/state")
async def state() -> dict:
    return collector.get_state()


@app.post("/demo/upload")
async def demo_upload(
    file: UploadFile = File(...),
    video_id: str | None = Form(default=None),
    metadata_url: str | None = Form(default=None),
) -> dict[str, Any]:
    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": "invalid_upload", "detail": "missing_filename"},
        )

    selected_video_id = _clean_video_id(video_id)
    selected_metadata_url = (metadata_url or DEFAULT_METADATA_URL).strip()

    _emit_ui_event(
        "ui_upload_requested",
        video_id=selected_video_id,
        source_name=file.filename,
        metadata_url=selected_metadata_url,
    )

    try:
        target_path, total_bytes = _copy_upload_to_disk(file)
    except HTTPException as exc:
        _emit_ui_event(
            "ui_upload_failed",
            video_id=selected_video_id,
            detail=str(exc.detail),
        )
        raise

    _emit_ui_event(
        "ui_upload_staged",
        video_id=selected_video_id,
        source_name=file.filename,
        source_bytes=total_bytes,
        metadata_url=selected_metadata_url,
    )

    before_state = collector.get_state()
    before_stats = before_state.get("stats", {}) if isinstance(before_state, dict) else {}

    started = time.perf_counter()
    _emit_ui_event("ui_upload_started", video_id=selected_video_id, metadata_url=selected_metadata_url)
    try:
        await asyncio.to_thread(upload_video, str(target_path), selected_video_id, selected_metadata_url)
    except Exception as exc:
        _emit_ui_event(
            "ui_upload_failed",
            video_id=selected_video_id,
            metadata_url=selected_metadata_url,
            detail=str(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"error": "upload_failed", "detail": str(exc)},
        ) from exc
    finally:
        file.file.close()

    after_state = collector.get_state()
    after_stats = after_state.get("stats", {}) if isinstance(after_state, dict) else {}
    upload_seconds = round(time.perf_counter() - started, 3)
    chunks_delta = int(after_stats.get("total_chunks_registered", 0)) - int(before_stats.get("total_chunks_registered", 0))
    dedup_delta = int(after_stats.get("dedup_hits", 0)) - int(before_stats.get("dedup_hits", 0))

    _emit_ui_event(
        "ui_upload_completed",
        video_id=selected_video_id,
        metadata_url=selected_metadata_url,
        upload_seconds=upload_seconds,
        source_name=file.filename,
        source_bytes=total_bytes,
        chunks_delta=chunks_delta,
        dedup_delta=dedup_delta,
    )

    return {
        "status": "uploaded",
        "video_id": selected_video_id,
        "metadata_url": selected_metadata_url,
        "source_name": file.filename,
        "source_bytes": total_bytes,
        "upload_seconds": upload_seconds,
        "stats_delta": {
            "chunks_registered": chunks_delta,
            "dedup_hits": dedup_delta,
        },
        "dashboard_stats": after_stats,
        "demo_flow": after_state.get("demo_flow", {}),
    }


@app.post("/demo/playback")
async def demo_playback(payload: DemoPlaybackRequest) -> dict[str, Any]:
    selected_video_id = _clean_video_id(payload.video_id)
    selected_metadata_url = (payload.metadata_url or DEFAULT_METADATA_URL).strip()

    before_state = collector.get_state()
    before_chunks = _sum_chunks_played(before_state)

    started = time.perf_counter()
    _emit_ui_event("ui_playback_started", video_id=selected_video_id, metadata_url=selected_metadata_url)
    try:
        await asyncio.to_thread(run_client, selected_video_id, selected_metadata_url)
    except Exception as exc:
        _emit_ui_event(
            "ui_playback_failed",
            video_id=selected_video_id,
            metadata_url=selected_metadata_url,
            detail=str(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"error": "playback_failed", "detail": str(exc)},
        ) from exc

    after_state = collector.get_state()
    after_chunks = _sum_chunks_played(after_state)
    after_stats = after_state.get("stats", {}) if isinstance(after_state, dict) else {}
    playback_seconds = round(time.perf_counter() - started, 3)
    chunks_played_delta = max(0, after_chunks - before_chunks)

    _emit_ui_event(
        "ui_playback_completed",
        video_id=selected_video_id,
        metadata_url=selected_metadata_url,
        playback_seconds=playback_seconds,
        chunks_played_delta=chunks_played_delta,
    )

    return {
        "status": "played",
        "video_id": selected_video_id,
        "metadata_url": selected_metadata_url,
        "playback_seconds": playback_seconds,
        "chunks_played_delta": chunks_played_delta,
        "dashboard_stats": after_stats,
        "demo_flow": after_state.get("demo_flow", {}),
    }


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    html_path = Path(__file__).parent / "static" / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))
