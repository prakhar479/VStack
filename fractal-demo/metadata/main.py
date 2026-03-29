import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .db import close_db, initialize_db
from .auth import require_token
from .routers import chunks, dedup, nodes, peers, shards


@asynccontextmanager
async def lifespan(app: FastAPI):
    db_path = os.getenv("DB_PATH", "./fractal.db")
    app.state.db_path = db_path
    app.state.db = initialize_db(db_path)
    try:
        yield
    finally:
        close_db(db_path)


app = FastAPI(title="FRACTAL Metadata Service", version="0.1.0", lifespan=lifespan)


@app.exception_handler(HTTPException)
async def on_http_exception(_: Request, exc: HTTPException):
    if isinstance(exc.detail, dict) and {"error", "detail"}.issubset(exc.detail):
        return JSONResponse(status_code=exc.status_code, content=exc.detail)
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": "http_error", "detail": str(exc.detail)},
    )


@app.exception_handler(RequestValidationError)
async def on_validation_error(_: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={"error": "validation_error", "detail": str(exc.errors())},
    )


@app.exception_handler(Exception)
async def on_unhandled_exception(_: Request, __: Exception):
    return JSONResponse(
        status_code=500,
        content={"error": "internal_error", "detail": "unexpected_server_error"},
    )


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(chunks.router, dependencies=[Depends(require_token)])
app.include_router(shards.router, dependencies=[Depends(require_token)])
app.include_router(dedup.router, dependencies=[Depends(require_token)])
app.include_router(nodes.router, dependencies=[Depends(require_token)])
app.include_router(peers.router, dependencies=[Depends(require_token)])
