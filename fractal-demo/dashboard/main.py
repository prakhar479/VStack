from pathlib import Path
import asyncio
import json

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from sse_starlette.sse import EventSourceResponse

from .collector import SystemCollector

app = FastAPI(title="FRACTAL Dashboard", version="0.1.0")
collector = SystemCollector()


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


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    html_path = Path(__file__).parent / "static" / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))
